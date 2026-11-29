"""Did BMAD save effort or money, and what did it cost? (read-only, standard library only)

Inputs: usage events from the history store, an optional task log the team keeps (labels and
numbers only, never task text) and settings in dashboard.toml. Nothing here guesses: when an
input is missing, the matching figure is reported as "not measured" together with the data it
needs. Every figure carries a plain-language account of what was counted, what it was compared
with, the formula, the period and coverage, and its assumptions and limits.
"""

from __future__ import annotations

import csv
import math
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import usage

DEFAULT_SIZES = ("small", "medium", "large")
METHODS = ("bmad", "without_bmad")
CAUSES = ("bmad", "other", "unknown")
REQUIRED = ("date", "size", "method", "actual_minutes")
OPTIONAL = ("rework_minutes", "rework_cause")
# Two-sided 95% Student t values. For a degrees-of-freedom value between two rows the lower row
# is used, which gives a slightly wider (more cautious) range.
T95 = [(1, 12.706), (2, 4.303), (3, 3.182), (4, 2.776), (5, 2.571), (6, 2.447), (7, 2.365), (8, 2.306),
       (9, 2.262), (10, 2.228), (12, 2.179), (15, 2.131), (20, 2.086), (25, 2.060), (30, 2.042),
       (40, 2.021), (60, 2.000), (120, 1.980)]
METHOD_TEXT = {"logged_without_bmad": "Logged tasks done without BMAD", "documented_baseline": "Documented baseline",
               "none": "No comparison"}


# --- formatting ------------------------------------------------------------

def fmt_min(minutes: float) -> str:
    total = int(round(abs(minutes)))
    hours, mins = divmod(total, 60)
    return f"{hours} h {mins} min" if hours and mins else f"{hours} h" if hours else f"{mins} min"


def signed_min(minutes: float) -> str:
    rounded = int(round(minutes))
    return ("+" if rounded > 0 else "-" if rounded < 0 else "") + fmt_min(rounded)


def fmt_money(amount: float, currency: str) -> str:
    return f"{abs(round(amount, 2)):,.2f} {currency}"


def signed_money(amount: float, currency: str) -> str:
    rounded = round(amount, 2)
    return ("+" if rounded > 0 else "-" if rounded < 0 else "") + fmt_money(rounded, currency)


