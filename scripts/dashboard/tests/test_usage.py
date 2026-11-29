import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.dont_write_bytecode = True

import usage  # noqa: E402
import copilot_usage  # noqa: E402

REPORTER = HERE.parents[1] / "bmad-token-report.py"
SECRET = "SECRET-PROMPT-TEXT-do-not-store"
PATTERN = r"rentd2(?:-[a-z0-9]+)*"
SETTINGS = {"project_pattern": PATTERN, "stale_attribution_calls": 150, "stale_attribution_hours": 6,
            "timezone": "local", "stale_artifact_days": 30}
CFG = {"general": SETTINGS, "role_groups": {"pm": ["bmad-prd"], "qa": ["bmad-agent-*"]}, "pricing": []}


def ts(minute, hour=10, day=21):
    return f"2026-10-{day:02d}T{hour:02d}:{minute:02d}:00.000Z"


def command(name, when):
    return {"type": "user", "timestamp": when, "message": {"role": "user",
            "content": f"<command-name>/{name}</command-name> {SECRET}"}}


def reply(mid, when, inp=1, out=1, cw=0, cr=0, model="claude-test-model", tool_skill=None, text=SECRET):
    content = [{"type": "text", "text": text}]
    if tool_skill:
        content.append({"type": "tool_use", "name": "Skill", "input": {"skill": tool_skill}})
    return {"type": "assistant", "timestamp": when, "message": {"id": mid, "model": model, "content": content,
            "usage": {"input_tokens": inp, "output_tokens": out, "cache_creation_input_tokens": cw,
                      "cache_read_input_tokens": cr}}}


