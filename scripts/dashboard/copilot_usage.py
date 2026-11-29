"""Collect local GitHub Copilot usage events into the dashboard event schema."""

from __future__ import annotations

import json
import stat
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import usage

SOURCE = "copilot-session-state-local"
PROVIDER = "github-copilot"
MAX_SQLITE_INTEGER = (1 << 63) - 1
TOKEN_FIELDS = {
    "input_tokens": "inputTokens",
    "cache_write_tokens": "cacheWriteTokens",
    "cache_read_tokens": "cacheReadTokens",
    "output_tokens": "outputTokens",
}


@dataclass
class Diagnostics:
    available: bool = False
    complete: bool = True
    session_files: int = 0
    lines: int = 0
    malformed_lines: int = 0
    invalid_timestamps: int = 0
    invalid_token_values: int = 0
    usage_records: int = 0
    skill_runs: int = 0
    unreadable_files: int = 0
    errors: list[str] = field(default_factory=list)

    def error(self, text: str) -> None:
        self.complete = False
        if len(self.errors) < 20:
            self.errors.append(text)

    def as_dict(self) -> dict:
        return asdict(self)


def _session_label(value: str, pattern: str) -> str:
    return usage.project_label(value, pattern)


def collect(root: Path, cfg: dict, diag: Diagnostics) -> list[dict]:
    """Read usage events without retaining context paths or conversational content."""
    try:
        children = sorted(root.iterdir())
    except OSError as exc:
        diag.error(f"session-state directory unavailable ({type(exc).__name__})")
        return []

    diag.available = True
    sessions = []
    for child in children:
        try:
            is_directory = stat.S_ISDIR(child.stat().st_mode)
        except OSError as exc:
            diag.unreadable_files += 1
            diag.error(f"session {usage.short_hash(child.name, 16)}: path unreadable ({type(exc).__name__})")
            continue
        if is_directory:
            sessions.append(child)

    events: list[dict] = []
    general = cfg["general"]
    pattern = general["project_pattern"]
    ingested_at = usage.iso_utc(datetime.now(timezone.utc))

    for session_dir in sessions:
        event_file = session_dir / "events.jsonl"
        session_hash = usage.short_hash(session_dir.name, 16)
        try:
            stream = event_file.open(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        except OSError as exc:
            diag.unreadable_files += 1
            diag.error(f"session {session_hash}: events.jsonl unreadable ({type(exc).__name__})")
            continue

        diag.session_files += 1
        records: list[tuple[int, dict]] = []
        try:
            with stream:
                for line_number, line in enumerate(stream, 1):
                    if not line.strip():
                        continue
                    diag.lines += 1
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        diag.malformed_lines += 1
                        diag.error(f"session {session_hash}: malformed JSON on line {line_number}")
                        continue
                    if not isinstance(record, dict):
                        diag.malformed_lines += 1
                        diag.error(f"session {session_hash}: non-object event on line {line_number}")
                        continue
                    records.append((line_number, record))
        except OSError as exc:
            diag.unreadable_files += 1
            diag.error(f"session {session_hash}: events.jsonl unreadable ({type(exc).__name__})")
            continue

        context: dict = {}
        for _, record in records:
            data = record.get("data")
            if record.get("type") == "session.start" and isinstance(data, dict):
                candidate = data.get("context")
                if isinstance(candidate, dict):
                    context = candidate
                break
        project_value = next((context.get(key) for key in ("repository", "gitRoot", "cwd")
                              if isinstance(context.get(key), str) and context[key]), "")
        label = _session_label(project_value, pattern) if project_value else f"project-{session_hash[:6]}"

        timeline: list[tuple[datetime, int, dict]] = []
        for line_number, record in records:
            kind = record.get("type")
            if kind not in {"skill.invoked", "session.usage_record"}:
                continue
            timestamp = record.get("timestamp")
            parsed = usage.parse_ts(timestamp) if isinstance(timestamp, str) else None
            if parsed is None:
                diag.invalid_timestamps += 1
                diag.error(f"session {session_hash}: invalid timestamp on line {line_number}")
                continue
            timeline.append((parsed, line_number, record))

        active_skill = usage.NO_SKILL
        for occurred_at, line_number, record in sorted(timeline, key=lambda item: (item[0], item[1])):
            data = record.get("data")
            if not isinstance(data, dict):
                continue
            if record["type"] == "skill.invoked":
                name = data.get("name")
                if isinstance(name, str) and name:
                    active_skill = name
                    diag.skill_runs += 1
                    events.append({
                        "event_id": usage.short_hash(f"copilot-run|{session_hash}|{line_number}", 20),
                        "occurred_at": usage.iso_utc(occurred_at),
                        "source": SOURCE,
                        "provider": PROVIDER,
                        "model": "",
                        "project": label,
                        "repository": label,
                        "session_id": session_hash,
                        "skill": active_skill,
                        "event_type": "skill_run",
                        "input_tokens": 0,
                        "cache_write_tokens": 0,
                        "cache_read_tokens": 0,
                        "output_tokens": 0,
                        "attribution_confidence": "direct",
                        "source_path_hash": usage.short_hash(str(event_file), 16),
                        "ingested_at": ingested_at,
                        "schema_version": usage.SCHEMA_VERSION,
                    })
                continue

            usage_data = data.get("usage")
            if not isinstance(usage_data, dict):
                diag.invalid_token_values += 1
                diag.error(f"session {session_hash}: invalid token record on line {line_number}")
                continue
            tokens: dict[str, int] = {}
            invalid = False
            for output_field, input_field in TOKEN_FIELDS.items():
                value = usage_data.get(input_field, 0)
                if (not isinstance(value, int) or isinstance(value, bool)
                        or value < 0 or value > MAX_SQLITE_INTEGER):
                    invalid = True
                    break
                tokens[output_field] = value
            if invalid:
                diag.invalid_token_values += 1
                diag.error(f"session {session_hash}: invalid token value on line {line_number}")
                continue

            occurred = usage.iso_utc(occurred_at)
            diag.usage_records += 1
            events.append({
                "event_id": usage.short_hash(f"copilot|{session_hash}|{line_number}", 20),
                "occurred_at": occurred,
                "source": SOURCE,
                "provider": PROVIDER,
                "model": usage_data.get("model") if isinstance(usage_data.get("model"), str) else "",
                "project": label,
                "repository": label,
                "session_id": session_hash,
                "skill": active_skill,
                "event_type": "api_call",
                **tokens,
                "attribution_confidence": "direct" if active_skill != usage.NO_SKILL else "none",
                "source_path_hash": usage.short_hash(str(event_file), 16),
                "ingested_at": ingested_at,
                "schema_version": usage.SCHEMA_VERSION,
            })
    return events