def _num(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


# --- time zone and periods -------------------------------------------------

class Clock:
    """Turns UTC timestamps into calendar days in the configured timezone."""

    def __init__(self, name: str = "local"):
        self.name = name or "local"
        self.warning = ""
        self.tz = None
        if self.name == "UTC":
            self.tz = timezone.utc
        elif self.name != "local":
            try:
                self.tz = ZoneInfo(self.name)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                self.tz = timezone.utc
                self.warning = f"Timezone '{self.name}' was not found on this computer, so days are shown in UTC."

    @property
    def label(self) -> str:
        if self.tz is timezone.utc:
            return "UTC"
        return "this computer's local time" if self.name == "local" else self.name

    def day(self, moment: datetime) -> str:
        return moment.astimezone(self.tz).date().isoformat()


def _month_end(month: str) -> str:
    first = date.fromisoformat(month + "-01")
    return ((first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)).isoformat()


def make_periods(days: list[str], today: str, custom_from: str = "", custom_to: str = "") -> list[dict]:
    now = date.fromisoformat(today)
    periods = [{"id": "all", "label": "All stored history", "from": "", "to": ""},
               {"id": "30d", "label": "Last 30 days", "from": (now - timedelta(days=29)).isoformat(), "to": today},
               {"id": "7d", "label": "Last 7 days", "from": (now - timedelta(days=6)).isoformat(), "to": today}]
    for month in sorted({d[:7] for d in days}, reverse=True)[:6]:
        label = date.fromisoformat(month + "-01").strftime("%B %Y")
        periods.append({"id": month, "label": label, "from": month + "-01", "to": _month_end(month)})
    if custom_from or custom_to:
        periods.append({"id": "custom", "label": "Chosen dates", "from": custom_from, "to": custom_to})
    return periods


def in_period(day: str, period: dict) -> bool:
    return (not period["from"] or day >= period["from"]) and (not period["to"] or day <= period["to"])


# --- settings --------------------------------------------------------------

def configured_sizes(vcfg: dict) -> list[str]:
    sizes = vcfg.get("sizes")
    if isinstance(sizes, list) and sizes and all(isinstance(s, str) and s.strip() for s in sizes):
        return [s.strip().lower() for s in sizes]
    return list(DEFAULT_SIZES)


def load_baselines(vcfg: dict, sizes: list[str]) -> tuple[dict, list[str]]:
    """Validate [[value.baseline]] blocks. A baseline must say where it came from."""
    out, warnings = {}, []
    for i, raw in enumerate(vcfg.get("baseline", []), 1):
        size = str(raw.get("size", "")).strip().lower()
        minutes, low, high = raw.get("minutes"), raw.get("low"), raw.get("high")
        source = str(raw.get("source", "")).strip()
        problem = None
        if size not in sizes:
            problem = f"size must be one of {', '.join(sizes)}"
        elif size in out:
            problem = f"a baseline for '{size}' is already set"
        elif not _num(minutes):
            problem = "needs minutes: a typical effort per task, above zero"
        elif not source:
            problem = "needs source: where the figure came from and which tasks it covers"
        elif (low is not None or high is not None) and not (_num(low) and _num(high) and low <= minutes <= high):
            problem = "low and high must both be given, with low <= minutes <= high"
        if problem:
            warnings.append(f"Baseline {i} ignored: {problem}.")
            continue
        out[size] = {"minutes": float(minutes), "low": float(low) if low is not None else None,
                     "high": float(high) if high is not None else None, "source": source}
    return out, warnings


def load_rate(vcfg: dict) -> tuple[float | None, str, str, list[str]]:
    """Hourly rate for turning time into money. Needs a currency and a source, or it is ignored."""
    given = [k for k in ("hourly_rate", "currency", "rate_source") if k in vcfg]
    if not given:
        return None, "", "", []
    rate, currency, source = vcfg.get("hourly_rate"), str(vcfg.get("currency", "")).strip(), str(vcfg.get("rate_source", "")).strip()
    if _num(rate) and currency and source:
        return float(rate), currency, source, []
    return None, "", "", ["Hourly rate ignored: set hourly_rate (above zero), currency and rate_source together."]


# --- task log --------------------------------------------------------------

def _parse_task(row: dict, sizes: list[str]) -> tuple[dict | None, str]:
    try:
        text = row.get("date", "")
        if len(text) != 10:
            raise ValueError
        day = date.fromisoformat(text).isoformat()
    except ValueError:
        return None, "date must look like 2026-11-05"
    size, method = row.get("size", "").lower(), row.get("method", "").lower()
    if size not in sizes:
        return None, f"size must be one of {', '.join(sizes)}"
    if method not in METHODS:
        return None, "method must be bmad or without_bmad"
    try:
        actual = float(row.get("actual_minutes", ""))
    except ValueError:
        actual = float("nan")
    if not _num(actual):
        return None, "actual_minutes must be a number above zero"
    rework, cause = None, None
    if row.get("rework_minutes", ""):
        try:
            rework = float(row["rework_minutes"])
        except ValueError:
            rework = float("nan")
        if not math.isfinite(rework) or rework < 0 or rework > actual:
            return None, "rework_minutes must be a number from 0 up to actual_minutes (blank means not recorded)"
    raw_cause = row.get("rework_cause", "").lower()
    if raw_cause and raw_cause not in CAUSES:
        return None, "rework_cause must be bmad, other or unknown (or blank)"
    if rework:
        cause = raw_cause or "unknown"
    return {"date": day, "size": size, "method": method, "actual": actual, "rework": rework, "cause": cause}, ""


def load_task_log(path: Path | None, sizes: list[str]) -> tuple[list[dict], list[str], dict]:
    """Read the optional task log. Returns (tasks, issues, info). Only the documented columns are
    read; any other column (for example free-text notes) is ignored, never stored."""
    info = {"status": "not_provided", "name": path.name if path else "", "rows_read": 0, "rows_used": 0, "rows_ignored": 0}
    if path is None or not path.is_file():
        return [], [], info
    issues, tasks = [], []
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            header = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
            missing = [c for c in REQUIRED if c not in header]
            if missing:
                info["status"] = "invalid"
                return [], [f"The task log is missing column(s): {', '.join(missing)}. Nothing was read from it."], info
            extra = [h for h in header if h and h not in REQUIRED + OPTIONAL]
            if extra:
                issues.append(f"Ignored column(s): {', '.join(extra)}. Only the documented number and label columns are read.")
            for raw in reader:
                info["rows_read"] += 1
                row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k}
                task, problem = _parse_task(row, sizes)
                if task is None:
                    info["rows_ignored"] += 1
                    if len(issues) < 25:
                        issues.append(f"Line {reader.line_num} ignored: {problem}.")
                    continue
                tasks.append(task)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        info["status"] = "invalid"
        return [], [f"The task log could not be read ({type(exc).__name__})."], info
    info["rows_used"] = len(tasks)
    info["status"] = "loaded" if tasks else "empty"
    return tasks, issues, info


