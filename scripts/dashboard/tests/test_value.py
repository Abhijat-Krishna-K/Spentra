import json
import math
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DASH = HERE.parent
sys.path.insert(0, str(DASH))
sys.dont_write_bytecode = True

import usage  # noqa: E402
import value  # noqa: E402

LOG_OK = {"status": "loaded", "name": "t.csv", "rows_read": 0, "rows_used": 0, "rows_ignored": 0}
PRICING = {"enabled": True, "currency": "USD", "sources": ["test"], "warnings": []}
RULE = {"model_match": "claude-*", "effective_from": "2026-01-01", "currency": "USD", "source": "test",
        "input": 10, "cache_write": 0, "cache_read": 0, "output": 0}      # 10 USD per million input tokens


def ctx(**kw):
    base = {"min_n": 2, "sizes": ["small", "medium", "large"], "baselines": {}, "log": dict(LOG_OK), "total_tasks": 0, "rate": None,
            "currency": "", "rate_source": "", "same_scope": False, "rules": [], "pricing": {"enabled": False, "currency": "",
            "sources": [], "warnings": []}, "copilot": None}
    base.update(kw)
    return base


def task(size, method, actual, day="2026-11-03", rework=None, cause=None):
    return {"date": day, "size": size, "method": method, "actual": float(actual),
            "rework": None if rework is None else float(rework), "cause": cause}


