import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from argparse import Namespace

HERE = Path(__file__).resolve().parent
DASH = HERE.parent
ROOT = DASH.parents[1]
sys.path.insert(0, str(DASH))
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import bmad_dashboard  # noqa: E402
import repo_state  # noqa: E402
import usage  # noqa: E402
import copilot_usage  # noqa: E402
import value  # noqa: E402
from test_usage import CFG, SECRET, make_projects  # noqa: E402

HAS_REPO = (ROOT / "_bmad" / "custom" / "gates" / "gate.py").is_file()


def tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if ".git/" in rel + "/" or "__pycache__" in rel or rel.startswith(".git"):
            continue
        if p.is_file():
            h.update(rel.encode())
            h.update(p.read_bytes())
    return h.hexdigest()


class ParsingTests(unittest.TestCase):
    def test_frontmatter_is_read_defensively(self):
        warn = []
        self.assertEqual(repo_state.parse_frontmatter("---\nstatus: draft\napproved_by: 'Ann'\n---\nbody", "a.md", warn),
                         {"status": "draft", "approved_by": "Ann"})
        self.assertEqual(repo_state.parse_frontmatter("no frontmatter", "b.md", warn), {})
        self.assertEqual(warn, [])
        repo_state.parse_frontmatter("---\nstatus: draft\nnever closed", "c.md", warn)
        self.assertEqual(len(warn), 1)        # reported, not silently dropped

    def test_classify_covers_current_and_legacy_layouts(self):
        c = repo_state.classify
        self.assertEqual(c(("initiative-x", "spec-a", "SPEC.md")), "spec")
        self.assertEqual(c(("initiative-x", "ux-a", "EXPERIENCE.md")), "ux")
        self.assertEqual(c(("initiative-x", "prd-a", "prd-a.md")), "prd")
        self.assertEqual(c(("initiative-x", "plan-thing.md")), "plan")
        self.assertEqual(c(("initiative-x", "archive-v6", "spec-old.md")), "spec")
        self.assertEqual(c(("initiative-x", "tickets.toml")), "tickets")
        self.assertEqual(c(("initiative-x", "foo-requirement", "foo-requirement.md")), "requirement")
        self.assertEqual(c(("initiative-x", "spec-a", "email-template.md")), "supporting")

    def test_manifest_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "manifest.yaml"
            p.write_text("installation:\r\n  version: 6.12.0\r\n  lastUpdated: 2026-09-24T11:59:07.685Z\r\nmodules:\r\n"
                         "  - name: core\r\n    version: 6.12.0\r\n    source: built-in\r\n  - name: bmb\r\n    version: v2.2.2\r\n"
                         "ides:\r\n  - claude-code\r\n  - github-copilot\r\n", encoding="utf-8")
            m = repo_state.parse_manifest(p)
            self.assertEqual(m["installation"]["version"], "6.12.0")
            self.assertEqual([x["name"] for x in m["modules"]], ["core", "bmb"])
            self.assertEqual(m["ides"], ["claude-code", "github-copilot"])
            self.assertFalse(repo_state.parse_manifest(Path(tmp) / "missing.yaml")["available"])