# --- statistics ------------------------------------------------------------

def t_critical(df: float) -> float:
    if df > 120:
        return 1.960
    value = T95[0][1]
    for rows, t in T95:
        if df >= rows:
            value = t
    return value


def welch(reference: list[float], bmad: list[float]) -> tuple[float, float, float]:
    """Average effort without BMAD minus average effort with BMAD, with a 95% range (Welch's t)."""
    na, nb = len(reference), len(bmad)
    va, vb = statistics.variance(reference) / na, statistics.variance(bmad) / nb
    diff = statistics.fmean(reference) - statistics.fmean(bmad)
    spread = va + vb
    if spread == 0:
        return diff, diff, diff
    df = spread ** 2 / ((va ** 2) / (na - 1) + (vb ** 2) / (nb - 1))
    half = t_critical(df) * math.sqrt(spread)
    return diff, diff - half, diff + half


# --- figures ---------------------------------------------------------------

def metric(state, status, headline="", summary="", why="", range_text="", needs=None, how=None, **extra) -> dict:
    """state: value | not_measured | no_data.  status: measured | estimated | incomplete | not_measured | no_data."""
    return {"state": state, "status": status, "headline": headline, "summary": summary, "why": why or summary,
            "range": range_text, "needs": needs or [], "how": how or {}, **extra}


def needs_log() -> list[str]:
    return ["A task log: one row per finished task with date, size, method (bmad or without_bmad), actual minutes "
            "and, if known, rework minutes and its cause. Labels and numbers only, never task text."]


def needs_reference(min_n: int) -> list[str]:
    return [f"A comparison for each task size: either at least {min_n} finished tasks done without BMAD in the same period, "
            "or a documented baseline (typical minutes per size, with its source) in dashboard.toml under [[value.baseline]]."]


LOG_PROBLEM = {"not_provided": "No task log was found.", "empty": "The task log has no usable rows.",
               "invalid": "The task log could not be read."}


def compare_sizes(period_tasks: list[dict], ctx: dict) -> list[dict]:
    rows, min_n = [], ctx["min_n"]
    for size in ctx["sizes"]:
        bm = [t["actual"] for t in period_tasks if t["size"] == size and t["method"] == "bmad"]
        wo = [t["actual"] for t in period_tasks if t["size"] == size and t["method"] == "without_bmad"]
        if not bm and not wo:
            continue
        row = {"size": size, "n_bmad": len(bm), "n_without": len(wo), "bmad_total": sum(bm),
               "bmad_mean": statistics.fmean(bm) if bm else None, "without_mean": statistics.fmean(wo) if wo else None,
               "method": "none", "used": False, "saved": None, "low": None, "high": None, "reason": "", "source": ""}
        base = ctx["baselines"].get(size)
        if not bm:
            row["reason"] = "No BMAD tasks of this size in this period."
        elif len(bm) < min_n:
            row["reason"] = f"Only {len(bm)} BMAD task(s) of this size; at least {min_n} are needed."
        elif len(wo) >= min_n:
            diff, low, high = welch(wo, bm)
            n = len(bm)
            row.update(method="logged_without_bmad", used=True, saved=diff * n, low=low * n, high=high * n)
        elif base:
            ranged = base["low"] is not None
            row.update(method="documented_baseline", used=True, saved=sum(base["minutes"] - a for a in bm),
                       low=sum(base["low"] - a for a in bm) if ranged else None,
                       high=sum(base["high"] - a for a in bm) if ranged else None, source=base["source"])
        else:
            row["reason"] = (f"No comparison: {len(wo)} logged task(s) done without BMAD (at least {min_n} needed) "
                             "and no documented baseline for this size.")
        rows.append(row)
    return rows