def write(path: Path, records, extra_lines=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r) for r in records] + list(extra_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_projects(root: Path):
    """A session that exercises every attribution boundary, plus a subagent and a foreign project."""
    proj = root / "C--Users-bob-src-rentd2-api"
    write(proj / "sess1.jsonl", [
        reply("m0", ts(0), inp=10, out=5),                                  # no skill yet
        command("bmad-prd", ts(1)),
        reply("m1", ts(2), inp=1, out=1),                                   # partial usage ...
        reply("m1", ts(2), inp=100, out=50, cw=20, cr=300),                 # ... final usage wins
        reply("m2", ts(3), inp=7, out=3, tool_skill="bmad-architecture"),   # charged to bmad-prd
        reply("m3", ts(4), inp=40, out=10, cr=5),                           # bmad-architecture
        command("clear", ts(5)),
        reply("m4", ts(6), inp=2, out=2),                                   # back to no skill
        command("bmad-agent-qa", ts(7)),
        reply("m5", ts(8), inp=3, out=3),
    ])
    write(proj / "sess1" / "subagents" / "sub1.jsonl", [
        reply("s1", ts(8, hour=10), inp=11, out=1),                         # inherits bmad-agent-qa
    ])
    write(root / "C--Users-bob-other-project" / "x.jsonl", [reply("o1", ts(0), inp=999)])
    return proj


def reporter_rows(projects: Path, out_csv: Path):
    subprocess.run([sys.executable, str(REPORTER), "--projects-dir", str(projects), "--csv", str(out_csv)],
                   check=True, capture_output=True, text=True)
    with out_csv.open(encoding="utf-8") as fh:
        return {r["skill"]: r for r in csv.DictReader(fh)}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "projects"
        make_projects(self.root)
        self.diag = usage.Diagnostics()
        self.events = usage.collect(self.root, CFG, set(), self.diag)
        self.calls = [e for e in self.events if e["event_type"] == "api_call"]
        self.runs = [e for e in self.events if e["event_type"] == "skill_run"]

    def by_skill(self):
        out = {}
        for e in self.calls:
            out.setdefault(e["skill"], []).append(e)
        return out

    def test_attribution_boundaries(self):
        got = {s: sorted(e["input_tokens"] for e in v) for s, v in self.by_skill().items()}
        self.assertEqual(got["(no skill)"], [2, 10])               # before activation and after /clear
        self.assertEqual(got["bmad-prd"], [7, 100])                # includes the call that invoked the Skill tool
        self.assertEqual(got["bmad-architecture"], [40])
        self.assertEqual(got["bmad-agent-qa"], [3, 11])            # main thread + subagent

    def test_final_usage_of_split_response_is_kept_once(self):
        m1 = [e for e in self.calls if e["input_tokens"] == 100]
        self.assertEqual(len(m1), 1)
        self.assertEqual((m1[0]["output_tokens"], m1[0]["cache_write_tokens"], m1[0]["cache_read_tokens"]), (50, 20, 300))

    def test_runs_exclude_clear_and_count_each_switch(self):
        self.assertEqual(sorted(r["skill"] for r in self.runs), ["bmad-agent-qa", "bmad-architecture", "bmad-prd"])

    def test_subagent_is_inherited_and_flagged(self):
        sub = [e for e in self.calls if e["input_tokens"] == 11][0]
        self.assertEqual((sub["skill"], sub["attribution_confidence"]), ("bmad-agent-qa", "inherited"))
        self.assertEqual(self.diag.subagent_transcripts, 1)

    def test_confidence_levels(self):
        conf = {e["input_tokens"]: e["attribution_confidence"] for e in self.calls}
        self.assertEqual((conf[10], conf[100], conf[2]), ("none", "direct", "none"))

    def test_stale_confidence_by_hours_and_by_calls(self):
        hours = usage.attribution_confidence({"skill": "x", "activated_at": ts(0, hour=1), "ts": ts(0, hour=9), "calls_since": 1}, SETTINGS)
        calls = usage.attribution_confidence({"skill": "x", "activated_at": ts(0), "ts": ts(1), "calls_since": 151}, SETTINGS)
        fresh = usage.attribution_confidence({"skill": "x", "activated_at": ts(0), "ts": ts(1), "calls_since": 150}, SETTINGS)
        self.assertEqual((hours, calls, fresh), ("stale", "stale", "direct"))

    def test_foreign_project_is_not_read_and_counted(self):
        self.assertNotIn(999, [e["input_tokens"] for e in self.calls])
        self.assertEqual(self.diag.skipped_project_folders, 1)
        wide = usage.collect(self.root, CFG, set(), usage.Diagnostics(), all_projects=True)
        self.assertIn(999, [e["input_tokens"] for e in wide])

    def test_no_prompt_text_or_user_name_is_kept(self):
        blob = json.dumps(self.events)
        self.assertNotIn(SECRET, blob)
        self.assertNotIn("bob", blob)
        self.assertNotIn("Users", blob)
        self.assertEqual({e["project"] for e in self.events}, {"rentd2-api"})

    def test_events_have_the_documented_schema(self):
        required = {"event_id", "occurred_at", "source", "provider", "model", "project", "repository", "session_id", "skill",
                    "event_type", "input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens",
                    "attribution_confidence", "source_path_hash", "ingested_at", "schema_version"}
        for e in self.events:
            self.assertEqual(set(e), required)
            self.assertTrue(e["occurred_at"].endswith("Z"))
        self.assertEqual(len({e["event_id"] for e in self.events}), len(self.events))

    def test_duplicate_message_ids_across_files_are_dropped_and_reported(self):
        proj = self.root / "C--Users-bob-src-rentd2-api"
        write(proj / "sess2.jsonl", [reply("m0", ts(0), inp=10, out=5)])   # same message id as sess1
        diag = usage.Diagnostics()
        events = usage.collect(self.root, CFG, set(), diag)
        self.assertEqual(diag.duplicate_calls_dropped, 1)
        self.assertEqual(len([e for e in events if e["event_type"] == "api_call"]), len(self.calls))

    def test_data_quality_counters(self):
        proj = self.root / "C--Users-bob-src-rentd2-web"
        write(proj / "bad.jsonl", [
            reply("w1", ts(0)),
            {"type": "assistant", "message": {"id": "w2", "usage": {"input_tokens": 1}}},             # no timestamp
            {"type": "assistant", "timestamp": ts(1), "message": {"usage": {"input_tokens": 1}}},     # no message id
        ], extra_lines=["{not json", "[1, 2]"])
        diag = usage.Diagnostics()
        usage.collect(self.root, CFG, set(), diag)
        self.assertEqual(diag.malformed_lines, 2)
        self.assertEqual(diag.missing_timestamp, 1)
        self.assertEqual(diag.usage_without_id, 1)

    @unittest.skipUnless(REPORTER.exists(), "optional bmad-token-report.py is not installed")
    def test_parity_with_existing_token_reporter(self):
        """The dashboard must not redefine attribution: per-skill numbers equal bmad-token-report.py."""
        ref = reporter_rows(self.root, Path(self.tmp.name) / "ref.csv")
        mine = {}
        for e in self.events:
            row = mine.setdefault(e["skill"], {"runs": 0, "calls": 0, "tokens": 0, "sessions": set()})
            row["sessions"].add(e["session_id"])
            if e["event_type"] == "skill_run":
                row["runs"] += 1
            else:
                row["calls"] += 1
                row["tokens"] += sum(e[c] for c in usage.TOKEN_COLUMNS)
        # the reporter also reads the foreign project; compare only skills present in both views
        self.assertEqual(set(mine) - {"(no skill)"}, set(ref) - {"(no skill)"})
        for skill, row in mine.items():
            if skill == "(no skill)":
                continue  # the reporter's total also includes the foreign project's calls
            theirs = ref[skill]
            self.assertEqual((row["runs"], row["calls"], row["tokens"]),
                             (int(theirs["runs"]), int(theirs["calls"]), int(theirs["total"])), skill)


class CopilotCollectorTests(unittest.TestCase):
    def write_events(self, path: Path, events, trailing=()):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join([*(json.dumps(event) for event in events), *trailing]) + "\n",
                        encoding="utf-8")

    def test_usage_attribution_privacy_and_normalized_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "session-state"
            path = root / "session-secret-id" / "events.jsonl"
            self.write_events(path, [
                {"type": "session.start", "data": {"context": {
                    "repository": "D:/Users/alice/src/rentd2-web",
                    "cwd": "D:/Users/alice/private",
                }}},
                {"type": "session.usage_record", "timestamp": "2026-11-01T10:01:00+01:00",
                 "data": {"usage": {"model": "copilot-model", "inputTokens": 12,
                                    "cacheWriteTokens": 3, "cacheReadTokens": 4, "outputTokens": 5}}},
                {"type": "skill.invoked", "timestamp": "2026-11-01T10:02:00Z",
                 "data": {"name": "bmad-build"}},
                {"type": "session.usage_record", "timestamp": "2026-11-01T10:03:00Z",
                 "data": {"usage": {"model": "copilot-model", "inputTokens": 7, "outputTokens": 2}}},
            ])
            diag = copilot_usage.Diagnostics()
            events = copilot_usage.collect(root, CFG, diag)

        calls = sorted((event for event in events if event["event_type"] == "api_call"),
                       key=lambda event: event["occurred_at"])
        runs = [event for event in events if event["event_type"] == "skill_run"]
        self.assertTrue(diag.available)
        self.assertEqual(diag.usage_records, 2)
        self.assertEqual(diag.skill_runs, 1)
        self.assertEqual([event["skill"] for event in calls], [usage.NO_SKILL, "bmad-build"])
        self.assertEqual([(event["skill"], event["provider"]) for event in runs],
                         [("bmad-build", "github-copilot")])
        self.assertEqual(calls[0]["occurred_at"], "2026-11-01T09:01:00Z")
        self.assertEqual(calls[0]["provider"], "github-copilot")
        self.assertEqual(calls[0]["source"], "copilot-session-state-local")
        self.assertEqual(calls[0]["project"], "rentd2-web")
        self.assertEqual((calls[0]["input_tokens"], calls[0]["cache_write_tokens"],
                          calls[0]["cache_read_tokens"], calls[0]["output_tokens"]), (12, 3, 4, 5))
        blob = json.dumps(events)
        for secret in ("alice", "Users", "private", "session-secret-id"):
            self.assertNotIn(secret, blob)
        self.assertEqual(len({event["event_id"] for event in calls}), 2)

    def test_malformed_timestamps_and_tokens_are_skipped_with_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "session-state"
            self.write_events(root / "session-1" / "events.jsonl", [
                {"type": "session.usage_record", "timestamp": "bad",
                 "data": {"usage": {"inputTokens": 1}}},
                {"type": "session.usage_record", "timestamp": "2026-11-01T10:00:00Z",
                 "data": {"usage": {"inputTokens": "unknown"}}},
                {"type": "session.usage_record", "timestamp": "2026-11-01T10:01:00Z",
                 "data": {"usage": {"inputTokens": 2}}},
            ], ["{broken"])
            diag = copilot_usage.Diagnostics()
            events = copilot_usage.collect(root, CFG, diag)
        self.assertEqual(len(events), 1)
        self.assertEqual((diag.invalid_timestamps, diag.invalid_token_values, diag.malformed_lines), (1, 1, 1))
        self.assertFalse(diag.complete)
        self.assertNotIn(str(root), json.dumps(diag.as_dict()))

    def test_token_values_exceeding_sqlite_range_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "session-state"
            self.write_events(root / "session-1" / "events.jsonl", [
                {"type": "session.usage_record", "timestamp": "2026-11-01T10:00:00Z",
                 "data": {"usage": {"inputTokens": 1 << 63}}},
            ])
            diag = copilot_usage.Diagnostics()
            events = copilot_usage.collect(root, CFG, diag)
        self.assertEqual(events, [])
        self.assertEqual(diag.invalid_token_values, 1)
        self.assertFalse(diag.complete)

    def test_unavailable_source_is_not_zero_and_does_not_raise(self):
        diag = copilot_usage.Diagnostics()
        events = copilot_usage.collect(Path("missing-copilot-source"), CFG, diag)
        self.assertEqual(events, [])
        self.assertFalse(diag.available)
        self.assertFalse(diag.complete)
        self.assertTrue(diag.errors)

    def test_empty_source_reports_no_usage_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "session-state"
            root.mkdir()
            diag = copilot_usage.Diagnostics()
            self.assertEqual(copilot_usage.collect(root, CFG, diag), [])
        self.assertTrue(diag.available)
        self.assertEqual(diag.usage_records, 0)

    def test_inaccessible_event_file_is_reported_without_exposing_its_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "session-state"
            event_file = root / "session-secret" / "events.jsonl"
            event_file.parent.mkdir(parents=True)
            event_file.touch()
            original_open = Path.open

            def deny(path, *args, **kwargs):
                if path == event_file:
                    raise PermissionError("denied")
                return original_open(path, *args, **kwargs)

            diag = copilot_usage.Diagnostics()
            with mock.patch.object(Path, "open", deny):
                self.assertEqual(copilot_usage.collect(root, CFG, diag), [])
        self.assertEqual(diag.unreadable_files, 1)
        self.assertFalse(diag.complete)
        self.assertNotIn(str(event_file), json.dumps(diag.as_dict()))

    def test_copilot_ids_are_namespaced_and_rescans_deduplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "session-state"
            self.write_events(root / "session-1" / "events.jsonl", [
                {"type": "session.usage_record", "timestamp": "2026-11-01T10:00:00Z",
                 "data": {"usage": {"inputTokens": 2}}},
            ])
            events = copilot_usage.collect(root, CFG, copilot_usage.Diagnostics())
            st = usage.Store(Path(tmp) / "store")
            self.assertEqual(st.upsert(events), 1)
            self.assertEqual(st.upsert(copilot_usage.collect(root, CFG, copilot_usage.Diagnostics())), 0)
            session_hash = usage.short_hash("session-1", 16)
            self.assertEqual(events[0]["event_id"], usage.short_hash(f"copilot|{session_hash}|1", 20))
            self.assertNotEqual(events[0]["event_id"], usage.short_hash("api|message-1", 20))
            self.assertEqual(st.count(), 1)
            st.close()


