#!/usr/bin/env python3
"""BMAD value check: did BMAD save effort or money, and what did it cost? Local, read-only.

  bmad_dashboard.py collect            scan local Claude Code transcripts into the history store
  bmad_dashboard.py build [--collect]  write dashboard.html (+ dashboard-data.json) from the store
                                       and the optional task log (see README)
  bmad_dashboard.py status             what the store holds and how fresh it is
  bmad_dashboard.py export [--out F]   normalized events as JSON lines (ids and counts, no text)
  bmad_dashboard.py purge --yes ...    delete stored events (all, or older than --before DATE)

Nothing here approves artifacts, edits the repo, uploads data, or changes gate/hook/model
behaviour. Usage stays on this machine, in ~/.bmad-dashboard by default (outside the repo, so
it cannot be committed by accident). Needs Python 3.11+.

  python scripts/dashboard/bmad_dashboard.py build --collect
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tomllib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import repo_state  # noqa: E402
import usage  # noqa: E402
import copilot_usage  # noqa: E402
import devin_usage  # noqa: E402
import value  # noqa: E402

DEFAULTS = {
    "general": {"timezone": "local", "project_pattern": r"(?i)spentra",
                "stale_artifact_days": 30, "stale_attribution_calls": 150,
                "stale_attribution_hours": 6},
    "store": {"dir": "~/.bmad-dashboard", "retention_days": 0},
    "role_groups": {},
    "pricing": [],
    "value": {"sizes": list(value.DEFAULT_SIZES), "min_tasks_per_size": 5},
}


def load_config(path: Path | None) -> dict:
    cfg = {k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in DEFAULTS.items()}
    path = path or HERE / "dashboard.toml"
    if path.is_file():
        with path.open("rb") as fh:
            user = tomllib.load(fh)
        for section in ("general", "store"):
            cfg[section].update(user.get(section, {}))
        cfg["role_groups"] = user.get("role_groups", cfg["role_groups"])
        cfg["pricing"] = user.get("pricing", [])
        if isinstance(user.get("value"), dict):
            cfg["value"].update(user["value"])
        if "copilot_allowance" in user:
            cfg["copilot_allowance"] = user["copilot_allowance"]
    return cfg


def copilot_allowance_snapshot(cfg: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    snapshot = {"source": "Manual entry", "unit": "premium requests", "status": "not_configured",
                "allowance": None, "used": None, "remaining": None, "beyond_allowance": None,
                "reset_on": None, "updated_at": None, "days_remaining": None, "daily_budget": None, "warnings": []}
    if "copilot_allowance" not in cfg:
        return snapshot
    raw = cfg["copilot_allowance"]
    warnings = snapshot["warnings"]
    if not isinstance(raw, dict):
        snapshot["status"] = "invalid"
        warnings.append("Use a [copilot_allowance] TOML table with allowance, used, reset_on and updated_at.")
        return snapshot
    invalid = False
    for field in ("allowance", "used"):
        value = raw.get(field)
        if field not in raw:
            warnings.append(f"Set copilot_allowance.{field}; it is unavailable.")
        elif type(value) not in (int, float) or value < 0 or not math.isfinite(value):
            invalid = True
            warnings.append(f"Set copilot_allowance.{field} to a finite, non-negative premium-request number.")
        else:
            snapshot[field] = value
    reset = None
    if "reset_on" not in raw:
        warnings.append("Set copilot_allowance.reset_on; it is unavailable.")
    else:
        value = raw["reset_on"]
        try:
            if not isinstance(value, str) or len(value) != 10:
                raise ValueError
            reset = datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc)
            snapshot["reset_on"] = reset.date().isoformat()
        except (ValueError, TypeError):
            invalid = True
            warnings.append("Set copilot_allowance.reset_on to a valid YYYY-MM-DD date (UTC date boundary).")
    if "updated_at" not in raw:
        warnings.append("Set copilot_allowance.updated_at; it is unavailable.")
    else:
        try:
            value = raw["updated_at"]
            if not isinstance(value, str) or "T" not in value:
                raise ValueError
            updated = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if updated.tzinfo is None or updated.utcoffset() is None:
                raise ValueError
            if updated > now or (reset is not None and updated >= reset):
                raise ValueError
            snapshot["updated_at"] = usage.iso_utc(updated)
        except (ValueError, TypeError, OverflowError):
            invalid = True
            warnings.append("Set copilot_allowance.updated_at to a timezone-aware ISO timestamp, not in the future and before reset_on.")
    snapshot["status"] = "invalid" if invalid else "incomplete" if warnings else "current"
    if snapshot["status"] == "current":
        if now >= reset:
            snapshot["status"] = "expired"
            warnings.append("Billing period has expired. Copy a fresh snapshot from GitHub, update the configuration and rebuild; no refill is assumed.")
        else:
            balance = Decimal(str(snapshot["allowance"])) - Decimal(str(snapshot["used"]))
            snapshot["remaining"] = float(max(0, balance))
            snapshot["beyond_allowance"] = float(max(0, -balance))
            days_left = (reset.date() - now.date()).days
            if days_left > 0:
                snapshot["days_remaining"] = days_left
                remaining_tokens = snapshot["remaining"]
                snapshot["daily_budget"] = float(remaining_tokens / days_left) if remaining_tokens > 0 else 0.0


    return snapshot


def store_dir(args, cfg) -> Path:
    return Path(args.store_dir or cfg["store"]["dir"]).expanduser()


def now_iso() -> str:
    return usage.iso_utc(datetime.now(timezone.utc))


# --- commands ---------------------------------------------------------------

def cmd_collect(args, cfg) -> int:
    projects = Path(args.projects_dir).expanduser()
    diag = usage.Diagnostics()
    repo_skills = HERE.parents[1] / ".claude" / "skills"
    skills = usage.known_skills([repo_skills])
    claude_available = projects.is_dir()
    events = (usage.collect(projects, cfg, skills, diag, args.project, args.all_projects)
              if claude_available else [])
    copilot_diag = copilot_usage.Diagnostics()
    copilot_events = copilot_usage.collect(Path(args.copilot_session_state_dir).expanduser(),
                                           cfg, copilot_diag)
    events.extend(copilot_events)
    store = usage.Store(store_dir(args, cfg))
    new = store.upsert(events)
    removed = 0
    days = int(cfg["store"].get("retention_days") or 0)
    if days > 0:
        cutoff = usage.iso_utc(datetime.now(timezone.utc) - timedelta(days=days))
        removed = store.purge(before=cutoff)
    store.set_meta("last_scan", {"at": now_iso(), "diagnostics": diag.as_dict(),
                                 "copilot": copilot_diag.as_dict(),
                                 "sources": {
                                     "claude": ("unavailable" if not claude_available else
                                                "available" if diag.transcripts else "no matching transcripts"),
                                     "copilot": ("unavailable" if not copilot_diag.available else
                                                 "partial" if not copilot_diag.complete else
                                                 "not collected" if not copilot_diag.usage_records else "available"),
                                 },
                                 "new_events": new, "retention_removed": removed})
    print(f"Scanned {diag.transcripts} transcripts ({diag.subagent_transcripts} subagent); "
          f"skipped {diag.skipped_project_folders} non-matching project folders.")
    print(f"Found {diag.api_calls} API calls and {diag.skill_runs} skill runs; {new} new events stored "
          f"(store now holds {store.count()}).")
    if claude_available:
        print(f"Claude: {diag.api_calls} calls, {diag.skill_runs} skill runs.")
    else:
        print("Claude: unavailable/not collected; transcript directory could not be read.")
    if not copilot_diag.available:
        print("Copilot: unavailable/not collected; session-state directory could not be read.")
    elif not copilot_diag.usage_records:
        print("Copilot: unavailable/not collected; no usage events found.")
    else:
        print(f"Copilot: {copilot_diag.usage_records} usage records and "
              f"{copilot_diag.skill_runs} skill runs ({copilot_diag.session_files} session logs).")
    for count, text in ((copilot_diag.malformed_lines, "Copilot malformed lines skipped"),
                        (copilot_diag.invalid_timestamps, "Copilot records with invalid timestamps skipped"),
                        (copilot_diag.invalid_token_values, "Copilot records with invalid token values skipped"),
                        (copilot_diag.unreadable_files, "Copilot unreadable files")):
        if count:
            print(f"  note: {count} {text}")
    notes = [(diag.malformed_lines, "malformed lines skipped"), (diag.usage_without_id, "usage records without a message id"),
             (diag.missing_timestamp, "events without a timestamp skipped"), (diag.duplicate_calls_dropped, "duplicate calls dropped"),
             (diag.unreadable_files, "unreadable files"), (removed, "events removed by retention")]
    for count, text in notes:
        if count:
            print(f"  note: {count} {text}")
    store.close()
    if diag.transcripts == 0:
        print("No transcripts matched. By default only folders matching project_pattern in dashboard.toml are read; "
              "use --project TEXT or --all-projects to widen.")
    return 0


def task_log_path(args, cfg) -> Path:
    configured = getattr(args, "task_log", None) or cfg["value"].get("log_file")
    return Path(configured).expanduser() if configured else store_dir(args, cfg) / "task-log.csv"


def cmd_build(args, cfg) -> int:
    if args.collect:
        code = cmd_collect(args, cfg)
        if code:
            return code
    store = usage.Store(store_dir(args, cfg))
    events = list(store.events())
    last_scan = store.get_meta("last_scan") or {}
    store.close()

    rules, price_warnings = usage.load_price_rules(cfg)
    pricing = {"enabled": bool(rules), "currency": rules[0]["currency"] if rules else "",
               "warnings": price_warnings, "sources": sorted({r["source"] for r in rules})}
    tasks, task_issues, task_log = value.load_task_log(task_log_path(args, cfg), value.configured_sizes(cfg["value"]))
    clock = value.Clock(cfg["general"]["timezone"])
    custom = (getattr(args, "from_date", None) or "", getattr(args, "to_date", None) or "")
    allowance = copilot_allowance_snapshot(cfg)
    devin_days = devin_usage.report(store_dir(args, cfg), [])["days"]
    data = {"value": value.build_value(events, tasks, task_log, task_issues, cfg["value"], rules, pricing, clock,
                                        datetime.now(timezone.utc), allowance, custom, devin_days)}
    first = events[0]["occurred_at"] if events else ""
    last = events[-1]["occurred_at"] if events else ""
    sources = last_scan.get("sources", {"claude": "not collected", "copilot": "not collected"})
    data["meta"] = {
        "generated_at": now_iso(),
        "scope": "Local Claude Code transcripts, Copilot session events, and Devin telemetry (sessions, prompt times and tokens; no chat text), "
                 "and the task log you keep. BMAD value and AI cost cards exclude Devin. Not team-wide; no CI data. "
                 "Token counts are not premium requests, billing credits or cost. "
                 "Read-only: this page never approves, writes or changes anything.",
        "timezone": cfg["general"]["timezone"], "timezone_label": clock.label, "schema_version": usage.SCHEMA_VERSION,
        "store_events": len(events), "first_event": first, "last_event": last,
        "last_scan": last_scan.get("at", ""), "sources": sources,
    }
    data["diagnostics"] = last_scan.get("diagnostics")
    data["diagnostics_copilot"] = last_scan.get("copilot")
    data["copilot_allowance"] = allowance
    data["pricing"] = pricing
    data["devin"] = devin_usage.report(store_dir(args, cfg), data["value"]["periods"])
    data["repo"] = None if args.no_repo else repo_state.collect_repo_state(
        Path(args.root).resolve(), int(cfg["general"]["stale_artifact_days"]))

    out = Path(args.out).expanduser() if args.out else store_dir(args, cfg) / "report"
    out.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    html = (HERE / "template.html").read_text(encoding="utf-8").replace("__DATA__", payload)
    (out / "dashboard.html").write_text(html, encoding="utf-8", newline="\n")
    (out / "dashboard-data.json").write_text(json.dumps(data, indent=1), encoding="utf-8", newline="\n")
    print(f"Wrote {out / 'dashboard.html'}")
    print(f"      {out / 'dashboard-data.json'}  (aggregates and task labels; no prompt or transcript text)")
    if not events:
        print("note: the history store is empty; run `collect` first (or use `build --collect`).")
    if task_log["status"] == "not_provided":
        print(f"note: no task log at {task_log_path(args, cfg)}; time saved and rework are shown as not measured (see README).")
    for issue in task_issues[:5]:
        print(f"warning: task log: {issue}")
    for warning in data["value"]["inputs"]["warnings"]:
        print(f"warning: {warning}")
    for warning in allowance["warnings"]:
        print(f"warning: Copilot allowance: {warning}")
    return 0


def cmd_status(args, cfg) -> int:
    store = usage.Store(store_dir(args, cfg))
    scan = store.get_meta("last_scan")
    count = store.count()
    print(f"Store: {store.path}")
    print(f"Events: {count}")
    if count:
        evs = list(store.events())
        print(f"Range: {evs[0]['occurred_at']} .. {evs[-1]['occurred_at']}")
    print(f"Last scan: {scan['at'] if scan else 'never'}")
    store.close()
    devin = devin_usage.report(store_dir(args, cfg), [{"id": "all", "from": "", "to": ""}])
    if devin["last_received"]:
        period = devin["periods"][0]
        print(f"Devin telemetry: last received {devin['last_received']}; "
              f"{period['sessions']} sessions, {period['prompts']} prompts, "
              f"{period['input']} input / {period['output']} output tokens")
    else:
        print("Devin telemetry: not received yet (start the local receiver, then use Devin)")
    return 0


def cmd_export(args, cfg) -> int:
    store = usage.Store(store_dir(args, cfg))
    rules, _ = usage.load_price_rules(cfg)
    out = open(args.out, "w", encoding="utf-8", newline="\n") if args.out else sys.stdout
    n = 0
    for ev in store.events():
        cost = usage.estimate_cost(ev, rules)
        ev.update(role_group=usage.role_group(ev["skill"], cfg["role_groups"]), estimated_cost=cost,
                  currency=rules[0]["currency"] if cost is not None else None)
        out.write(json.dumps(ev) + "\n")
        n += 1
    if args.out:
        out.close()
        print(f"Wrote {n} events to {args.out}", file=sys.stderr)
    store.close()
    return 0


def cmd_purge(args, cfg) -> int:
    if not args.yes:
        print("error: purge deletes stored usage history. Re-run with --yes to confirm.", file=sys.stderr)
        return 2
    if not args.all and not args.before:
        print("error: give --before YYYY-MM-DD or --all.", file=sys.stderr)
        return 2
    store = usage.Store(store_dir(args, cfg))
    removed = store.purge(before=None if args.all else args.before)
    print(f"Removed {removed} events; {store.count()} remain.")
    store.close()
    return 0


def _iso_date(text: str) -> str:
    try:
        if len(text) != 10:
            raise ValueError
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError("use a date like 2026-11-05")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, help="settings file (default: dashboard.toml beside this script)")
    ap.add_argument("--store-dir", help="history store folder (default from dashboard.toml, ~/.bmad-dashboard)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def scan_args(p):
        p.add_argument("--projects-dir", default="~/.claude/projects", help="Claude Code transcript folder")
        p.add_argument("--copilot-session-state-dir", default="~/.copilot/session-state",
                       help="Copilot session-state root (default: ~/.copilot/session-state)")
        p.add_argument("--project", help="only folders whose name contains this text (overrides project_pattern)")
        p.add_argument("--all-projects", action="store_true", help="also read folders that do not match project_pattern")

    p = sub.add_parser("collect", help="scan transcripts into the history store")
    scan_args(p)
    p = sub.add_parser("build", help="write the HTML dashboard and JSON snapshot")
    scan_args(p)
    p.add_argument("--collect", action="store_true", help="run collect first")
    p.add_argument("--out", help="output folder (default <store>/report)")
    p.add_argument("--root", default=str(HERE.parents[1]), help="checkout to read (default: this one)")
    p.add_argument("--no-repo", action="store_true", help="skip the setup snapshot used by the troubleshooting section")
    p.add_argument("--task-log", help="task log CSV (default: [value] log_file, else task-log.csv in the history store folder)")
    p.add_argument("--from-date", metavar="YYYY-MM-DD", type=_iso_date, help="add a 'Chosen dates' period starting here")
    p.add_argument("--to-date", metavar="YYYY-MM-DD", type=_iso_date, help="add a 'Chosen dates' period ending here")
    sub.add_parser("status", help="show what the store holds")
    p = sub.add_parser("export", help="normalized events as JSON lines")
    p.add_argument("--out", help="file to write (default: stdout)")
    p = sub.add_parser("purge", help="delete stored events")
    p.add_argument("--before", help="delete events older than this date (YYYY-MM-DD)")
    p.add_argument("--all", action="store_true", help="delete everything")
    p.add_argument("--yes", action="store_true", help="confirm deletion")

    args = ap.parse_args()
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure:
        reconfigure(encoding="utf-8")
    cfg = load_config(args.config)
    return {"collect": cmd_collect, "build": cmd_build, "status": cmd_status,
            "export": cmd_export, "purge": cmd_purge}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
