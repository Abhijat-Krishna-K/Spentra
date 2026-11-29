"""Local OTLP receiver for Devin usage and prompt timestamps (never prompt text)."""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sqlite3
import struct
import time
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def fields(data: bytes):
    """Read the small subset of protobuf wire types used by OTLP metrics."""
    pos = 0
    while pos < len(data):
        tag, pos = varint(data, pos)
        number, wire = tag >> 3, tag & 7
        if not number:
            raise ValueError("invalid protobuf field")
        if wire == 0:
            item, pos = varint(data, pos)
        elif wire == 1:
            item = data[pos:pos + 8]
            pos += 8
        elif wire == 2:
            length, pos = varint(data, pos)
            if length > len(data) - pos:
                raise ValueError("truncated protobuf")
            item = data[pos:pos + length]
            pos += length
        elif wire == 5:
            item = data[pos:pos + 4]
            pos += 4
        else:
            raise ValueError("unsupported protobuf wire type")
        if pos > len(data):
            raise ValueError("truncated protobuf")
        yield number, item


def varint(data: bytes, pos: int):
    value = 0
    for shift in range(0, 70, 7):
        if pos >= len(data):
            raise ValueError("truncated varint")
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if not byte & 128:
            return value, pos
    raise ValueError("varint too long")


def attrs(raw: bytes, field_number: int = 7, allowed: set[str] | None = None) -> dict:
    out = {}
    for number, item in fields(raw):
        if number != field_number:
            continue
        kv = dict(fields(item))
        key = kv.get(1, b"").decode("utf-8", "replace")
        if allowed is not None and key not in allowed:
            continue
        val = dict(fields(kv.get(2, b"")))
        if 1 in val:
            out[key] = val[1].decode("utf-8", "replace")
        elif 3 in val:
            out[key] = val[3]
    return out


def decode_protobuf(body: bytes):
    for resource_field, resource in fields(body):
        if resource_field != 1:
            continue
        resource_user = attrs(dict(fields(resource)).get(1, b""), 1, {"user.id"}).get("user.id", "")
        for scope_field, scope in fields(resource):
            if scope_field != 2:
                continue
            for metric_field, metric in fields(scope):
                if metric_field != 2:
                    continue
                parts = list(fields(metric))
                name = next((v.decode("utf-8") for n, v in parts if n == 1), "")
                if name not in ("devin.session.count", "devin.token.usage"):
                    continue
                for n, series in parts:
                    if n != 7:  # sum data, not a gauge or histogram
                        continue
                    for pn, point in fields(series):
                        if pn != 1:
                            continue
                        props = dict(fields(point))
                        timestamp = props.get(3, 0)
                        if isinstance(timestamp, bytes):
                            timestamp = struct.unpack("<Q", timestamp)[0]
                        amount = props.get(6)
                        if isinstance(amount, bytes):
                            amount = struct.unpack("<q", amount)[0]
                        if amount is None and 4 in props:
                            amount = struct.unpack("<d", props[4])[0]
                        if amount is not None:
                            properties = attrs(point)
                            properties.setdefault("user.id", resource_user)
                            yield name, timestamp, amount, properties


def decode_json(body: bytes):
    doc = json.loads(body)
    for resource in doc.get("resourceMetrics", []):
        resource_user = json_attrs(resource.get("resource", {}).get("attributes", [])).get("user.id", "")
        for scope in resource.get("scopeMetrics", []):
            for metric in scope.get("metrics", []):
                if metric.get("name") not in ("devin.session.count", "devin.token.usage"):
                    continue
                for point in metric.get("sum", {}).get("dataPoints", []):
                    properties = json_attrs(point.get("attributes", []))
                    properties.setdefault("user.id", resource_user)
                    amount = point.get("asInt", point.get("asDouble"))
                    if amount is not None:
                        yield metric["name"], int(point["timeUnixNano"]), amount, properties


def json_attrs(attributes):
    return {a["key"]: a.get("value", {}).get("stringValue", a.get("value", {}).get("intValue", ""))
            for a in attributes}


LOG_KEYS = {"event.name", "event.sequence", "session.id", "input_tokens", "output_tokens",
            "cache_read_tokens", "cache_creation_tokens", "model", "prompt.id", "user.id"}