class HelperTests(unittest.TestCase):
    def test_role_group_first_match_wins_and_unmapped_is_kept(self):
        groups = {"pm": ["bmad-prd"], "qa": ["bmad-agent-qa", "bmad-agent-*"], "dev": ["bmad-agent-dev"]}
        self.assertEqual(usage.role_group("bmad-prd", groups), "pm")
        self.assertEqual(usage.role_group("bmad-agent-dev", groups), "qa")   # earlier glob wins: order matters
        self.assertEqual(usage.role_group("something-else", groups), "unmapped")
        self.assertEqual(usage.role_group(usage.NO_SKILL, groups), "no skill")

    def test_project_label_never_leaks_the_path(self):
        self.assertEqual(usage.project_label("C--Users-bob-src-rentd2-api", PATTERN), "rentd2-api")
        self.assertEqual(usage.project_label("-home-bob-rentd2-base--claude-worktrees-x", PATTERN), "rentd2-base")
        label = usage.project_label("C--Users-bob-secret-client", PATTERN)
        self.assertTrue(label.startswith("project-"))
        self.assertNotIn("bob", label)

    def test_timestamps(self):
        self.assertEqual(usage.iso_utc(usage.parse_ts("2026-10-21T10:00:00.123+05:30")), "2026-10-21T04:30:00Z")
        self.assertIsNone(usage.parse_ts("garbage"))
        self.assertIsNone(usage.parse_ts(""))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = usage.Store(Path(self.tmp.name) / "s")
        self.addCleanup(self.store.close)
        root = Path(self.tmp.name) / "p"
        make_projects(root)
        self.events = usage.collect(root, CFG, set(), usage.Diagnostics())

    def test_rescans_never_double_count(self):
        first = self.store.upsert(self.events)
        again = self.store.upsert(self.events)
        self.assertEqual((first, again), (len(self.events), 0))
        self.assertEqual(self.store.count(), len(self.events))

    def test_rescan_updates_usage_of_a_response_that_was_still_streaming(self):
        self.store.upsert(self.events)
        changed = [dict(e, output_tokens=e["output_tokens"] + 1000) if e["event_type"] == "api_call" else e for e in self.events]
        self.store.upsert(changed)
        self.assertEqual(self.store.count(), len(self.events))
        self.assertTrue(all(e["output_tokens"] >= 1000 for e in self.store.events() if e["event_type"] == "api_call"))

    def test_history_survives_when_transcripts_disappear(self):
        self.store.upsert(self.events)
        self.store.upsert([])    # transcripts gone: nothing removes stored history
        self.assertEqual(self.store.count(), len(self.events))

    def test_purge_before_and_all(self):
        self.store.upsert(self.events)
        removed = self.store.purge(before="2026-10-22")
        self.assertEqual((removed, self.store.count()), (len(self.events), 0))
        self.store.upsert(self.events)
        self.assertEqual(self.store.purge(), len(self.events))
        self.assertEqual(self.store.count(), 0)

    def test_purge_before_keeps_newer(self):
        self.store.upsert(self.events)
        self.assertEqual(self.store.purge(before="2026-10-21"), 0)
        self.assertEqual(self.store.count(), len(self.events))

    def test_store_holds_no_text(self):
        self.store.upsert(self.events)
        self.store.db.commit()
        raw = Path(self.store.path).read_bytes()
        self.assertNotIn(SECRET.encode(), raw)