class InventoryTests(unittest.TestCase):
    def test_inventory_flags_stale_ignores_archive_for_staleness_and_reports_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "_bmad-output"
            (out / "initiative-x" / "spec-a").mkdir(parents=True)
            (out / "initiative-x" / "archive-v6").mkdir()
            (out / "initiative-x" / "spec-a" / "SPEC.md").write_text("---\napproved_by: A\napproved_hash: h\n---\n", encoding="utf-8")
            (out / "initiative-x" / "archive-v6" / "spec-old.md").write_text("old", encoding="utf-8")
            (out / "initiative-x" / "broken.md").write_text("---\nnever closed\n", encoding="utf-8")
            (out / "initiative-x" / "latin1.md").write_bytes(b"caf\xe9")
            (out / "initiative-x" / ".memlog.md").write_text("hidden", encoding="utf-8")
            inv = repo_state.artifact_inventory(Path(tmp), out, stale_days=0)   # 0 => anything older than today is stale
            self.assertTrue(inv["available"])
            by = {i["path"].split("/")[-1]: i for i in inv["items"]}
            self.assertNotIn(".memlog.md", by)
            self.assertEqual(inv["ignored_files"], 1)
            self.assertTrue(by["SPEC.md"]["has_approval_fields"])
            self.assertEqual(by["spec-old.md"]["layout"], "archive-v6")
            self.assertFalse(by["spec-old.md"]["stale"])           # archived work is never "stale"
            self.assertEqual(by["SPEC.md"]["last_updated_source"], "file modified time")   # not a git repo: labelled proxy
            self.assertEqual(len(inv["warnings"]), 2)               # unterminated frontmatter + invalid UTF-8

    def test_missing_output_folder_is_unavailable_not_zero(self):
        inv = repo_state.artifact_inventory(Path("."), Path("/nonexistent/_bmad-output"), 30)
        self.assertFalse(inv["available"])
        self.assertIn("reason", inv)

    def test_gate_state_unavailable_has_a_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = repo_state.gate_state(Path(tmp))
            self.assertFalse(g["available"])
            self.assertTrue(g["reason"])


@unittest.skipUnless(HAS_REPO, "needs the real rentd2-base checkout")
class RealRepoTests(unittest.TestCase):
    def test_gate_state_agrees_with_gate_py_status(self):
        """The dashboard must reflect gate.py exactly, never its own interpretation."""
        cli = subprocess.run([sys.executable, str(ROOT / "_bmad/custom/gates/gate.py"), "status"],
                             capture_output=True, text=True, cwd=ROOT).stdout.replace("\r", "")
        expect = {}
        for line in cli.splitlines():
            m = re.match(r"^(APPROVED|BLOCKED|NONE)\s+([^:]+?):?(?:\s+/|$)", line)
            if m:
                expect[m.group(2).strip()] = {"APPROVED": "approved", "BLOCKED": "blocked", "NONE": "none"}[m.group(1)]
        got = {k["label"]: k["state"] for k in repo_state.gate_state(ROOT)["kinds"]}
        self.assertTrue(expect)
        self.assertEqual(got, expect)

    def test_reading_the_repo_changes_nothing(self):
        before = tree_digest(ROOT)
        repo_state.collect_repo_state(ROOT, 30)
        self.assertEqual(tree_digest(ROOT), before)

    def test_repo_snapshot_has_every_section(self):
        s = repo_state.collect_repo_state(ROOT, 30)
        for key in ("gates", "artifacts", "versions", "models", "qa_sync", "hosts", "customization"):
            self.assertIn(key, s)
        self.assertTrue(s["gates"]["available"])
        self.assertTrue(s["artifacts"]["items"])
        self.assertEqual(s["qa_sync"]["problems"], [])