def size_cells(row: dict) -> list[str]:
    mean = lambda v: fmt_min(v) if v is not None else "-"
    saved = signed_min(row["saved"]) if row["saved"] is not None else "-"
    span = f"{signed_min(row['low'])} to {signed_min(row['high'])}" if row["low"] is not None else "-"
    return [row["size"], str(row["n_bmad"]), METHOD_TEXT[row["method"]], str(row["n_without"]), mean(row["bmad_mean"]),
            mean(row["without_mean"]), saved, span, "Used" if row["used"] else row["reason"]]


def money_part(minutes: float | None, ctx: dict) -> float | None:
    return None if minutes is None or not ctx["rate"] else minutes / 60 * ctx["rate"]


def time_saved(period_tasks: list[dict], rows: list[dict], ctx: dict) -> dict:
    log, min_n = ctx["log"], ctx["min_n"]
    if log["status"] != "loaded":
        return metric("not_measured", "not_measured", summary=LOG_PROBLEM[log["status"]] + " Time saved cannot be worked out "
                      "without a record of finished tasks.", why="No task log.", needs=needs_log() + needs_reference(min_n))
    bm = [t for t in period_tasks if t["method"] == "bmad"]
    if not bm:
        elsewhere = ctx["total_tasks"] - len(period_tasks)
        text = f" The log has {elsewhere} task(s) in other periods." if elsewhere else ""
        return metric("no_data", "no_data", summary="No BMAD task in the log was finished in this period." + text,
                      why="No BMAD tasks in this period.")
    used = [r for r in rows if r["used"]]
    if not used:
        return metric("not_measured", "not_measured", summary=f"{len(bm)} BMAD task(s) are logged, but none can be compared "
                      "with a reference yet.", why="No usable comparison.", needs=needs_reference(min_n),
                      how={"limits": sorted({r["reason"] for r in rows if r["reason"]})})
    n_used = sum(r["n_bmad"] for r in used)
    total = sum(r["saved"] for r in used)
    actual = sum(r["bmad_total"] for r in used)
    ranged = all(r["low"] is not None for r in used)
    low = sum(r["low"] for r in used) if ranged else None
    high = sum(r["high"] for r in used) if ranged else None
    skipped = [f"{r['size']}: {r['reason']}" for r in rows if not r["used"] and r["reason"] and r["n_bmad"]]
    methods = sorted({r["method"] for r in used})
    compared = []
    for r in used:
        if r["method"] == "logged_without_bmad":
            compared.append(f"{r['size']}: {r['n_without']} logged tasks done without BMAD (average {fmt_min(r['without_mean'])}).")
        else:
            compared.append(f"{r['size']}: documented baseline of {fmt_min(ctx['baselines'][r['size']]['minutes'])} per task. Source: {r['source']}")
    assumptions = ["Tasks are only compared with tasks of the same size label.",
                   "Size labels were set by the team before the work started (the dashboard cannot check this).",
                   "Minutes are hands-on effort including any rework, counted the same way with and without BMAD."]
    if "logged_without_bmad" in methods:
        assumptions.append("Where tasks without BMAD are logged, the range is a 95% range from the spread in the logged minutes.")
    if "documented_baseline" in methods:
        assumptions.append("Where a documented baseline is used, the range is the low and high you gave for that baseline.")
    limits = ["Team experience, tooling and task difficulty beyond the size label are not adjusted for. Easier tasks given to BMAD, "
              "or people getting faster over time, would make the saving look bigger than it is.",
              "Ranges for each size are added together, which makes the combined range wider than strictly needed."]
    if not ranged:
        limits.append(f"No range is shown: add low and high to the baseline, or log at least {min_n} tasks done without BMAD.")
    limits += skipped
    status = "estimated" if n_used == len(bm) else "incomplete"
    value = money_part(total, ctx)
    money = (f" At {fmt_money(ctx['rate'], ctx['currency'])} per hour that is about {signed_money(value, ctx['currency'])}."
             if value is not None else "")
    word = "saved" if total >= 0 else "lost"
    return metric("value", status, headline=f"{fmt_min(total)} {word}" if round(total) else "0 min saved",
                  summary=f"{n_used} of {len(bm)} BMAD tasks were compared with a reference." + money,
                  why=f"{n_used} of {len(bm)} BMAD tasks compared.",
                  range_text=f"Range: {signed_min(low)} to {signed_min(high)}" if ranged else "",
                  how={"counted": f"{len(bm)} BMAD tasks finished in this period; {n_used} could be compared. Recorded effort on those "
                                  f"{n_used}: {fmt_min(actual)} (observed).",
                       "compared": compared,
                       "formula": "Per size: (average minutes without BMAD - average minutes with BMAD) x number of BMAD tasks. With a "
                                  "documented baseline: sum of (baseline minutes - actual minutes) per task. Sizes are then added up. "
                                  f"Here, expected effort without BMAD = {fmt_min(actual + total)} (estimate).",
                       "coverage": f"Tasks finished in the chosen period, from the task log only. {n_used} of {len(bm)} BMAD tasks used.",
                       "assumptions": assumptions, "limits": limits},
                  minutes=total, low=low, high=high, money=value)


