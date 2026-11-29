"""Loopback-only, single-owner Spentra development API. No third-party packages."""

import datetime
import json
import os
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

DB_PATH = Path(os.environ.get("SPENTRA_DB", Path(__file__).parent / "data" / "spentra.db"))
MAX_BODY = 2 * 1024 * 1024
MAX_AMOUNT = 9_007_199_254_740_991  # JavaScript's largest safe integer.
CATEGORIES = {
    "Food & drink", "Groceries", "Fuel", "Entertainment",
    "Shopping", "Transport", "Health", "Other",
}


def text(value, label, limit=100, allow_empty=False):
    if not isinstance(value, str) or len(value) > limit or (not allow_empty and not value.strip()):
        raise ValueError(f"{label} must be a nonempty string (up to {limit} characters)")
    return value


def amount(value, label, positive=False):
    if type(value) is not int or value < (1 if positive else 0) or value > MAX_AMOUNT:
        raise ValueError(f"{label} must be a valid amount in integer minor units")
    return value


def unique_names(values):
    return len(values) == len({value.strip().casefold() for value in values})


def validate_state(state):
    if not isinstance(state, dict) or not isinstance(state.get("groups"), list) or not isinstance(state.get("receipts"), list):
        raise ValueError("state must contain groups and receipts arrays")
    owner = text(state.get("owner"), "owner", 60)
    if len(state["groups"]) > 200 or len(state["receipts"]) > 10_000:
        raise ValueError("too many groups or receipts")
    group_ids = set()
    for group in state["groups"]:
        if not isinstance(group, dict):
            raise ValueError("invalid group")
        group_id = text(group.get("id"), "group id", 100)
        text(group.get("name"), "group name", 60)
        members = group.get("members")
        if not isinstance(members, list) or not 1 <= len(members) <= 100:
            raise ValueError("group must have 1 to 100 friends")
        for name in members:
            text(name, "friend name", 60)
        if group_id in group_ids or not unique_names([owner, *members]):
            raise ValueError("duplicate group id or member name")
        group_ids.add(group_id)
    receipt_ids = set()
    for receipt in state["receipts"]:
        if not isinstance(receipt, dict):
            raise ValueError("invalid receipt")
        receipt_id = text(receipt.get("id"), "receipt id", 100)
        text(receipt.get("merchant"), "merchant", 100)
        date = text(receipt.get("date"), "date", 10)
        if len(date) != 10 or datetime.date.fromisoformat(date).isoformat() != date:
            raise ValueError("date must be YYYY-MM-DD")
        total = amount(receipt.get("total"), "total", positive=True)
        if receipt.get("category") not in CATEGORIES:
            raise ValueError("invalid category")
        if receipt.get("intent") not in (None, "planned", "impulse"):
            raise ValueError("invalid intent")
        text(receipt.get("createdAt"), "createdAt", 50)
        if receipt_id in receipt_ids:
            raise ValueError("duplicate receipt id")
        receipt_ids.add(receipt_id)
        group_id = receipt.get("groupId")
        if group_id is not None and group_id not in group_ids:
            raise ValueError("unknown group")
        items = receipt.get("items")
        shares = receipt.get("shares")
        if not isinstance(items, list) or len(items) > 200 or not isinstance(shares, list) or not 1 <= len(shares) <= 101:
            raise ValueError("invalid items or shares")
        item_ids = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("invalid item")
            item_id = text(item.get("id"), "item id", 100)
            text(item.get("name"), "item name", 100)
            amount(item.get("amount"), "item amount", positive=True)
            if item_id in item_ids:
                raise ValueError("duplicate item id")
            item_ids.add(item_id)
        names = []
        allocated = 0
        for share in shares:
            if not isinstance(share, dict):
                raise ValueError("invalid share")
            names.append(text(share.get("name"), "participant", 60))
            allocated += amount(share.get("amount"), "share amount")
        if not unique_names(names) or owner.casefold() not in {name.strip().casefold() for name in names}:
            raise ValueError("owner must be present exactly once in shares")
        if allocated != total or (group_id is None and (len(shares) != 1 or shares[0]["amount"] != total)):
            raise ValueError("shares must reconcile with payment")
    return state


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()
        with closing(self.connect()) as db:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS ledger (id INTEGER PRIMARY KEY CHECK (id = 1), revision INTEGER NOT NULL, state TEXT NOT NULL)")

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    def read(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT revision, state FROM ledger WHERE id = 1").fetchone()
        return {"revision": row[0], "state": json.loads(row[1])} if row else {"revision": 0, "state": None}

    def write(self, state, expected_revision):
        validate_state(state)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("revision must be a nonnegative integer")
        with self.lock, closing(self.connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT revision FROM ledger WHERE id = 1").fetchone()
                revision = row[0] if row else 0
                if revision != expected_revision:
                    return None
                db.execute(
                    "INSERT INTO ledger (id, revision, state) VALUES (1, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET revision = excluded.revision, state = excluded.state",
                    (revision + 1, json.dumps(state, separators=(",", ":"), ensure_ascii=False)),
                )
                return revision + 1


def make_handler(store):
    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            return self.headers.get("Host", "").split(":")[0].lower() in ("127.0.0.1", "localhost")

        def do_GET(self):
            if not self.allowed():
                return self.respond(403, {"error": "loopback access only"})
            if self.path == "/api/health":
                return self.respond(200, {"status": "ok"})
            if self.path == "/api/state":
                return self.respond(200, store.read())
            return self.respond(404, {"error": "not found"})

        def do_PUT(self):
            if not self.allowed():
                return self.respond(403, {"error": "loopback access only"})
            if self.path != "/api/state":
                return self.respond(404, {"error": "not found"})
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or not 0 < int(length) <= MAX_BODY:
                return self.respond(413, {"error": "invalid body size"})
            if self.headers.get("Content-Type", "").split(";")[0].lower() != "application/json":
                return self.respond(415, {"error": "expected application/json"})
            try:
                body = json.loads(self.rfile.read(int(length)))
                if not isinstance(body, dict):
                    raise ValueError("expected an object")
                revision = store.write(body.get("state"), body.get("revision"))
                if revision is None:
                    return self.respond(409, {"error": "outdated revision; local changes were not overwritten"})
                return self.respond(200, {"revision": revision})
            except (ValueError, TypeError) as exc:
                return self.respond(400, {"error": str(exc)})

    return Handler


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 8787), make_handler(Store(DB_PATH)))
    print("Spentra API ready on http://127.0.0.1:8787", flush=True)
    server.serve_forever()
