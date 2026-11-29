"""Collect Claude Code usage into a local history store.

Read-only on the transcripts in ~/.claude/projects. The skill-attribution rules are the
same as scripts/bmad-token-report.py (a skill is active from a slash command or Skill
tool call until another skill or /clear; subagents inherit the parent's skill), so the
two tools agree. What this adds: the model per call, an attribution-confidence flag,
deduplication, data-quality counters, and a SQLite history that outlives Claude Code's
own transcript clean-up.

Only counts and ids are kept. Prompt text, assistant text and file paths are never stored.
"""

from __future__ import annotations

import bisect
import fnmatch
import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA_VERSION = 1
SOURCE = "claude-code-local"
PROVIDER = "anthropic"
NO_SKILL = "(no skill)"
COMMAND_RE = re.compile(r"<command-name>/([\w:.-]+)</command-name>")
RESET_COMMANDS = {"clear"}
TOKEN_COLUMNS = ("input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens")
CONFIDENCE_LEVELS = ("direct", "inherited", "stale", "none")


# --- helpers ----------------------------------------------------------------

def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def short_hash(text: str, length: int = 12) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def project_label(folder_name: str, pattern: str) -> str:
    """Keep only the repo name. Folder names embed the full path, which may hold a user name."""
    match = re.search(pattern, folder_name)
    return match.group(0) if match else f"project-{short_hash(folder_name, 6)}"


def role_group(skill: str, groups: dict[str, list[str]]) -> str:
    if skill == NO_SKILL:
        return "no skill"
    for group, patterns in groups.items():
        if any(fnmatch.fnmatchcase(skill, p) for p in patterns):
            return group
    return "unmapped"


def known_skills(extra_roots: list[Path]) -> set[str]:
    names: set[str] = set()
    for root in [Path.home() / ".claude" / "skills", *extra_roots]:
        if root.is_dir():
            names.update(p.name for p in root.iterdir() if (p / "SKILL.md").exists())
    return names


def is_skill(name: str, skills: set[str]) -> bool:
    return name in skills or name.startswith(("bmad", "bmod"))


def message_text(msg: dict) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""


# --- data-quality counters --------------------------------------------------

@dataclass
class Diagnostics:
    transcripts: int = 0
    subagent_transcripts: int = 0
    unreadable_files: int = 0
    lines: int = 0
    malformed_lines: int = 0
    usage_without_id: int = 0      # API usage the existing reporter also cannot count
    missing_timestamp: int = 0     # events skipped: no usable timestamp
    duplicate_calls_dropped: int = 0
    api_calls: int = 0
    skill_runs: int = 0
    unknown_model_calls: int = 0
    skipped_project_folders: int = 0
    first_event: str = ""
    last_event: str = ""
    errors: list = field(default_factory=list)

    def see(self, occurred_at: str) -> None:
        if not self.first_event or occurred_at < self.first_event:
            self.first_event = occurred_at
        if occurred_at > self.last_event:
            self.last_event = occurred_at

    def error(self, text: str) -> None:
        if len(self.errors) < 20:
            self.errors.append(text)

    def as_dict(self) -> dict:
        return asdict(self)


def read_jsonl(path: Path, diag: Diagnostics | None = None):
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            if diag:
                diag.lines += 1
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                record = None
            if isinstance(record, dict):
                yield record
            elif diag:
                diag.malformed_lines += 1


# --- transcript walking -----------------------------------------------------

def walk(path: Path, skills: set[str], diag: Diagnostics, start_skill: str = NO_SKILL):
    """Return (calls, runs, timeline) for one transcript.

    calls: one dict per API response (deduped by message id) with the skill active when the
    response first appeared and the final usage. runs: [(timestamp, skill)] activations.
    """
    active = start_skill
    activated_at = ""      # empty: nothing was activated inside this transcript
    calls_since = 0
    timeline: list[tuple[str, str]] = [("", active)]
    by_id: dict[str, dict] = {}
    runs: list[tuple[str, str]] = []

    def activate(ts: str, name: str) -> None:
        nonlocal active, activated_at, calls_since
        active, activated_at, calls_since = name, ts, 0
        timeline.append((ts, name))
        if name != NO_SKILL:
            runs.append((ts, name))

    for entry in read_jsonl(path, diag):
        ts = entry.get("timestamp") or ""
        msg = entry.get("message") or {}
        if not isinstance(msg, dict):
            continue
        kind = entry.get("type")
        if kind == "user":
            match = COMMAND_RE.search(message_text(msg))
            if match:
                name = match.group(1)
                if name in RESET_COMMANDS:
                    activate(ts, NO_SKILL)
                elif is_skill(name, skills) and name != active:
                    activate(ts, name)
        elif kind == "assistant":
            usage, mid = msg.get("usage"), msg.get("id")
            if usage and not mid:
                diag.usage_without_id += 1
            if usage and mid:
                seen = by_id.get(mid)
                if seen is None:
                    calls_since += 1
                    by_id[mid] = {"id": mid, "ts": ts, "skill": active, "usage": usage,
                                  "model": msg.get("model") or "", "activated_at": activated_at,
                                  "calls_since": calls_since}
                else:  # one response is split over several entries: keep the final usage
                    seen["usage"] = usage
                    seen["model"] = msg.get("model") or seen["model"]
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if (isinstance(block, dict) and block.get("type") == "tool_use"
                            and block.get("name") == "Skill"):
                        name = (block.get("input") or {}).get("skill", "")
                        if name and name != active:
                            activate(ts, name)
    return list(by_id.values()), runs, timeline