def log_samples(name, timestamp, props):
    common = {"session.id": props.get("session.id", ""),
              "event.sequence": props.get("event.sequence", ""),
              "user.id": props.get("user.id", ""), "prompt.id": props.get("prompt.id", ""),
              "origin": "log"}
    if name == "session_start":
        yield "devin.session.count", timestamp, 1, common
    elif name == "session_end":
        yield "devin.session.end", timestamp, 1, common
    elif name == "user_prompt":
        yield "devin.prompt.count", timestamp, 1, common
    elif name == "api_request":
        for source, kind in (("input_tokens", "input"), ("output_tokens", "output"),
                             ("cache_read_tokens", "cacheRead"),
                             ("cache_creation_tokens", "cacheCreation")):
            if source in props:
                yield "devin.token.usage", timestamp, props[source], {
                    **common, "model": props.get("model", ""), "type": kind}


def decode_logs(body: bytes):
    """Read only allowlisted usage attributes, never a log body or prompt/tool detail."""
    for rn, resource in fields(body):
        if rn != 1:
            continue
        resource_user = attrs(dict(fields(resource)).get(1, b""), 1, {"user.id"}).get("user.id", "")
        for sn, scope in fields(resource):
            if sn != 2:
                continue
            for ln, record in fields(scope):
                if ln != 2:
                    continue
                parts = dict(fields(record))
                props = attrs(record, 6, LOG_KEYS)
                props.setdefault("user.id", resource_user)
                timestamp = parts.get(1, parts.get(11, 0))
                if isinstance(timestamp, bytes):
                    timestamp = struct.unpack("<Q", timestamp)[0]
                yield from log_samples(props.get("event.name"), timestamp, props)


def decode_json_logs(body: bytes):
    doc = json.loads(body)
    for resource in doc.get("resourceLogs", []):
        resource_user = json_attrs(resource.get("resource", {}).get("attributes", [])).get("user.id", "")
        for scope in resource.get("scopeLogs", []):
            for record in scope.get("logRecords", []):
                props = {key: val for key, val in json_attrs(record.get("attributes", [])).items()
                         if key in LOG_KEYS}
                props.setdefault("user.id", resource_user)
                yield from log_samples(props.get("event.name"),
                                       int(record.get("timeUnixNano", record.get("observedTimeUnixNano", 0))),
                                       props)


def connect(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / "devin-metrics.sqlite")
    db.execute("""CREATE TABLE IF NOT EXISTS metrics (
        id TEXT PRIMARY KEY, day TEXT NOT NULL, name TEXT NOT NULL,
        kind TEXT NOT NULL, amount INTEGER NOT NULL, received TEXT NOT NULL,
        origin TEXT NOT NULL DEFAULT 'metric')""")
    if "origin" not in {row[1] for row in db.execute("PRAGMA table_info(metrics)")}:
        db.execute("ALTER TABLE metrics ADD COLUMN origin TEXT NOT NULL DEFAULT 'metric'")
    db.execute("""CREATE TABLE IF NOT EXISTS activity (
        id TEXT PRIMARY KEY, timestamp_ns INTEGER NOT NULL, day TEXT NOT NULL,
        kind TEXT NOT NULL, amount INTEGER NOT NULL, origin TEXT NOT NULL,
        user_key TEXT NOT NULL, session_key TEXT NOT NULL, prompt_key TEXT NOT NULL,
        model TEXT NOT NULL, received TEXT NOT NULL)""")
    if "detail" not in {row[1] for row in db.execute("PRAGMA table_info(activity)")}:
        db.execute("ALTER TABLE activity ADD COLUMN detail TEXT NOT NULL DEFAULT ''")
    db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return db


def anonymous_key(salt: bytes, category: str, identifier: str) -> str:
    if not isinstance(identifier, str) or not identifier:
        return ""
    return hashlib.sha256(salt + category.encode() + b":" + identifier.encode()).hexdigest()[:24]