class PricingTests(unittest.TestCase):
    RULE = {"model_match": "claude-test-*", "effective_from": "2026-01-01", "currency": "USD",
            "source": "test fixture", "input": 1.0, "cache_write": 2.0, "cache_read": 0.5, "output": 10.0}

    def event(self, **kw):
        base = {"event_type": "api_call", "model": "claude-test-model", "occurred_at": "2026-10-21T10:00:00Z",
                "input_tokens": 1_000_000, "cache_write_tokens": 1_000_000, "cache_read_tokens": 2_000_000, "output_tokens": 100_000}
        return {**base, **kw}

    def test_no_schedule_means_unknown_not_zero(self):
        rules, warnings = usage.load_price_rules({"pricing": []})
        self.assertEqual((rules, warnings), ([], []))
        self.assertIsNone(usage.estimate_cost(self.event(), rules))

    def test_cost_prices_each_class_separately(self):
        rules, _ = usage.load_price_rules({"pricing": [self.RULE]})
        self.assertAlmostEqual(usage.estimate_cost(self.event(), rules), 1 + 2 + 1 + 1)

    def test_claude_price_rules_never_apply_to_copilot(self):
        rules, _ = usage.load_price_rules({"pricing": [self.RULE]})
        self.assertIsNone(usage.estimate_cost(self.event(provider="github-copilot"), rules))

    def test_unknown_model_or_date_before_effective_stays_unpriced(self):
        rules, _ = usage.load_price_rules({"pricing": [self.RULE]})
        self.assertIsNone(usage.estimate_cost(self.event(model="other"), rules))
        self.assertIsNone(usage.estimate_cost(self.event(model=""), rules))
        self.assertIsNone(usage.estimate_cost(self.event(occurred_at="2025-12-31T00:00:00Z"), rules))
        self.assertIsNone(usage.estimate_cost(self.event(event_type="skill_run"), rules))

    def test_latest_effective_price_wins(self):
        newer = {**self.RULE, "effective_from": "2026-10-01", "input": 5.0}
        rules, _ = usage.load_price_rules({"pricing": [self.RULE, newer]})
        self.assertAlmostEqual(usage.estimate_cost(self.event(), rules), 5 + 2 + 1 + 1)
        self.assertAlmostEqual(usage.estimate_cost(self.event(occurred_at="2026-09-01T00:00:00Z"), rules), 1 + 2 + 1 + 1)

    def test_incomplete_or_mixed_currency_rules_are_rejected_loudly(self):
        bad = [{"model_match": "x", "effective_from": "2026-01-01"},                      # no prices
               {**self.RULE, "source": ""},                                                # no source
               {**self.RULE, "currency": "EUR"},                                           # mixed with the good USD rule
               {**self.RULE, "input": "free"}]
        rules, warnings = usage.load_price_rules({"pricing": [self.RULE, *bad]})
        self.assertEqual(len(rules), 1)
        self.assertEqual(len(warnings), 4)


if __name__ == "__main__":
    unittest.main()