class BuildTests(unittest.TestCase):
    SNAPSHOT = {"allowance": 300.5, "used": 123.125, "reset_on": "2026-12-01",
                "updated_at": "2026-11-05T10:00:00+00:00"}
    NOW = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)

    def allowance(self, snapshot=None, now=None):
        cfg = {} if snapshot is None else {"copilot_allowance": snapshot}
        return bmad_dashboard.copilot_allowance_snapshot(cfg, now or self.NOW)

    def test_allowance_valid_fractional_snapshot(self):
        data = self.allowance(self.SNAPSHOT)
        self.assertEqual(data["status"], "current")
        self.assertEqual(data["remaining"], 177.375)
        self.assertEqual(data["used"], 123.125)
        self.assertEqual(data["source"], "Manual entry")
        self.assertEqual(data["unit"], "premium requests")
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["reset_on"], "2026-12-01")
        self.assertEqual(data["updated_at"], "2026-11-05T10:00:00Z")
        decimal = self.allowance({**self.SNAPSHOT, "allowance": 0.3, "used": 0.1})
        self.assertEqual(decimal["remaining"], 0.2)

    def test_allowance_missing_and_partial_are_unknown(self):
        self.assertEqual(self.allowance()["status"], "not_configured")
        self.assertIsNone(self.allowance()["remaining"])
        for missing in self.SNAPSHOT:
            with self.subTest(missing=missing):
                data = self.allowance({key: value for key, value in self.SNAPSHOT.items() if key != missing})
                self.assertEqual(data["status"], "incomplete")
                self.assertIsNone(data[missing])
                self.assertIsNone(data["remaining"])
                self.assertIn(missing, " ".join(data["warnings"]))

    def test_allowance_malformed_values_are_withheld(self):
        invalid = {"allowance": [-1, True, float("inf"), float("nan"), "300"],
                   "used": [-1, False, float("-inf"), float("nan"), "123"],
                   "reset_on": ["2026-02-30", "20261201", True],
                   "updated_at": ["invalid", "2026-11-05T10:00:00", "2026-12-02T00:00:00Z",
                                  "2026-11-05T13:00:00Z", True]}
        for field, values in invalid.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    data = self.allowance({**self.SNAPSHOT, field: value})
                    self.assertEqual(data["status"], "invalid")
                    self.assertIsNone(data[field])
                    self.assertIsNone(data["remaining"])
                    self.assertIn(field, " ".join(data["warnings"]))
                    json.dumps(data, allow_nan=False)
        self.assertEqual(self.allowance([])["status"], "invalid")

    def test_allowance_exhaustion_and_expiration(self):
        for used, beyond in [(300.5, 0), (301.625, 1.125)]:
            data = self.allowance({**self.SNAPSHOT, "used": used})
            self.assertEqual(data["remaining"], 0)
            self.assertEqual(data["beyond_allowance"], beyond)
        boundary = datetime(2026, 12, 1, tzinfo=timezone.utc)
        data = self.allowance(self.SNAPSHOT, boundary)
        self.assertEqual(data["status"], "expired")
        self.assertIsNone(data["remaining"])
        self.assertIsNone(data["beyond_allowance"])
        self.assertTrue(data["warnings"])
        offset = self.allowance({**self.SNAPSHOT, "updated_at": "2026-11-05T11:00:00+01:00"})
        self.assertEqual(offset["updated_at"], "2026-11-05T10:00:00Z")

    def test_allowance_optimization_guide_calculations(self):
        # Test normal case: remaining=100, reset in 5 days → daily_budget=20
        data = self.allowance({**self.SNAPSHOT, "allowance": 120, "used": 20},
                              datetime(2026, 11, 26, 12, tzinfo=timezone.utc))
        self.assertEqual(data["status"], "current")
        self.assertEqual(data["remaining"], 100)
        self.assertEqual(data["days_remaining"], 5)
        self.assertEqual(data["daily_budget"], 20.0)

        # Test tight case: remaining=10, reset in 1 day → daily_budget=10
        data = self.allowance({**self.SNAPSHOT, "allowance": 20, "used": 10},
                              datetime(2026, 11, 30, 12, tzinfo=timezone.utc))
        self.assertEqual(data["status"], "current")
        self.assertEqual(data["remaining"], 10)
        self.assertEqual(data["days_remaining"], 1)
        self.assertEqual(data["daily_budget"], 10.0)

        # Test exhausted case: remaining=0, reset in 5 days → daily_budget=0
        data = self.allowance({**self.SNAPSHOT, "used": 300.5})
        self.assertEqual(data["status"], "current")
        self.assertEqual(data["remaining"], 0)
        self.assertEqual(data["days_remaining"], 26)
        self.assertEqual(data["daily_budget"], 0.0)

        # Test user's example: remaining=177.375, reset in 25 days
        data = self.allowance(self.SNAPSHOT)
        self.assertEqual(data["status"], "current")
        self.assertEqual(data["remaining"], 177.375)
        self.assertEqual(data["days_remaining"], 26)
        self.assertAlmostEqual(data["daily_budget"], 177.375 / 26, places=5)

        # Test edge case: reset today → no days_remaining or daily_budget
        data = self.allowance(self.SNAPSHOT, datetime(2026, 12, 1, 0, 0, 1, tzinfo=timezone.utc))
        self.assertEqual(data["status"], "expired")
        self.assertIsNone(data["days_remaining"])
        self.assertIsNone(data["daily_budget"])

        # Test edge case: fractional daily budget
        data = self.allowance({**self.SNAPSHOT, "allowance": 45, "used": 0},
                              datetime(2026, 11, 5, 12, tzinfo=timezone.utc))
        self.assertEqual(data["status"], "current")
        self.assertEqual(data["remaining"], 45)
        self.assertEqual(data["days_remaining"], 26)
        self.assertAlmostEqual(data["daily_budget"], 45.0 / 26, places=5)

    def test_allowance_config_build_is_isolated_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            store = self.build(tmp)
            baseline = json.loads((self.run_cli(tmp, store, "--no-repo") / "dashboard-data.json").read_text())
            config = tmp / "personal.toml"
            config.write_text('[copilot_allowance]\nallowance = 300.5\nused = 123.125\n'
                              'reset_on = "2099-12-01"\nupdated_at = "2026-01-01T10:00:00Z"\n'
                              'account = "private-account-id"\ntoken = "private-credential"\n')
            cfg = bmad_dashboard.load_config(config)
            self.assertIn("copilot_allowance", cfg)
            out = tmp / "configured"
            result = subprocess.run([sys.executable, str(DASH / "bmad_dashboard.py"), "--config", str(config),
                                     "--store-dir", str(store), "build", "--no-repo", "--out", str(out)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads((out / "dashboard-data.json").read_text())
            html = (out / "dashboard.html").read_text()
            self.assertEqual(data["copilot_allowance"]["remaining"], 177.375)
            self.assertEqual(data["pricing"], baseline["pricing"])
            self.assertEqual(data["value"]["tasks"], baseline["value"]["tasks"])
            embedded = json.loads(re.search(r'<script id="bmad-data" type="application/json">(.*?)</script>', html, re.S).group(1))
            self.assertEqual(embedded, data)
            for private in ("private-account-id", "private-credential", str(config)):
                self.assertNotIn(private, html + json.dumps(data))
            self.assertEqual(data["copilot_allowance"]["reset_on"], "2099-12-01")   # UTC date boundary, kept in the data

    def test_allowance_unavailable_states_and_warnings_reach_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            store = self.build(tmp)
            args = Namespace(collect=False, store_dir=str(store), no_repo=True, out=str(tmp / "out"))
            cases = [(None, "not_configured"), ({"used": 1}, "incomplete"),
                     ({**self.SNAPSHOT, "used": "private-invalid-value"}, "invalid"),
                     (self.SNAPSHOT, "expired")]
            for raw, status in cases:
                with self.subTest(status=status):
                    expected = self.allowance(raw, datetime(2026, 12, 2, tzinfo=timezone.utc))
                    cfg = bmad_dashboard.load_config(None)
                    if raw is not None:
                        cfg["copilot_allowance"] = raw
                    with patch.object(bmad_dashboard, "copilot_allowance_snapshot", return_value=expected), patch("builtins.print") as printed:
                        self.assertEqual(bmad_dashboard.cmd_build(args, cfg), 0)
                    html = (tmp / "out/dashboard.html").read_text()
                    data = json.loads((tmp / "out/dashboard-data.json").read_text())
                    self.assertEqual(data["copilot_allowance"]["status"], status)
                    self.assertIsNone(data["copilot_allowance"]["remaining"])
                    self.assertNotIn("private-invalid-value", html + json.dumps(data))
                    for warning in expected["warnings"]:
                        self.assertIn(warning, " ".join(str(call) for call in printed.call_args_list))
                    embedded = json.loads(re.search(r'<script id="bmad-data" type="application/json">(.*?)</script>', html, re.S).group(1))
                    self.assertEqual(embedded["copilot_allowance"], expected)

    def build(self, tmp: Path, **overrides):
        projects = tmp / "projects"
        make_projects(projects)
        store = tmp / "store"
        cfg = {**CFG, "store": {"dir": str(store), "retention_days": 0}, **overrides}
        events = usage.collect(projects, cfg, set(), usage.Diagnostics())
        st = usage.Store(store)
        st.upsert(events)
        st.set_meta("last_scan", {"at": "2026-10-21T12:00:00Z", "diagnostics": usage.Diagnostics().as_dict()})
        st.close()
        return store

    def run_cli(self, tmp: Path, store: Path, *extra):
        out = tmp / "out"
        done = subprocess.run([sys.executable, str(DASH / "bmad_dashboard.py"), "--store-dir", str(store), "build",
                               "--out", str(out), *extra], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return out

    def test_page_is_self_contained_safe_and_matches_the_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            projects = tmp / "projects"
            proj = make_projects(projects)
            # free-text fields (here the model string) must not be able to break out of the data block
            from test_usage import reply, write
            write(proj / "evil.jsonl", [reply("evil1", "2026-10-21T11:00:00.000Z", model="</script><script>alert(1)</script><!--")])
            store = tmp / "store"
            st = usage.Store(store)
            st.upsert(usage.collect(projects, CFG, set(), usage.Diagnostics()))
            st.close()
            out = self.run_cli(tmp, store, "--root", str(ROOT) if HAS_REPO else str(tmp))
            html = (out / "dashboard.html").read_text(encoding="utf-8")
            self.assertEqual(html.count("</script>"), 2, "data block must not be terminable by data")
            self.assertNotIn(SECRET, html)
            self.assertNotRegex(html, r"https?://", "page must not reference the network")
            data = json.loads(re.search(r'<script id="bmad-data" type="application/json">(.*?)</script>', html, re.S).group(1))
            self.assertEqual(data, json.loads((out / "dashboard-data.json").read_text(encoding="utf-8")))
            self.assertFalse(data["pricing"]["enabled"])
            self.assertIn("Local Claude Code", data["meta"]["scope"])

    def test_usage_totals_reconcile_with_the_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            store = self.build(tmp)
            out = self.run_cli(tmp, store, "--no-repo")
            data = json.loads((out / "dashboard-data.json").read_text(encoding="utf-8"))
            st = usage.Store(store)
            evs = list(st.events())
            st.close()
            calls = [e for e in evs if e["event_type"] == "api_call"]
            everything = next(p for p in data["value"]["periods"] if p["id"] == "all")["usage"]
            self.assertEqual(everything["api_events"], len(calls))
            self.assertEqual(everything["tokens"], sum(sum(e[c] for c in usage.TOKEN_COLUMNS) for e in calls))
            self.assertEqual(everything["runs"], len([e for e in evs if e["event_type"] == "skill_run"]))
            self.assertEqual(sum(p["tokens"] for p in everything["by_provider"]), everything["tokens"])
            self.assertIsNone(data["repo"])

    def test_cost_is_off_without_a_schedule_and_unpriced_share_is_kept_with_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            store = self.build(tmp)
            st = usage.Store(store)
            dated = [(e["occurred_at"][:10], e) for e in st.events()]
            st.close()
            n_calls = sum(1 for _, e in dated if e["event_type"] == "api_call")
            off = value.usage_summary(dated, {"rules": []})
            self.assertEqual((off["priced"], off["unpriced"], off["cost"]), (0, n_calls, 0.0))
            self.assertTrue(all(p["cost"] is None for p in off["by_provider"]))     # unknown, never zero
            rule = {"model_match": "claude-nomatch-*", "effective_from": "2026-01-01", "currency": "USD", "source": "t",
                    "input": 1, "cache_write": 1, "cache_read": 1, "output": 1}
            none_priced = value.usage_summary(dated, {"rules": [rule]})
            self.assertEqual((none_priced["priced"], none_priced["unpriced"]), (0, n_calls))   # all unpriced, never guessed
            rule["model_match"] = "claude-test-*"
            priced = value.usage_summary(dated, {"rules": [rule]})
            self.assertEqual((priced["priced"], priced["unpriced"]), (n_calls, 0))

    def test_provider_totals_are_separate_and_copilot_stays_unpriced(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            projects = tmp / "projects"
            make_projects(projects)
            copilot_root = tmp / "copilot"
            session = copilot_root / "session-private-id"
            session.mkdir(parents=True)
            (session / "events.jsonl").write_text("\n".join([
                json.dumps({"type": "session.start", "data": {"context": {
                    "repository": "D:/Users/alice/src/rentd2-web"}}}),
                json.dumps({"type": "session.usage_record", "timestamp": "2026-11-01T10:00:00Z",
                            "data": {"usage": {"model": "claude-test-model", "inputTokens": 999,
                                               "outputTokens": 1}}}),
            ]) + "\n", encoding="utf-8")
            events = usage.collect(projects, CFG, set(), usage.Diagnostics())
            events.extend(copilot_usage.collect(copilot_root, CFG, copilot_usage.Diagnostics()))
            rule = {"model_match": "claude-test-*", "effective_from": "2026-01-01",
                    "currency": "USD", "source": "test", "input": 1, "cache_write": 1,
                    "cache_read": 1, "output": 1}
            dated = [(e["occurred_at"][:10], e) for e in events]
            summary = value.usage_summary(dated, {"rules": [rule]})
            by = {p["provider"]: p for p in summary["by_provider"]}
            self.assertEqual(by["github-copilot"]["tokens"], 1000)
            self.assertIsNone(by["github-copilot"]["cost"])                     # Copilot stays unpriced
            self.assertEqual(by["github-copilot"]["unpriced"], by["github-copilot"]["events"])
            self.assertGreater(by["anthropic"]["tokens"], 0)
            self.assertEqual(by["anthropic"]["unpriced"], 0)
            self.assertEqual(summary["unpriced"], by["github-copilot"]["events"])

    def test_collect_cli_handles_absent_copilot_and_retains_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            projects = tmp / "projects"
            make_projects(projects)
            copilot_root = tmp / "copilot"
            session = copilot_root / "session-1"
            session.mkdir(parents=True)
            (session / "events.jsonl").write_text(json.dumps({
                "type": "session.usage_record", "timestamp": "2026-11-01T10:00:00Z",
                "data": {"usage": {"inputTokens": 4}},
            }) + "\n", encoding="utf-8")
            store = tmp / "store"
            def collect(source):
                return subprocess.run([
                    sys.executable, str(DASH / "bmad_dashboard.py"), "--store-dir", str(store), "collect",
                    "--projects-dir", str(projects), "--copilot-session-state-dir", str(source),
                ], capture_output=True, text=True)
            first = collect(copilot_root)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn("Copilot: 1 usage records", first.stdout)
            second = collect(tmp / "missing-copilot")
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("Copilot: unavailable/not collected", second.stdout)
            st = usage.Store(store)
            self.assertEqual(len([event for event in st.events() if event["provider"] == "github-copilot"]), 1)
            scan = st.get_meta("last_scan")
            st.close()
            self.assertEqual(scan["sources"]["copilot"], "unavailable")

    def test_build_collect_continues_when_claude_transcripts_are_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            copilot_root = tmp / "copilot"
            session = copilot_root / "session-1"
            session.mkdir(parents=True)
            (session / "events.jsonl").write_text(json.dumps({
                "type": "session.usage_record", "timestamp": "2026-11-01T10:00:00Z",
                "data": {"usage": {"inputTokens": 4}},
            }) + "\n", encoding="utf-8")
            out = tmp / "out"
            result = subprocess.run([
                sys.executable, str(DASH / "bmad_dashboard.py"), "--store-dir", str(tmp / "store"), "build",
                "--collect", "--no-repo", "--out", str(out),
                "--projects-dir", str(tmp / "missing-claude"),
                "--copilot-session-state-dir", str(copilot_root),
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Claude: unavailable/not collected", result.stdout)
            self.assertIn("Copilot: 1 usage records", result.stdout)
            data = json.loads((out / "dashboard-data.json").read_text(encoding="utf-8"))
            self.assertEqual(data["meta"]["sources"]["claude"], "unavailable")
            self.assertEqual(data["meta"]["sources"]["copilot"], "available")

    def test_generated_page_exposes_provider_filter_and_safe_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            projects = tmp / "projects"
            make_projects(projects)
            copilot_root = tmp / "copilot"
            session = copilot_root / "session-secret-id"
            session.mkdir(parents=True)
            (session / "events.jsonl").write_text("\n".join([
                json.dumps({"type": "session.start", "data": {"context": {
                    "repository": "D:/Users/alice/src/rentd2-web"}}}),
                json.dumps({"type": "session.usage_record", "timestamp": "2026-11-01T10:00:00Z",
                            "data": {"usage": {"inputTokens": 123, "outputTokens": 7}}}),
            ]) + "\n", encoding="utf-8")
            store = tmp / "store"
            out = self.run_cli(tmp, store, "--no-repo", "--collect",
                               "--projects-dir", str(projects),
                               "--copilot-session-state-dir", str(copilot_root))
            html = (out / "dashboard.html").read_text(encoding="utf-8")
            data = json.loads((out / "dashboard-data.json").read_text(encoding="utf-8"))
            self.assertIn("Not measured yet", html)
            self.assertIn("No data in this period", html)
            self.assertIn("not premium requests or cost", html)
            self.assertNotRegex(html, r"https?://")
            self.assertIn("github-copilot", [p["provider"] for p in data["value"]["periods"][0]["usage"]["by_provider"]])
            self.assertNotIn("alice", html)
            self.assertNotIn("session-secret-id", html)
            self.assertEqual(data["meta"]["sources"]["copilot"], "available")
            copilot = next(p for p in data["value"]["periods"][0]["usage"]["by_provider"] if p["provider"] == "github-copilot")
            self.assertEqual(copilot["tokens"], 130)
            self.assertIsNone(copilot["cost"])
            self.assertEqual(data["value"]["periods"][0]["cost"]["status"], "not_measured")   # no price list set

    def test_collect_help_includes_copilot_root_option(self):
        result = subprocess.run([sys.executable, str(DASH / "bmad_dashboard.py"), "collect", "--help"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--copilot-session-state-dir", result.stdout)

    def test_empty_store_builds_with_a_clear_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            out = tmp / "out"
            done = subprocess.run([sys.executable, str(DASH / "bmad_dashboard.py"), "--store-dir", str(tmp / "s"), "build",
                                   "--out", str(out), "--no-repo"], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("history store is empty", done.stdout)

    def test_purge_requires_explicit_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.build(Path(tmp))
            run = lambda *a: subprocess.run([sys.executable, str(DASH / "bmad_dashboard.py"), "--store-dir", str(store), "purge", *a],
                                            capture_output=True, text=True)
            self.assertEqual(run("--all").returncode, 2)
            self.assertEqual(run("--yes").returncode, 2)
            st = usage.Store(store)
            self.assertGreater(st.count(), 0)
            st.close()
            self.assertEqual(run("--all", "--yes").returncode, 0)
            st = usage.Store(store)
            self.assertEqual(st.count(), 0)
            st.close()


if __name__ == "__main__":
    unittest.main()