def skill_at(timeline: list[tuple[str, str]], ts: str) -> str:
    keys = [t for t, _ in timeline]
    return timeline[max(bisect.bisect_right(keys, ts) - 1, 0)][1]


def first_timestamp(path: Path) -> str:
    for record in read_jsonl(path):
        if record.get("timestamp"):
            return record["timestamp"]
    return ""


def attribution_confidence(call: dict, settings: dict) -> str:
    """How far to trust 'this call belongs to this skill'. A heuristic, not a measurement."""
    if call["skill"] == NO_SKILL:
        return "none"
    if not call["activated_at"]:
        return "inherited"   # a subagent: charged to the parent's skill at start time
    if call["calls_since"] > settings["stale_attribution_calls"]:
        return "stale"
    began, now = parse_ts(call["activated_at"]), parse_ts(call["ts"])
    if began and now and now - began > timedelta(hours=settings["stale_attribution_hours"]):
        return "stale"
    return "direct"


# --- collection -------------------------------------------------------------

def collect(projects_dir: Path, cfg: dict, skills: set[str], diag: Diagnostics,
            project_text: str | None = None, all_projects: bool = False) -> list[dict]:
    """Return normalized events (api_call and skill_run) from local transcripts."""
    general = cfg["general"]
    pattern = general["project_pattern"]
    ingested_at = iso_utc(datetime.now(timezone.utc))
    events: list[dict] = []
    seen_ids: set[str] = set()

    folders = [p for p in sorted(projects_dir.iterdir()) if p.is_dir()]
    for folder in folders:
        if project_text:
            wanted = project_text.lower() in folder.name.lower()
        else:
            wanted = all_projects or re.search(pattern, folder.name) is not None
        if not wanted:
            diag.skipped_project_folders += 1
            continue
        label = project_label(folder.name, pattern)
        for transcript in sorted(folder.glob("*.jsonl")):
            session = transcript.stem
            diag.transcripts += 1
            try:
                calls, runs, timeline = walk(transcript, skills, diag)
                parts = [(calls, runs, transcript)]
                for sub in sorted((folder / session / "subagents").glob("*.jsonl")):
                    diag.subagent_transcripts += 1
                    parent = skill_at(timeline, first_timestamp(sub))
                    sub_calls, sub_runs, _ = walk(sub, skills, diag, start_skill=parent)
                    parts.append((sub_calls, sub_runs, sub))
            except OSError as exc:
                diag.unreadable_files += 1
                diag.error(f"{type(exc).__name__}: {folder.name}/{transcript.name}")
                continue
            for calls, runs, source in parts:
                path_hash = short_hash(str(source))
                for call in calls:
                    when = parse_ts(call["ts"])
                    if when is None:
                        diag.missing_timestamp += 1
                        continue
                    event_id = short_hash("api|" + call["id"], 20)
                    if event_id in seen_ids:
                        diag.duplicate_calls_dropped += 1
                        continue
                    seen_ids.add(event_id)
                    usage = call["usage"]
                    model = call["model"]
                    if not model:
                        diag.unknown_model_calls += 1
                    occurred = iso_utc(when)
                    diag.see(occurred)
                    diag.api_calls += 1
                    events.append({
                        "event_id": event_id, "occurred_at": occurred, "source": SOURCE,
                        "provider": PROVIDER, "model": model, "project": label,
                        "repository": label, "session_id": session, "skill": call["skill"],
                        "event_type": "api_call",
                        "input_tokens": usage.get("input_tokens") or 0,
                        "cache_write_tokens": usage.get("cache_creation_input_tokens") or 0,
                        "cache_read_tokens": usage.get("cache_read_input_tokens") or 0,
                        "output_tokens": usage.get("output_tokens") or 0,
                        "attribution_confidence": attribution_confidence(call, general),
                        "source_path_hash": path_hash, "ingested_at": ingested_at,
                        "schema_version": SCHEMA_VERSION,
                    })
                for ts, skill in runs:
                    when = parse_ts(ts)
                    if when is None:
                        diag.missing_timestamp += 1
                        continue
                    event_id = short_hash(f"run|{session}|{ts}|{skill}", 20)
                    if event_id in seen_ids:
                        continue
                    seen_ids.add(event_id)
                    occurred = iso_utc(when)
                    diag.see(occurred)
                    diag.skill_runs += 1
                    events.append({
                        "event_id": event_id, "occurred_at": occurred, "source": SOURCE,
                        "provider": PROVIDER, "model": "", "project": label,
                        "repository": label, "session_id": session, "skill": skill,
                        "event_type": "skill_run", "input_tokens": 0, "cache_write_tokens": 0,
                        "cache_read_tokens": 0, "output_tokens": 0,
                        "attribution_confidence": "direct",
                        "source_path_hash": path_hash, "ingested_at": ingested_at,
                        "schema_version": SCHEMA_VERSION,
                    })
    return events


