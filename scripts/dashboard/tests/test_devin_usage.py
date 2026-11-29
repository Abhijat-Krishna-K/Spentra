import json
import sqlite3
import struct
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import devin_usage


def field(number, payload):
    length = len(payload)
    prefix = bytearray()
    while length > 127:
        prefix.append((length & 127) | 128)
        length >>= 7
    prefix.append(length)
    return bytes([(number << 3) | 2]) + prefix + payload


def point(name, amount, stamp, kind):
    def attribute(key, value):
        return field(7, field(1, key.encode()) + field(2, field(1, value.encode())))

    data = (attribute("session.id", "session-1") + attribute("type", kind)
            + bytes([(3 << 3) | 1]) + struct.pack("<Q", stamp)
            + bytes([(6 << 3) | 1]) + struct.pack("<q", amount))
    metric = field(1, name.encode()) + field(7, field(1, data))
    return field(1, field(2, field(2, metric)))


class DevinTelemetryTests(unittest.TestCase):
    def test_protobuf_metrics_are_idempotent_and_private(self):
        timestamp = 1795737600 * 1_000_000_000
        payload = (point("devin.session.count", 1, timestamp, "")
                   + point("devin.token.usage", 42, timestamp, "input"))
        with tempfile.TemporaryDirectory() as temp:
            for _ in range(2):
                devin_usage.save(Path(temp), devin_usage.decode_protobuf(payload))
            result = devin_usage.report(Path(temp), [
                {"id": "all", "from": "", "to": ""},
                {"id": "old", "from": "2026-01-01", "to": "2026-01-31"}])
            self.assertEqual(result["periods"][0]["sessions"], 1)
            self.assertEqual(result["periods"][0]["input"], 42)
            self.assertEqual(result["periods"][1]["input"], 0)
            self.assertEqual(result["days"], ["2026-11-27"])
            self.assertNotIn("session-1", (Path(temp) / "devin-metrics.sqlite").read_bytes().decode("latin1"))

    def test_json_metrics(self):
        payload = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [{
            "name": "devin.token.usage", "sum": {"dataPoints": [{
                "timeUnixNano": "1795737600000000000", "asInt": "19",
                "attributes": [{"key": "type", "value": {"stringValue": "output"}}]}]}}]}]}]}
        samples = list(devin_usage.decode_json(json.dumps(payload).encode()))
        with tempfile.TemporaryDirectory() as temp:
            devin_usage.save(Path(temp), samples)
            self.assertEqual(devin_usage.report(Path(temp), [
                {"id": "all", "from": "", "to": ""}])["periods"][0]["output"], 19)

    def test_log_usage_without_storing_prompt_and_without_double_counting(self):
        timestamp = 1795737600 * 1_000_000_000

        def attr(key, value, integer=False):
            val = bytes([0x18, value]) if integer else field(1, value.encode())
            return field(6, field(1, key.encode()) + field(2, val))

        record = (bytes([0x09]) + struct.pack("<Q", timestamp)
                  + attr("event.name", "api_request")
                  + attr("session.id", "private-session")
                  + attr("input_tokens", 25, integer=True)
                  + attr("prompt", "do-not-store"))
        logs = field(1, field(2, field(2, record)))
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            devin_usage.save(directory, devin_usage.decode_protobuf(
                point("devin.token.usage", 25, timestamp, "input")))
            devin_usage.save(directory, devin_usage.decode_logs(logs))
            report = devin_usage.report(directory, [{"id": "all", "from": "", "to": ""}])
            self.assertEqual(report["periods"][0]["input"], 25)
            stored = (directory / "devin-metrics.sqlite").read_bytes()
            self.assertNotIn(b"do-not-store", stored)
            self.assertNotIn(b"private-session", stored)

    def test_prompt_time_and_user_tokens_are_attributed_without_log_content(self):
        timestamp = 1795737600 * 1_000_000_000

        def attr(key, value, number=6):
            return field(number, field(1, key.encode()) + field(2, field(1, value.encode())))

        def record(name, offset, extra=b""):
            return (bytes([0x09]) + struct.pack("<Q", timestamp + offset)
                    + attr("event.name", name) + attr("session.id", "secret-session")
                    + attr("prompt.id", "secret-prompt") + attr("event.sequence", str(offset))
                    + attr("prompt", "sensitive prompt text") + extra)

        prompt = field(2, record("user_prompt", 0))
        request = field(2, record("api_request", 1, attr("input_tokens", "25")))
        resource_attrs = attr("user.id", "secret-user", number=1)
        payload = field(1, field(1, resource_attrs) + field(2, prompt + request))
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            for _ in range(2):
                devin_usage.save(directory, devin_usage.decode_logs(payload))
            with closing(sqlite3.connect(directory / "devin-metrics.sqlite")) as db:
                rows = db.execute("SELECT timestamp_ns, kind, user_key, session_key, prompt_key "
                                  "FROM activity ORDER BY timestamp_ns").fetchall()
            self.assertEqual([r[:2] for r in rows], [(timestamp, "prompt"), (timestamp + 1, "input")])
            self.assertTrue(rows[0][2])
            self.assertEqual(rows[0][2:], rows[1][2:])
            report = devin_usage.report(directory, [{"id": "all", "from": "", "to": ""}])
            self.assertEqual(report["periods"][0]["prompts"], 1)
            self.assertEqual(report["periods"][0]["by_user"][0]["input"], 25)
            stored = (directory / "devin-metrics.sqlite").read_bytes()
            for secret in (b"secret-user", b"secret-session", b"secret-prompt", b"sensitive prompt text"):
                self.assertNotIn(secret, stored)

    def test_json_logs_and_metrics_keep_user_attribution_and_deduplicate(self):
        stamp = "1795737600000000000"
        user = {"key": "user.id", "value": {"stringValue": "another-user"}}
        def attribute(key, value):
            return {"key": key, "value": {"stringValue": value}}
        logs = {"resourceLogs": [{"resource": {"attributes": [user]}, "scopeLogs": [{
            "logRecords": [{"timeUnixNano": stamp, "attributes": [
                attribute("event.name", "user_prompt"),
                attribute("session.id", "session-1"),
                attribute("prompt.id", "prompt-1"),
                attribute("prompt", "do not store this")]}]}]}]}
        metrics = {"resourceMetrics": [{"resource": {"attributes": [user]}, "scopeMetrics": [{
            "metrics": [{"name": "devin.token.usage", "sum": {"dataPoints": [{
                "timeUnixNano": stamp, "asInt": "19",
                "attributes": [attribute("session.id", "session-1"),
                               attribute("type", "output")]}]}}]}]}]}
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            devin_usage.save(directory, devin_usage.decode_json_logs(json.dumps(logs).encode()))
            devin_usage.save(directory, devin_usage.decode_json(json.dumps(metrics).encode()))
            report = devin_usage.report(directory, [{"id": "all", "from": "", "to": ""}])
            member = report["periods"][0]["by_user"][0]
            self.assertEqual((member["prompt"], member["output"]), (1, 19))
            self.assertTrue(member["user"].startswith("Member "))
            self.assertNotIn(b"another-user", (directory / "devin-metrics.sqlite").read_bytes())

    def test_existing_metrics_table_is_preserved_when_prompt_tracking_starts(self):
        timestamp = 1795737600 * 1_000_000_000
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            with closing(sqlite3.connect(directory / "devin-metrics.sqlite")) as db:
                with db:
                    db.execute("""CREATE TABLE metrics (
                        id TEXT PRIMARY KEY, day TEXT NOT NULL, name TEXT NOT NULL,
                        kind TEXT NOT NULL, amount INTEGER NOT NULL, received TEXT NOT NULL)""")
                    db.execute("INSERT INTO metrics VALUES ('old', '2026-11-27', 'devin.token.usage', "
                               "'input', 9, '2026-11-27T12:00:00+00:00')")
            devin_usage.save(directory, [("devin.prompt.count", timestamp, 1,
                                         {"session.id": "new-session", "origin": "log"})])
            result = devin_usage.report(directory, [{"id": "all", "from": "", "to": ""}])
            self.assertEqual(result["periods"][0]["input"], 9)
            self.assertEqual(result["periods"][0]["prompts"], 1)
            with closing(sqlite3.connect(directory / "devin-metrics.sqlite")) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM metrics WHERE id='old'").fetchone()[0], 1)

    def _log_record(self, name, stamp, extra=()):
        def attr(key, value):
            return field(6, field(1, key.encode()) + field(2, field(1, value.encode())))
        return (bytes([0x09]) + struct.pack("<Q", stamp)
                + attr("event.name", name) + attr("session.id", "sess-a")
                + b"".join(attr(k, v) for k, v in extra))

    def test_session_end_closes_elapsed_and_does_not_count_as_session(self):
        t0 = 1795737600 * 1_000_000_000
        payload = field(1, field(2, field(2, self._log_record("user_prompt", t0))
                                 + field(2, self._log_record("session_end", t0 + 5_000_000_000))))
        with tempfile.TemporaryDirectory() as temp:
            devin_usage.save(Path(temp), devin_usage.decode_logs(payload))
            result = devin_usage.report(Path(temp), [{"id": "all", "from": "", "to": ""}])
            session = result["periods"][0]["session_list"][0]
            self.assertEqual(session["status"], "ended")
            self.assertEqual(session["elapsed_seconds"], 5.0)
            self.assertTrue(session["elapsed_measured"])
            self.assertEqual(result["periods"][0]["sessions"], 0)

    def test_complete_marker_gives_measured_ai_elapsed_and_ticket(self):
        t0 = 1795737600 * 1_000_000_000
        payload = field(1, field(2, field(2, self._log_record("user_prompt", t0))))
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            devin_usage.save(directory, devin_usage.decode_logs(payload))
            info = devin_usage.record_completion(directory, "KAN-12")
            self.assertTrue(info["session"])
            result = devin_usage.report(directory, [{"id": "all", "from": "", "to": ""}])
            session = result["periods"][0]["session_list"][0]
            self.assertEqual(session["status"], "done")
            self.assertEqual(session["ticket"], "KAN-12")
            self.assertTrue(session["elapsed_measured"])
            self.assertGreater(session["elapsed_seconds"], 0)

    def test_self_reported_backfill_is_labelled_not_measured(self):
        t0 = 1795737600 * 1_000_000_000
        payload = field(1, field(2, field(2, self._log_record("user_prompt", t0))))
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            devin_usage.save(directory, devin_usage.decode_logs(payload))
            backfill = devin_usage.record_completion(directory, "KAN-9", start_ns=t0 - 7_200_000_000_000)
            self.assertTrue(backfill["self_reported"])
            result = devin_usage.report(directory, [{"id": "all", "from": "", "to": ""}])
            sessions = result["periods"][0]["session_list"]
            backfilled = [s for s in sessions if s["ticket"] == "KAN-9"]
            self.assertEqual(len(backfilled), 1)
            self.assertEqual(backfilled[0]["status"], "self-reported")
            self.assertFalse(backfilled[0]["elapsed_measured"])
            expected = (backfill["timestamp_ns"] - (t0 - 7_200_000_000_000)) / 1e9
            self.assertAlmostEqual(backfilled[0]["elapsed_seconds"], expected, places=1)
            live = [s for s in sessions if s["ticket"] == ""]
            self.assertEqual(live[0]["status"], "open")

    def test_open_session_is_not_a_measured_completion(self):
        t0 = 1795737600 * 1_000_000_000
        payload = field(1, field(2, field(2, self._log_record("user_prompt", t0))
                                 + field(2, self._log_record("user_prompt", t0 + 60_000_000_000))))
        with tempfile.TemporaryDirectory() as temp:
            devin_usage.save(Path(temp), devin_usage.decode_logs(payload))
            session = devin_usage.report(Path(temp), [{"id": "all", "from": "", "to": ""}])["periods"][0]["session_list"][0]
            self.assertEqual(session["status"], "open")
            self.assertFalse(session["elapsed_measured"])
            self.assertEqual(session["prompt"], 2)


if __name__ == "__main__":
    unittest.main()