def rework(period_tasks: list[dict], ctx: dict) -> dict:
    log = ctx["log"]
    if log["status"] != "loaded":
        return metric("not_measured", "not_measured", summary=LOG_PROBLEM[log["status"]] + " Rework cannot be counted without it.",
                      why="No task log.", needs=needs_log())
    bm = [t for t in period_tasks if t["method"] == "bmad"]
    if not bm:
        return metric("no_data", "no_data", summary="No BMAD task in the log was finished in this period.", why="No BMAD tasks in this period.")
    recorded = [t for t in bm if t["rework"] is not None]
    if not recorded:
        return metric("not_measured", "not_measured", why="Rework minutes are blank.",
                      summary=f"None of the {len(bm)} BMAD tasks has rework_minutes filled in. Blank means not recorded, not zero.",
                      needs=["rework_minutes on each finished task (enter 0 when nothing was redone), and rework_cause when the team "
                             "judges that BMAD caused the rework."])
    by_cause = {c: sum(t["rework"] for t in recorded if t["cause"] == c) for c in CAUSES}
    attributed = by_cause["bmad"]
    status = "measured" if len(recorded) == len(bm) else "incomplete"
    money = money_part(attributed, ctx)
    summary = (f"Rework the team linked to BMAD, recorded on {len(recorded)} of {len(bm)} BMAD tasks." if attributed
               else f"No rework was linked to BMAD on {len(recorded)} of {len(bm)} BMAD tasks.")
    if by_cause["unknown"] or by_cause["other"]:
        summary += (f" A further {fmt_min(by_cause['unknown'])} had no cause recorded and {fmt_min(by_cause['other'])} was put down to other "
                    "causes; neither is counted against BMAD.")
    return metric("value", status, headline=fmt_min(attributed), summary=summary, why=f"Recorded on {len(recorded)} of {len(bm)} tasks.",
                  how={"counted": f"Rework minutes entered on {len(recorded)} of {len(bm)} BMAD tasks, by the cause the team chose (observed).",
                       "formula": "Sum of rework_minutes where rework_cause is bmad. This time is already inside actual_minutes, so it is "
                                  "part of the time saved figure, not an extra deduction.",
                       "coverage": f"BMAD tasks finished in the chosen period: {len(bm)}. Rework recorded: {len(recorded)}.",
                       "assumptions": ["The cause is the team's own judgement when logging the task. The dashboard does not decide it.",
                                       "Revisions with no cause, or another cause, are not blamed on BMAD."],
                       "limits": ["Rework that nobody logged is missing, so this can only be a lower bound on rework." if status == "incomplete"
                                  else "Rework the team did not notice or did not log is missing."]},
                  minutes=attributed, money=money, other=by_cause["other"], unknown=by_cause["unknown"])