# --- history store ----------------------------------------------------------

COLUMNS = ("event_id", "occurred_at", "source", "provider", "model", "project", "repository",
           "session_id", "skill", "event_type", *TOKEN_COLUMNS, "attribution_confidence",
           "source_path_hash", "ingested_at", "schema_version")


class Store:
    """SQLite history. Upserts by event_id, so re-scans never double count."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        try:
            directory.chmod(0o700)
        except OSError:
            pass
        self.path = directory / "history.sqlite"
        self.db = sqlite3.connect(self.path)
        self.db.execute(f"""CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL, source TEXT, provider TEXT,
            model TEXT, project TEXT, repository TEXT, session_id TEXT, skill TEXT,
            event_type TEXT, input_tokens INTEGER, cache_write_tokens INTEGER,
            cache_read_tokens INTEGER, output_tokens INTEGER, attribution_confidence TEXT,
            source_path_hash TEXT, ingested_at TEXT, schema_version INTEGER)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS events_time ON events(occurred_at)")
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        self.db.commit()

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    def upsert(self, events: list[dict]) -> int:
        """Store events; return how many were new."""
        before = self.count()
        updates = ", ".join(f"{c}=excluded.{c}" for c in COLUMNS if c != "event_id")
        sql = (f"INSERT INTO events({', '.join(COLUMNS)}) VALUES({', '.join('?' * len(COLUMNS))}) "
               f"ON CONFLICT(event_id) DO UPDATE SET {updates}")
        self.db.executemany(sql, [tuple(e[c] for c in COLUMNS) for e in events])
        self.db.commit()
        return self.count() - before

    def purge(self, before: str | None = None) -> int:
        """Delete events older than `before` (ISO date/time); with None, delete everything."""
        n = self.count()
        if before is None:
            self.db.execute("DELETE FROM events")
        else:
            self.db.execute("DELETE FROM events WHERE occurred_at < ?", (before,))
        self.db.commit()
        return n - self.count()

    def events(self):
        cur = self.db.execute(f"SELECT {', '.join(COLUMNS)} FROM events ORDER BY occurred_at")
        for row in cur:
            yield dict(zip(COLUMNS, row))

    def set_meta(self, key: str, value: dict) -> None:
        self.db.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value)))
        self.db.commit()

    def get_meta(self, key: str) -> dict | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def close(self) -> None:
        self.db.close()


# --- estimated cost (off unless the team supplies a price schedule) ----------

def load_price_rules(cfg: dict) -> tuple[list[dict], list[str]]:
    """Validate [[pricing]] blocks. Returns (usable rules, warnings). Never guesses a price."""
    rules, warnings, currency = [], [], None
    for i, raw in enumerate(cfg.get("pricing", []), 1):
        keys = ("input", "cache_write", "cache_read", "output")
        problem = None
        if not raw.get("model_match") or not raw.get("effective_from"):
            problem = "needs model_match and effective_from"
        elif not all(isinstance(raw.get(k), (int, float)) and raw[k] >= 0 for k in keys):
            problem = "needs numeric input, cache_write, cache_read and output prices"
        elif not raw.get("currency") or not raw.get("source"):
            problem = "needs currency and source (where the prices came from)"
        elif currency and raw["currency"] != currency:
            problem = f"currency {raw['currency']} differs from {currency}; one currency only"
        if problem:
            warnings.append(f"pricing block {i} ignored: {problem}")
            continue
        currency = currency or raw["currency"]
        rules.append({**raw, "effective_from": str(raw["effective_from"])})
    rules.sort(key=lambda r: r["effective_from"], reverse=True)
    return rules, warnings


def estimate_cost(event: dict, rules: list[dict]) -> float | None:
    """Cost in the rule's currency, or None when no dated price matches (stays unpriced)."""
    if event.get("provider", PROVIDER) != PROVIDER:
        return None
    if event["event_type"] != "api_call" or not event["model"]:
        return None
    day = event["occurred_at"][:10]
    for rule in rules:
        if rule["effective_from"] <= day and fnmatch.fnmatchcase(event["model"], rule["model_match"]):
            return (event["input_tokens"] * rule["input"]
                    + event["cache_write_tokens"] * rule["cache_write"]
                    + event["cache_read_tokens"] * rule["cache_read"]
                    + event["output_tokens"] * rule["output"]) / 1_000_000
    return None