def save(directory: Path, samples) -> int:
    now = datetime.now(timezone.utc).isoformat()
    count = 0
    with closing(connect(directory)) as db:
        with db:
            db.execute("INSERT OR IGNORE INTO settings VALUES ('salt', ?)", (secrets.token_hex(32),))
            salt = bytes.fromhex(db.execute("SELECT value FROM settings WHERE key='salt'").fetchone()[0])
            for name, stamp, amount, properties in samples:
                if isinstance(amount, str) and amount.isdecimal():
                    amount = int(amount)
                if (type(stamp) is not int or stamp <= 0 or stamp > 2**63 - 1
                        or type(amount) not in (int, float) or amount < 0
                        or amount != int(amount) or amount > 2**63 - 1):
                    continue
                kind = (properties.get("type", "") if name == "devin.token.usage"
                        else {"devin.prompt.count": "prompt", "devin.session.end": "end"}.get(name, "session"))
                if kind not in ("session", "prompt", "end", "input", "output", "cacheRead", "cacheCreation"):
                    continue
                try:
                    day = datetime.fromtimestamp(stamp / 1_000_000_000, timezone.utc).date().isoformat()
                except (OverflowError, OSError, ValueError):
                    continue
                identity = (name, stamp, amount, sorted(properties.items()))
                key = hashlib.sha256(repr(identity).encode("utf-8")).hexdigest()
                origin = properties.get("origin", "metric")
                if kind not in ("prompt", "end"):
                    db.execute("INSERT OR IGNORE INTO metrics VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (key, day, name, kind, int(amount), now, origin))
                if kind != "session":
                    db.execute("""INSERT OR IGNORE INTO activity (id, timestamp_ns, day, kind, amount, origin,
                                  user_key, session_key, prompt_key, model, received)
                                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                               (key, stamp, day, kind, int(amount), origin,
                                anonymous_key(salt, "user", properties.get("user.id", "")),
                                anonymous_key(salt, "session", properties.get("session.id", "")),
                                anonymous_key(salt, "prompt", properties.get("prompt.id", "")),
                                str(properties.get("model", ""))[:100], now))
                count += 1
    return count


def record_completion(directory: Path, ticket: str = "", start_ns: int | None = None) -> dict:
    """Stamp an explicit 'task done' marker onto the most recent session (manual, user-invoked).

    With start_ns, backfills a self-reported task span for work that predates telemetry:
    a private session key derived from the ticket groups the manual start and complete rows.
    """
    stamp = time.time_ns()
    now = datetime.now(timezone.utc).isoformat()
    detail = str(ticket).strip()[:64]

    def day_of(ns):
        return datetime.fromtimestamp(ns / 1_000_000_000, timezone.utc).date().isoformat()

    with closing(connect(directory)) as db:
        if start_ns is not None:
            if start_ns <= 0 or start_ns >= stamp:
                raise ValueError("--start must be a past timestamp before now")
            session = hashlib.sha256(("manual:" + (detail or "untagged")).encode()).hexdigest()[:24]
            user = ""
            start_key = hashlib.sha256(repr(("manual-start", start_ns, session, detail)).encode()).hexdigest()
            with db:
                db.execute("""INSERT OR IGNORE INTO activity (id, timestamp_ns, day, kind, amount, origin,
                              user_key, session_key, prompt_key, model, received, detail)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (start_key, start_ns, day_of(start_ns), "start", 1, "manual",
                            user, session, "", "", now, detail))
        else:
            row = db.execute("SELECT session_key, user_key FROM activity WHERE session_key<>'' "
                             "ORDER BY timestamp_ns DESC LIMIT 1").fetchone()
            session = row[0] if row else ""
            user = row[1] if row else ""
        key = hashlib.sha256(repr(("complete", stamp, session, detail)).encode()).hexdigest()
        with db:
            db.execute("""INSERT OR IGNORE INTO activity (id, timestamp_ns, day, kind, amount, origin,
                          user_key, session_key, prompt_key, model, received, detail)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       (key, stamp, day_of(stamp), "complete", 1, "manual", user, session, "", "", now, detail))
    return {"session": session, "ticket": detail, "timestamp_ns": stamp,
            "self_reported": start_ns is not None}


def report(directory: Path, periods: list[dict]) -> dict:
    path = directory / "devin-metrics.sqlite"
    rows, activity = [], []
    if path.exists():
        with closing(sqlite3.connect(path)) as db:
            rows = db.execute("SELECT day, kind, amount, received, origin FROM metrics").fetchall()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity'").fetchone():
                cols = {r[1] for r in db.execute("PRAGMA table_info(activity)")}
                detail_col = "detail" if "detail" in cols else "'' AS detail"
                activity = db.execute(
                    f"SELECT timestamp_ns, day, kind, amount, received, origin, user_key, session_key, {detail_col} "
                    "FROM activity").fetchall()
    logged = {(r[0], r[1]) for r in rows if r[4] == "log"}
    rows = [r for r in rows if r[4] == "log" or (r[0], r[1]) not in logged]
    logged_activity = {(r[1], r[2], r[6], r[7]) for r in activity if r[5] == "log"}
    activity = [r for r in activity if r[5] == "log" or
                (r[1], r[2], r[6], r[7]) not in logged_activity]
    totals = []
    for period in periods:
        included = [r for r in rows if (not period["from"] or r[0] >= period["from"])
                    and (not period["to"] or r[0] <= period["to"])]
        individual = [r for r in activity if (not period["from"] or r[1] >= period["from"])
                      and (not period["to"] or r[1] <= period["to"])]
        counters = {key: sum(r[2] for r in included if r[1] == key)
                    for key in ("session", "input", "output", "cacheRead", "cacheCreation")}
        members = []
        for user in sorted({r[6] for r in individual}):
            subset = [r for r in individual if r[6] == user]
            members.append({"user": f"Member {user[:8]}" if user else "Unattributed",
                            **{key: sum(r[3] for r in subset if r[2] == key)
                               for key in ("prompt", "input", "output", "cacheRead", "cacheCreation")}})
        session_list = []
        for sess in sorted({r[7] for r in individual if r[7]}):
            subset = [r for r in individual if r[7] == sess]
            stamps = [r[0] for r in subset]
            completes = [r for r in subset if r[2] == "complete"]
            ends = [r for r in subset if r[2] == "end"]
            first, last = min(stamps), max(stamps)
            done_at = max((r[0] for r in completes), default=None)
            end_at = max((r[0] for r in ends), default=None)
            manual = all(r[5] == "manual" for r in subset)
            status = ("self-reported" if manual and done_at else
                      "done" if done_at else "ended" if end_at else "open")
            until = done_at or end_at or last
            ticket = completes and max(completes, key=lambda r: r[0])[8] or \
                (subset[0][8] if manual else "")
            session_list.append({
                "session": f"Session {sess[:8]}", "ticket": ticket, "status": status,
                "start_ns": first, "end_ns": done_at or end_at,
                "elapsed_seconds": round((until - first) / 1e9, 1),
                "elapsed_measured": bool(done_at or end_at) and not manual,
                **{key: sum(r[3] for r in subset if r[2] == key)
                   for key in ("prompt", "input", "output", "cacheRead", "cacheCreation")}})
        session_list.sort(key=lambda r: r["start_ns"], reverse=True)
        totals.append({"id": period["id"], "sessions": counters.pop("session"),
                       "prompts": sum(r[3] for r in individual if r[2] == "prompt"),
                       "by_user": members, "session_list": session_list, **counters})
    return {"periods": totals, "last_received": max((r[4] for r in rows + activity), default=""),
            "days": sorted({r[0] for r in rows} | {r[1] for r in activity})}


def serve(directory: Path, port: int):
    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            if self.path != "/health":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "15")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def do_POST(self):
            if self.path not in ("/v1/metrics", "/v1/logs"):
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length", "0"))
            if size < 0 or size > 8_000_000:
                self.send_error(413)
                return
            body = self.rfile.read(size)
            try:
                if self.path == "/v1/metrics":
                    content_type = self.headers.get("Content-Type", "")
                    samples = decode_json(body) if "json" in content_type else decode_protobuf(body)
                    save(directory, samples)
                else:
                    content_type = self.headers.get("Content-Type", "")
                    save(directory, decode_json_logs(body) if "json" in content_type else decode_logs(body))
            except (ValueError, KeyError, TypeError, OverflowError, UnicodeError, sqlite3.Error):
                self.send_error(400)
                return
            # Log payloads are discarded, including any possible prompt or tool content.
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", port), Receiver)
    print(f"Devin metrics receiver listening on 127.0.0.1:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store-dir", type=Path, default=Path.home() / ".bmad-dashboard")
    parser.add_argument("--port", type=int, default=4318)
    parser.add_argument("--complete", metavar="TICKET", nargs="?", const="", default=None,
                        help="record that the latest session's task is done (tests passed); "
                             "optionally tag a ticket id like KAN-12")
    parser.add_argument("--start", metavar="ISO", default=None,
                        help="with --complete: self-reported start time (e.g. 2026-11-27T17:30:00+05:30) "
                             "for work that predates telemetry")
    options = parser.parse_args()
    if options.complete is not None:
        start_ns = None
        if options.start:
            try:
                start_ns = int(datetime.fromisoformat(options.start).timestamp() * 1e9)
            except ValueError:
                parser.error("--start must be an ISO timestamp like 2026-11-27T17:30:00+05:30")
        try:
            info = record_completion(options.store_dir.expanduser(), options.complete, start_ns)
        except ValueError as e:
            parser.error(str(e))
        stamp = datetime.fromtimestamp(info["timestamp_ns"] / 1e9, timezone.utc).isoformat()
        kind = "self-reported span" if info["self_reported"] else "completion"
        print(f"Recorded {kind} {stamp} for {info['session'] or 'no known session'}"
              + (f" ({info['ticket']})" if info["ticket"] else ""))
    else:
        serve(options.store_dir.expanduser(), options.port)