def usage_summary(dated: list[tuple[str, dict]], ctx: dict) -> dict:
    providers, skills = {}, {}
    out = {"api_events": 0, "tokens": 0, "cost": 0.0, "priced": 0, "unpriced": 0, "runs": 0, "bmad_cost": 0.0,
           "data_from": "", "data_to": ""}
    for day, ev in dated:
        out["data_from"] = day if not out["data_from"] or day < out["data_from"] else out["data_from"]
        out["data_to"] = max(out["data_to"], day)
        skill = skills.setdefault(ev["skill"], {"skill": ev["skill"], "runs": 0, "events": 0, "tokens": 0})
        if ev["event_type"] == "skill_run":
            skill["runs"] += 1
            out["runs"] += 1
            continue
        tokens = sum(ev[c] for c in usage.TOKEN_COLUMNS)
        prov = providers.setdefault(ev["provider"], {"provider": ev["provider"], "events": 0, "tokens": 0, "cost": 0.0,
                                                     "priced": 0, "unpriced": 0})
        cost = usage.estimate_cost(ev, ctx["rules"])
        for bucket in (out, prov):
            bucket["tokens"] += tokens
        prov["events"] += 1
        out["api_events"] += 1
        skill["events"] += 1
        skill["tokens"] += tokens
        if cost is None:
            prov["unpriced"] += 1
            out["unpriced"] += 1
        else:
            prov["priced"] += 1
            prov["cost"] += cost
            out["priced"] += 1
            out["cost"] += cost
            if ev["skill"].startswith(("bmad", "bmod")):
                out["bmad_cost"] += cost
    out["by_provider"] = sorted(({**p, "cost": p["cost"] if p["priced"] else None} for p in providers.values()),
                                key=lambda p: -p["tokens"])
    out["skills"] = sorted(skills.values(), key=lambda s: -s["tokens"])[:8]
    return out


def ai_cost(u: dict, ctx: dict, store_events: int) -> dict:
    pricing = ctx["pricing"]
    if not store_events:
        return metric("not_measured", "not_measured", summary="No usage has been collected yet. This is not zero cost.",
                      why="No usage collected.", needs=["Run the collect step so local usage is stored (build --collect)."])
    if not u["api_events"]:
        return metric("no_data", "no_data", summary="No recorded AI usage falls in this period.", why="No usage in this period.")
    if not pricing["enabled"]:
        return metric("not_measured", "not_measured", why="No price list.",
                      summary=f"No price list is set, so no cost is shown. {u['api_events']:,} usage events ({u['tokens']:,} tokens) "
                              "were recorded; token counts are volume, not cost.",
                      needs=["A dated price list for the Claude models in use, with its source (dashboard.toml, [[pricing]])."])
    if not u["priced"]:
        return metric("not_measured", "not_measured", why="No recorded call matched the price list.",
                      summary=f"None of the {u['api_events']:,} usage events matched the price list (Copilot is never priced).",
                      needs=["Price list entries that match the models in the recorded usage."])
    copilot = next((p for p in u["by_provider"] if p["provider"] == "github-copilot"), None)
    status = "measured" if not u["unpriced"] else "incomplete"
    unpriced = f"{u['unpriced']:,} of {u['api_events']:,} usage events have no price"
    if copilot and copilot["unpriced"]:
        unpriced += f" ({copilot['unpriced']:,} are Copilot)"
    limits = ["Only usage recorded on this computer: teammates and CI are not included.",
              "Copilot is recorded as tokens, not money or premium requests, so it has no cost here.",
              "Claude Code deletes old transcripts, so history starts at the first collect."]
    allowance = ctx.get("copilot") or {}
    if allowance.get("status") == "current":
        limits.append(f"Separate, account-wide Copilot note (manual entry, not limited to BMAD or to this period): "
                      f"{allowance['used']:,.3f} of {allowance['allowance']:,.3f} premium requests used before {allowance['reset_on']}.")
    return metric("value", status, headline=fmt_money(u["cost"], pricing["currency"]),
                  summary=("Claude usage priced from recorded tokens. " + (unpriced + "." if u["unpriced"] else "Every recorded event is priced.")),
                  why=unpriced + "." if u["unpriced"] else "Every recorded event priced.",
                  how={"counted": f"{u['api_events']:,} usage events ({u['tokens']:,} tokens) recorded on this computer between "
                                  f"{u['data_from']} and {u['data_to']} (observed).",
                       "formula": "For each event: tokens in each class x the price per million tokens for that model and date, then added up.",
                       "coverage": f"Priced: {u['priced']:,}. Not priced: {u['unpriced']:,}.",
                       "assumptions": [f"Prices come from dashboard.toml in {pricing['currency']}; sources: {', '.join(pricing['sources'])}.",
                                       "All recorded usage in the period is counted, whether or not a BMAD skill was active. This avoids "
                                       f"understating cost. Of the priced cost, {fmt_money(u['bmad_cost'], pricing['currency'])} had a BMAD skill "
                                       "active (a best guess from how skills are detected)."],
                       "limits": limits},
                  cost=u["cost"], currency=pricing["currency"])