def event(day="2026-11-03", provider="anthropic", skill="bmad-build", tokens=1_000_000, kind="api_call"):
    return {"event_id": f"{day}{provider}{skill}{tokens}", "occurred_at": day + "T10:00:00Z", "provider": provider,
            "model": "claude-x" if provider == "anthropic" else "", "skill": skill, "event_type": kind, "input_tokens": tokens,
            "cache_write_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0}


def summary(events, rules=None):
    return value.usage_summary([(e["occurred_at"][:10], e) for e in events], {"rules": rules or []})


def time_of(tasks, **kw):
    c = ctx(**kw)
    rows = value.compare_sizes(tasks, c)
    return value.time_saved(tasks, rows, c), rows


BASELINE_SMALL = {"small": {"minutes": 120.0, "low": 100.0, "high": 140.0, "source": "test baseline"}}
SMALL_BMAD = [task("small", "bmad", a) for a in (60, 80, 100)]          # saves 60 + 40 + 20 = 120 min against 120


class TaskLogTests(unittest.TestCase):
    def read(self, text, sizes=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.csv"
            path.write_text(text, encoding="utf-8")
            return value.load_task_log(path, sizes or list(value.DEFAULT_SIZES))

    def test_missing_file_is_not_provided_and_empty_file_is_empty(self):
        tasks, issues, info = value.load_task_log(Path("/nonexistent/none.csv"), ["small"])
        self.assertEqual((tasks, issues, info["status"]), ([], [], "not_provided"))
        _, _, info = self.read("date,size,method,actual_minutes\n")
        self.assertEqual(info["status"], "empty")

    def test_valid_rows_blank_rework_is_unknown_and_zero_is_zero(self):
        tasks, issues, info = self.read("date,size,method,actual_minutes,rework_minutes,rework_cause\n"
                                        "2026-11-03,medium,bmad,240,30,bmad\n2026-11-04,small,bmad,90,0,\n"
                                        "2026-11-05,small,without_bmad,100,,\n2026-11-06,small,bmad,50,10,\n")
        self.assertEqual((info["status"], info["rows_used"], issues), ("loaded", 4, []))
        self.assertEqual([t["rework"] for t in tasks], [30.0, 0.0, None, 10.0])
        self.assertEqual([t["cause"] for t in tasks], ["bmad", None, None, "unknown"])   # rework without a cause is unknown

    def test_bad_rows_are_ignored_and_reported_by_line(self):
        tasks, issues, info = self.read("date,size,method,actual_minutes,rework_minutes,rework_cause\n"
                                        "2026-11-03,medium,bmad,240,,\n"
                                        "03/11/2026,medium,bmad,240,,\n"
                                        "2026-11-03,huge,bmad,240,,\n"
                                        "2026-11-03,medium,maybe,240,,\n"
                                        "2026-11-03,medium,bmad,0,,\n"
                                        "2026-11-03,medium,bmad,60,90,\n"
                                        "2026-11-03,medium,bmad,60,5,sunspots\n")
        self.assertEqual((len(tasks), info["rows_read"], info["rows_ignored"]), (1, 7, 6))
        self.assertEqual(len(issues), 6)
        self.assertTrue(issues[0].startswith("Line 3 ignored"))

    def test_missing_required_column_reads_nothing(self):
        tasks, issues, info = self.read("date,size,actual_minutes\n2026-11-03,small,5\n")
        self.assertEqual((tasks, info["status"]), ([], "invalid"))
        self.assertIn("method", issues[0])

    def test_free_text_columns_are_ignored_and_never_kept(self):
        tasks, issues, _ = self.read("date,size,method,actual_minutes,notes\n2026-11-03,small,bmad,30,SECRET-TASK-TITLE\n")
        self.assertEqual(len(tasks), 1)
        self.assertNotIn("SECRET-TASK-TITLE", json.dumps(tasks) + json.dumps(issues))
        self.assertIn("notes", issues[0])


class StatisticsTests(unittest.TestCase):
    def test_welch_difference_and_range(self):
        diff, low, high = value.welch([300, 340], [200, 240])
        half = 4.303 * math.sqrt(800)                     # df = 2
        self.assertAlmostEqual(diff, 100)
        self.assertAlmostEqual(low, 100 - half, places=3)
        self.assertAlmostEqual(high, 100 + half, places=3)

    def test_identical_spread_free_samples_give_a_point(self):
        self.assertEqual(value.welch([100, 100], [80, 80]), (20.0, 20.0, 20.0))

    def test_t_critical_never_understates(self):
        self.assertEqual(value.t_critical(1), 12.706)
        self.assertEqual(value.t_critical(11.9), 2.228)     # the lower table row: wider, more cautious
        self.assertEqual(value.t_critical(500), 1.960)


class ComparisonTests(unittest.TestCase):
    def test_logged_tasks_without_bmad_are_the_reference_when_there_are_enough(self):
        tasks = [task("medium", "bmad", 200), task("medium", "bmad", 240), task("medium", "without_bmad", 300), task("medium", "without_bmad", 340)]
        (row,) = value.compare_sizes(tasks, ctx())
        self.assertEqual((row["method"], row["used"]), ("logged_without_bmad", True))
        self.assertAlmostEqual(row["saved"], 200)                       # 100 min per task x 2 tasks
        self.assertLess(row["low"], row["saved"])
        self.assertGreater(row["high"], row["saved"])

    def test_logged_comparison_wins_over_a_baseline(self):
        tasks = [task("small", "bmad", 50), task("small", "bmad", 60), task("small", "without_bmad", 100), task("small", "without_bmad", 110)]
        (row,) = value.compare_sizes(tasks, ctx(baselines=BASELINE_SMALL))
        self.assertEqual(row["method"], "logged_without_bmad")

    def test_baseline_is_used_when_too_few_tasks_were_logged_without_bmad(self):
        (row,) = value.compare_sizes(SMALL_BMAD + [task("small", "without_bmad", 100)], ctx(baselines=BASELINE_SMALL))
        self.assertEqual((row["method"], row["saved"], row["low"], row["high"]), ("documented_baseline", 120.0, 60.0, 180.0))

    def test_baseline_without_low_and_high_has_no_range(self):
        base = {"small": {"minutes": 120.0, "low": None, "high": None, "source": "s"}}
        (row,) = value.compare_sizes(SMALL_BMAD, ctx(baselines=base))
        self.assertEqual((row["saved"], row["low"], row["high"]), (120.0, None, None))

    def test_too_few_bmad_tasks_or_no_reference_means_no_comparison(self):
        (row,) = value.compare_sizes([task("small", "bmad", 60)], ctx(baselines=BASELINE_SMALL))
        self.assertFalse(row["used"])
        self.assertIn("at least 2", row["reason"])
        (row,) = value.compare_sizes(SMALL_BMAD, ctx())
        self.assertFalse(row["used"])
        self.assertIn("no documented baseline", row["reason"])

    def test_sizes_are_never_mixed(self):
        tasks = SMALL_BMAD + [task("large", "without_bmad", 900), task("large", "without_bmad", 950)]
        rows = value.compare_sizes(tasks, ctx(baselines=BASELINE_SMALL))
        self.assertEqual([(r["size"], r["method"]) for r in rows], [("small", "documented_baseline"), ("large", "none")])


class TimeSavedTests(unittest.TestCase):
    def test_no_log_is_not_measured_and_says_what_is_needed(self):
        m, _ = time_of([], log={**LOG_OK, "status": "not_provided"})
        self.assertEqual((m["state"], m["status"]), ("not_measured", "not_measured"))
        self.assertTrue(any("task log" in n for n in m["needs"]))

    def test_no_tasks_in_period_is_no_data_not_zero(self):
        m, _ = time_of([], total_tasks=7)
        self.assertEqual((m["state"], m["status"]), ("no_data", "no_data"))
        self.assertIn("7 task(s) in other periods", m["summary"])
        self.assertEqual(m["headline"], "")

    def test_a_real_zero_is_a_value(self):
        m, _ = time_of([task("small", "bmad", 100), task("small", "bmad", 100)], baselines={"small": {"minutes": 100.0, "low": None, "high": None, "source": "s"}})
        self.assertEqual((m["state"], m["headline"]), ("value", "0 min saved"))

    def test_saving_with_range_and_money(self):
        m, _ = time_of(SMALL_BMAD, baselines=BASELINE_SMALL, rate=60.0, currency="USD", rate_source="finance")
        self.assertEqual((m["state"], m["status"], m["headline"]), ("value", "estimated", "2 h saved"))
        self.assertEqual(m["range"], "Range: +1 h to +3 h")
        self.assertAlmostEqual(m["money"], 120.0)
        self.assertIn("120.00 USD", m["summary"])
        self.assertTrue(all(m["how"].get(k) for k in ("counted", "compared", "formula", "coverage", "assumptions", "limits")))

    def test_a_loss_is_reported_as_lost(self):
        m, _ = time_of([task("small", "bmad", 150), task("small", "bmad", 170)], baselines=BASELINE_SMALL)
        self.assertEqual(m["headline"], "1 h 20 min lost")      # 120-150 and 120-170 => -80 min

    def test_partly_compared_work_is_incomplete(self):
        tasks = SMALL_BMAD + [task("large", "bmad", 500), task("large", "bmad", 520)]
        m, _ = time_of(tasks, baselines=BASELINE_SMALL)
        self.assertEqual(m["status"], "incomplete")
        self.assertIn("3 of 5", m["summary"])
        self.assertTrue(any(l.startswith("large:") for l in m["how"]["limits"]))

    def test_bmad_tasks_with_no_reference_are_not_measured(self):
        m, _ = time_of(SMALL_BMAD)
        self.assertEqual(m["state"], "not_measured")
        self.assertTrue(m["how"]["limits"])

    def test_no_range_is_stated_not_invented(self):
        base = {"small": {"minutes": 120.0, "low": None, "high": None, "source": "s"}}
        m, _ = time_of(SMALL_BMAD, baselines=base)
        self.assertEqual(m["range"], "")
        self.assertTrue(any("No range" in l for l in m["how"]["limits"]))


class ReworkTests(unittest.TestCase):
    def test_blank_rework_is_not_zero(self):
        m = value.rework([task("small", "bmad", 60)], ctx())
        self.assertEqual((m["state"], m["status"]), ("not_measured", "not_measured"))

    def test_recorded_zero_is_a_measured_zero(self):
        m = value.rework([task("small", "bmad", 60, rework=0), task("small", "bmad", 60, rework=0)], ctx())
        self.assertEqual((m["state"], m["status"], m["headline"]), ("value", "measured", "0 min"))
        self.assertIn("No rework was linked to BMAD", m["summary"])

    def test_only_rework_the_team_blamed_on_bmad_is_counted(self):
        tasks = [task("small", "bmad", 60, rework=20, cause="bmad"), task("small", "bmad", 60, rework=15, cause="other"),
                 task("small", "bmad", 60, rework=10, cause="unknown"), task("small", "without_bmad", 60, rework=30, cause="bmad")]
        m = value.rework(tasks, ctx())
        self.assertEqual((m["minutes"], m["other"], m["unknown"], m["status"]), (20.0, 15.0, 10.0, "measured"))
        self.assertIn("neither is counted against BMAD", m["summary"])

    def test_partly_recorded_is_incomplete_and_no_tasks_is_no_data(self):
        m = value.rework([task("small", "bmad", 60, rework=5, cause="bmad"), task("small", "bmad", 60)], ctx())
        self.assertEqual(m["status"], "incomplete")
        self.assertEqual(value.rework([], ctx())["state"], "no_data")


class AiCostTests(unittest.TestCase):
    def test_nothing_collected_is_not_measured_and_empty_period_is_no_data(self):
        self.assertEqual(value.ai_cost(summary([]), ctx(pricing=PRICING), 0)["state"], "not_measured")
        self.assertEqual(value.ai_cost(summary([]), ctx(pricing=PRICING), 12)["state"], "no_data")

    def test_without_a_price_list_tokens_are_volume_not_cost(self):
        m = value.ai_cost(summary([event()]), ctx(), 1)
        self.assertEqual((m["state"], m["headline"]), ("not_measured", ""))
        self.assertIn("volume, not cost", m["summary"])

    def test_fully_priced_usage_is_measured(self):
        m = value.ai_cost(summary([event(), event()], [RULE]), ctx(pricing=PRICING, rules=[RULE]), 2)
        self.assertEqual((m["status"], m["headline"], m["cost"]), ("measured", "20.00 USD", 20.0))

    def test_copilot_stays_unpriced_so_cost_is_incomplete(self):
        u = summary([event(), event(provider="github-copilot", tokens=500)], [RULE])
        m = value.ai_cost(u, ctx(pricing=PRICING, rules=[RULE]), 2)
        self.assertEqual(m["status"], "incomplete")
        self.assertIn("1 of 2", m["summary"])
        self.assertIn("1 are Copilot", m["summary"])

    def test_cost_covers_all_recorded_usage_and_reports_the_bmad_share_separately(self):
        u = summary([event(skill="bmad-build"), event(skill="(no skill)")], [RULE])
        self.assertEqual((u["cost"], u["bmad_cost"]), (20.0, 10.0))


class NetValueTests(unittest.TestCase):
    def setUp(self):
        self.c = ctx(baselines=BASELINE_SMALL, rate=60.0, currency="USD", rate_source="finance", pricing=PRICING, rules=[RULE], same_scope=True)
        self.time, _ = time_of(SMALL_BMAD, baselines=BASELINE_SMALL, rate=60.0, currency="USD", rate_source="finance")
        self.cost = value.ai_cost(summary([event()], [RULE]), self.c, 1)        # 10.00 USD

    def test_net_is_time_value_minus_ai_cost_with_range(self):
        m = value.net_value(self.time, self.cost, self.c)
        self.assertEqual((m["state"], m["status"]), ("value", "estimated"))
        self.assertAlmostEqual(m["net"], 110.0)                                   # 120 USD of time - 10 USD of AI
        self.assertEqual((m["headline"], m["range"]), ("110.00 USD net gain", "Range: +50.00 USD to +170.00 USD"))
        self.assertIn("hourly rate", " ".join(m["how"]["assumptions"]).lower() + m["how"]["formula"].lower())

    def test_a_net_loss_is_labelled_a_loss(self):
        pricey = value.ai_cost(summary([event(tokens=30_000_000)], [RULE]), self.c, 1)   # 300 USD
        m = value.net_value(self.time, pricey, self.c)
        self.assertEqual(m["headline"], "180.00 USD net loss")

    def test_no_hourly_rate_means_not_measured(self):
        m = value.net_value(self.time, self.cost, ctx(pricing=PRICING, same_scope=True))
        self.assertEqual(m["state"], "not_measured")
        self.assertTrue(any("hourly rate" in n for n in m["needs"]))

    def test_unconfirmed_scope_gives_an_upper_bound_not_a_net_value(self):
        m = value.net_value(self.time, self.cost, {**self.c, "same_scope": False})
        self.assertEqual((m["status"], m["headline"]), ("incomplete", "Not final"))
        self.assertAlmostEqual(m["upper_bound"], 170.0)                           # top of range (180) minus known AI cost (10)
        self.assertTrue(any("same_scope_as_usage" in n for n in m["needs"]))
        self.assertNotIn("net", m)

    def test_unpriced_usage_or_no_price_list_is_incomplete(self):
        partial = value.ai_cost(summary([event(), event(provider="github-copilot")], [RULE]), self.c, 2)
        self.assertEqual(value.net_value(self.time, partial, self.c)["status"], "incomplete")
        none = value.ai_cost(summary([event()]), {**self.c, "pricing": {**PRICING, "enabled": False}}, 1)
        m = value.net_value(self.time, none, {**self.c, "pricing": {**PRICING, "enabled": False}})
        self.assertEqual(m["status"], "incomplete")
        self.assertTrue(any("price list" in n for n in m["needs"]))

    def test_currency_mismatch_blocks_a_net_value(self):
        m = value.net_value(self.time, self.cost, {**self.c, "currency": "EUR"})
        self.assertEqual(m["status"], "incomplete")
        self.assertTrue(any("One currency" in n for n in m["needs"]))

    def test_upstream_states_carry_through(self):
        no_data, _ = time_of([])
        self.assertEqual(value.net_value(no_data, self.cost, self.c)["state"], "no_data")
        missing, _ = time_of([], log={**LOG_OK, "status": "not_provided"})
        self.assertEqual(value.net_value(missing, self.cost, self.c)["state"], "not_measured")


class SettingsTests(unittest.TestCase):
    def test_baseline_needs_a_source_and_a_valid_range(self):
        good = {"size": "small", "minutes": 100, "low": 80, "high": 120, "source": "tracker, Q1"}
        out, warnings = value.load_baselines({"baseline": [good, {**good, "size": "medium", "source": ""},
                                                             {**good, "size": "large", "low": 150}, {**good, "size": "huge"}, dict(good)]},
                                             ["small", "medium", "large"])
        self.assertEqual(list(out), ["small"])
        self.assertEqual(len(warnings), 4)

    def test_rate_needs_currency_and_source_together(self):
        self.assertEqual(value.load_rate({})[0], None)
        rate, cur, src, warnings = value.load_rate({"hourly_rate": 40, "currency": "USD", "rate_source": "finance"})
        self.assertEqual((rate, cur, src, warnings), (40.0, "USD", "finance", []))
        rate, _, _, warnings = value.load_rate({"hourly_rate": 40})
        self.assertEqual((rate, len(warnings)), (None, 1))

    def test_periods_and_boundaries(self):
        periods = value.make_periods(["2026-10-05", "2026-11-02"], "2026-11-17")
        self.assertEqual([p["id"] for p in periods], ["all", "30d", "7d", "2026-11", "2026-10"])
        self.assertEqual((periods[1]["from"], periods[2]["from"], periods[4]["to"]), ("2026-10-19", "2026-11-11", "2026-10-31"))
        self.assertEqual(value._month_end("2028-02"), "2028-02-29")
        self.assertTrue(value.in_period("2026-10-31", periods[4]) and not value.in_period("2026-11-01", periods[4]))
        self.assertTrue(value.in_period("1999-01-01", periods[0]))

    def test_clock_uses_utc_days_and_warns_about_unknown_zones(self):
        moment = datetime(2026, 11, 5, 23, 30, tzinfo=timezone.utc)
        self.assertEqual(value.Clock("UTC").day(moment), "2026-11-05")
        bad = value.Clock("Not/AZone")
        self.assertEqual((bad.day(moment), bad.label), ("2026-11-05", "UTC"))
        self.assertIn("Not/AZone", bad.warning)


class AssembledOutputTests(unittest.TestCase):
    def build(self, tasks, events=(), log=None, vcfg=None, rules=(), pricing=None):
        return value.build_value(list(events), tasks, log or dict(LOG_OK, rows_used=len(tasks)), [], vcfg or {"min_tasks_per_size": 2},
                                 list(rules), pricing or {"enabled": False, "currency": "", "sources": [], "warnings": []},
                                 value.Clock("UTC"), datetime(2026, 11, 17, 12, tzinfo=timezone.utc))

    def test_empty_inputs_show_not_measured_everywhere_never_zero(self):
        out = self.build([], log={**LOG_OK, "status": "not_provided"})
        everything = out["periods"][0]
        for key in ("time", "rework", "cost", "net", "work"):
            self.assertEqual(everything[key]["state"], "not_measured", key)
            self.assertEqual(everything[key]["headline"], "")
        self.assertEqual([e["status"] for e in everything["evidence"]], ["not_measured"] * 5)
        self.assertTrue(everything["gaps"])

    def test_periods_split_tasks_and_a_period_without_tasks_is_no_data(self):
        tasks = [task("small", "bmad", a, day="2026-10-10") for a in (60, 80)]
        out = self.build(tasks, vcfg={"min_tasks_per_size": 2, "baseline": [{"size": "small", "minutes": 100, "source": "s"}]})
        by_id = {p["id"]: p for p in out["periods"]}
        self.assertEqual(by_id["2026-10"]["time"]["status"], "estimated")
        self.assertEqual(by_id["7d"]["time"]["status"], "no_data")
        self.assertEqual(by_id["all"]["work"]["bmad_tasks"], 2)

    def test_stored_tasks_carry_only_documented_fields(self):
        out = self.build([task("small", "bmad", 60, rework=5, cause="bmad")])
        self.assertEqual(set(out["tasks"][0]), {"date", "size", "method", "actual_minutes", "rework_minutes", "rework_cause"})
        self.assertNotIn("task_id", json.dumps(out))

    def test_every_figure_explains_itself_when_it_has_a_value(self):
        tasks = SMALL_BMAD + [task("small", "without_bmad", 100)]
        out = self.build(tasks, events=[event()], rules=[RULE], pricing=PRICING,
                         vcfg={"min_tasks_per_size": 2, "hourly_rate": 60, "currency": "USD", "rate_source": "finance",
                               "same_scope_as_usage": True, "baseline": [{"size": "small", "minutes": 120, "low": 100, "high": 140, "source": "s"}]})
        everything = out["periods"][0]
        for key in ("time", "cost", "net"):
            self.assertEqual(everything[key]["state"], "value", key)
            for part in ("counted", "formula", "coverage", "assumptions", "limits"):
                self.assertTrue(everything[key]["how"].get(part), (key, part))
        self.assertEqual(everything["net"]["headline"], "110.00 USD net gain")


class CommandLineTests(unittest.TestCase):
    def test_build_with_a_task_log_shows_a_measured_estimate_and_no_task_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            rows = ["date,size,method,actual_minutes,rework_minutes,rework_cause,notes"]
            rows += [f"2026-11-0{i},medium,bmad,{200 + 10 * i - 10},,,SECRET-TITLE" for i in range(1, 6)]            # 200..240
            rows += [f"2026-11-0{i},medium,without_bmad,{300 + 10 * i - 10},,,SECRET-TITLE" for i in range(1, 6)]    # 300..340
            log = tmp / "log.csv"
            log.write_text("\n".join(rows) + "\n", encoding="utf-8")
            out = tmp / "out"
            done = subprocess.run([sys.executable, str(DASH / "bmad_dashboard.py"), "--store-dir", str(tmp / "store"), "build", "--no-repo",
                                   "--task-log", str(log), "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            html = (out / "dashboard.html").read_text(encoding="utf-8")
            data = json.loads((out / "dashboard-data.json").read_text(encoding="utf-8"))
            time = data["value"]["periods"][0]["time"]
            self.assertEqual((time["state"], time["status"], time["headline"]), ("value", "estimated", "8 h 20 min saved"))   # 100 min x 5 tasks
            self.assertEqual(data["value"]["periods"][0]["cost"]["state"], "not_measured")      # nothing collected
            self.assertEqual(data["value"]["periods"][0]["rework"]["state"], "not_measured")    # rework left blank
            self.assertNotIn("SECRET-TITLE", html + json.dumps(data))
            self.assertEqual(html.count("</script>"), 2)

    def test_build_accepts_chosen_dates_and_rejects_bad_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = [sys.executable, str(DASH / "bmad_dashboard.py"), "--store-dir", str(Path(tmp) / "s"), "build", "--no-repo", "--out", str(Path(tmp) / "o")]
            ok = subprocess.run(base + ["--from-date", "2026-11-01", "--to-date", "2026-11-07"], capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            data = json.loads((Path(tmp) / "o" / "dashboard-data.json").read_text(encoding="utf-8"))
            self.assertEqual(data["value"]["periods"][-1]["id"], "custom")
            self.assertNotEqual(subprocess.run(base + ["--from-date", "11/01/2026"], capture_output=True, text=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