def net_value(time: dict, cost: dict, ctx: dict) -> dict:
    if time["state"] == "no_data":
        return metric("no_data", "no_data", summary="No BMAD task to value in this period.", why="No tasks in this period.")
    if time["state"] != "value":
        return metric("not_measured", "not_measured", why="Time saved is not measured yet.",
                      summary="Net value needs a measured time saving first.", needs=time["needs"])
    rate, cur = ctx["rate"], ctx["currency"]
    if not rate:
        return metric("not_measured", "not_measured", why="No hourly rate.",
                      summary="Time saved is shown in hours only. To put a money value on it, an hourly rate is needed.",
                      needs=["An hourly rate with its currency and source (dashboard.toml, [value]: hourly_rate, currency, rate_source)."])
    gaps = []
    if not ctx["pricing"]["enabled"]:
        gaps.append("A dated price list for Claude, so AI cost is known (dashboard.toml, [[pricing]]).")
    elif ctx["pricing"]["currency"] != cur:
        gaps.append(f"One currency: the price list uses {ctx['pricing']['currency']} and the hourly rate uses {cur}.")
    if cost["state"] == "value" and cost["status"] == "incomplete":
        gaps.append("A price for every recorded usage event; some events (for example Copilot) have no price.")
    elif cost["state"] == "no_data":
        gaps.append("Recorded AI usage in this period, so the AI cost can be confirmed.")
    elif cost["state"] == "not_measured" and ctx["pricing"]["enabled"]:
        gaps.append("AI cost that can be measured: " + cost["why"])
    if not ctx["same_scope"]:
        gaps.append("Confirmation that every logged task was done on this computer (same_scope_as_usage = true in dashboard.toml), "
                    "so cost and time saved cover the same work.")
    saved, low, high = ctx_money(time, ctx)
    known = cost.get("cost", 0.0) if cost["state"] == "value" else 0.0
    how = {"counted": "Estimated time saved (above) valued at your hourly rate, minus the AI cost recorded in the same period.",
           "formula": f"Time saved in hours x {fmt_money(rate, cur)} per hour - AI cost.",
           "coverage": "Time saved covers tasks in the task log; AI cost covers usage recorded on this computer.",
           "assumptions": [f"Hourly rate: {fmt_money(rate, cur)}. Source: {ctx['rate_source']}.",
                           "Cost and time saved are only combined when they use one currency and cover the same work."],
           "limits": ["Only AI cost is subtracted. Other costs of using BMAD (training, set-up, review time not logged) are not included.",
                      "Time saved is an estimate with the limits listed under that figure."]}
    if time["status"] == "incomplete":
        how["limits"].append("Only some of the BMAD tasks in this period are in the time saved figure.")
    if gaps:
        top = (high if high is not None else saved) - known
        return metric("value", "incomplete", headline="Not final", why="Costs or scope not fully known.",
                      summary=f"Net value cannot be stated yet. It is at most about {signed_money(top, cur)} (time saved at the top of its "
                              "range, minus only the AI cost that is known).", needs=gaps, how=how, upper_bound=top, currency=cur)
    net = saved - known
    ranged = low is not None
    return metric("value", "estimated", headline=f"{fmt_money(net, cur)} net {'gain' if net >= 0 else 'loss'}",
                  summary=f"Value of time saved ({signed_money(saved, cur)}) minus AI cost ({fmt_money(known, cur)}).", why="Time saved minus AI cost.",
                  range_text=f"Range: {signed_money(low - known, cur)} to {signed_money(high - known, cur)}" if ranged else "",
                  how=how, net=net, currency=cur)


def ctx_money(time: dict, ctx: dict) -> tuple[float, float | None, float | None]:
    return money_part(time["minutes"], ctx), money_part(time["low"], ctx), money_part(time["high"], ctx)


def work_measured(period_tasks: list[dict], rows: list[dict], ctx: dict) -> dict:
    log = ctx["log"]
    if log["status"] != "loaded":
        return metric("not_measured", "not_measured", summary=LOG_PROBLEM[log["status"]], why="No task log.", needs=needs_log())
    if not period_tasks:
        return metric("no_data", "no_data", summary="No task in the log was finished in this period.", why="No tasks in this period.")
    bm = [t for t in period_tasks if t["method"] == "bmad"]
    wo = [t for t in period_tasks if t["method"] == "without_bmad"]
    used = sum(r["n_bmad"] for r in rows if r["used"])
    ignored = f" {log['rows_ignored']} row(s) in the log were ignored (see Details)." if log["rows_ignored"] else ""
    return metric("value", "measured", headline=f"{len(bm)} BMAD task{'s' if len(bm) != 1 else ''}",
                  summary=f"{used} of {len(bm)} are in the time estimate. {len(wo)} task(s) were logged without BMAD." + ignored,
                  why=f"{len(bm)} BMAD tasks, {len(wo)} without.",
                  how={"counted": f"Tasks in the log that finished in this period: {len(period_tasks)} ({len(bm)} with BMAD, {len(wo)} without) (observed).",
                       "coverage": f"A task counts only if someone logged it. The dashboard cannot tell how many tasks were never logged, "
                                   f"so these counts show how much evidence there is, not how much work was done. At least {ctx['min_n']} "
                                   "tasks of a size are needed before that size is compared.",
                       "limits": ["Few tasks, or tasks of one size only, make any estimate fragile."]},
                  bmad_tasks=len(bm), without_tasks=len(wo), used=used)


def assess(period: dict, tasks: list[dict], ctx: dict, dated: list[tuple[str, dict]], store_events: int) -> dict:
    period_tasks = [t for t in tasks if in_period(t["date"], period)]
    rows = compare_sizes(period_tasks, ctx)
    u = usage_summary([(d, e) for d, e in dated if in_period(d, period)], ctx)
    figures = {"time": time_saved(period_tasks, rows, ctx), "rework": rework(period_tasks, ctx), "cost": ai_cost(u, ctx, store_events),
               "work": work_measured(period_tasks, rows, ctx)}
    figures["net"] = net_value(figures["time"], figures["cost"], ctx)
    labels = [("time", "Time saved"), ("rework", "Rework linked to BMAD"), ("cost", "AI cost"), ("net", "Net value"), ("work", "Tasks measured")]
    evidence = [{"figure": name, "status": figures[key]["status"], "why": figures[key]["why"]} for key, name in labels]
    gaps = []
    for key, _ in labels:
        for need in figures[key]["needs"]:
            if need not in gaps:
                gaps.append(need)
    return {**figures, "evidence": evidence, "gaps": gaps, "sizes": [{**r, "cells": size_cells(r)} for r in rows], "usage": u}


def build_value(events: list[dict], tasks: list[dict], log_info: dict, log_issues: list[str], vcfg: dict, rules: list[dict],
                pricing: dict, clock: Clock, now: datetime, copilot: dict | None = None, custom: tuple[str, str] = ("", ""),
                extra_days: list[str] | None = None) -> dict:
    sizes = configured_sizes(vcfg)
    baselines, warnings = load_baselines(vcfg, sizes)
    rate, currency, rate_source, rate_warnings = load_rate(vcfg)
    min_n = vcfg.get("min_tasks_per_size", 5)
    min_n = max(2, int(min_n)) if type(min_n) is int else 5
    ctx = {"min_n": min_n, "sizes": sizes, "baselines": baselines, "log": log_info, "total_tasks": len(tasks), "rate": rate,
           "currency": currency, "rate_source": rate_source, "same_scope": vcfg.get("same_scope_as_usage") is True,
           "rules": rules, "pricing": pricing, "copilot": copilot}
    dated = [(clock.day(usage.parse_ts(e["occurred_at"])), e) for e in events]
    periods = make_periods([d for d, _ in dated] + [t["date"] for t in tasks] + (extra_days or []), clock.day(now), *custom)
    return {"default": "all",
            "periods": [{**p, **assess(p, tasks, ctx, dated, len(events))} for p in periods],
            "inputs": {"task_log": log_info, "task_issues": log_issues, "baselines": baselines,
                       "warnings": warnings + rate_warnings + ([clock.warning] if clock.warning else []),
                       "min_tasks_per_size": min_n, "sizes": sizes, "hourly_rate": rate, "currency": currency,
                       "rate_source": rate_source, "same_scope_as_usage": ctx["same_scope"], "timezone": clock.label},
            "tasks": [{"date": t["date"], "size": t["size"], "method": t["method"], "actual_minutes": t["actual"],
                       "rework_minutes": t["rework"], "rework_cause": t["cause"]} for t in tasks]}
