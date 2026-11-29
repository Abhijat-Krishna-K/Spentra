---
title: 'Enable privacy-safe Devin chat telemetry tracking'
type: 'feature'
created: '2026-11-29'
status: 'done'
route: 'oneshot'
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent - do not modify unless human renegotiates">

## Intent

**Problem:** The local Devin receiver is not running, and its stored counters
discard user identity and the timestamp of each chat prompt. This prevents
the requested per-developer usage and ticket-start tracking.

**Approach:** Run the existing loopback-only OTLP receiver, extend it to
retain privacy-safe prompt timestamps and token usage keyed by user and
session, and verify its ingestion. Do not store prompt or tool text, infer
ticket completion from an assistant response, or claim a team-wide feed
until other developers opt in.

</frozen-after-approval>

## Implementation Notes

- Use Devin's documented `user_prompt`, `api_request`, and token metrics;
  available `user.id` and `session.id` enable attribution when present.
- Preserve current daily aggregates and idempotent behavior; new event detail
  lives locally in an additive SQLite table and treats absent identity as
  unattributed.
- The current user config already exports to localhost with prompt/tool text
  disabled; starting the receiver is the immediate runtime fix.
- Extended `scripts/dashboard/devin_usage.py` to accept protobuf/JSON prompt
  and token events; an additive `activity` table preserves exact timestamps
  and salted pseudonyms for users, sessions and prompts. Legacy aggregates
  remain intact.
- Updated the dashboard's Devin usage card, pseudonymous per-member table,
  status command and README. No new credentials were stored.
- Tests: 113 dashboard tests passed (4 pre-existing skips); 6 focused
  telemetry tests passed after adding the migration case. An HTTP smoke test
  against a temporary store saved one attributed timestamped prompt without
  retaining its raw ID or text; the live receiver answers `/health`.
- Live verification passed: two real `user_prompt` events from the Devin
  client reached the receiver and were stored attributed (pseudonymous user,
  session, prompt keys) with nanosecond timestamps; no raw IDs or text.
  `bmad_dashboard.py status` reports the last received sample and
  `dashboard.html`/`dashboard-data.json` expose prompt counts and the member
  breakdown. Token events decode identically; none emitted yet in the first
  seconds of a new turn.
- Follow-up (same scope): added `session_end` capture, per-session AI elapsed
  (first prompt -> completion/end, else "open" elapsed-so-far), a manual
  `devin_usage.py --complete TICKET` completion marker stored in a new
  `detail` column, and a "Devin sessions — AI chat elapsed" dashboard table.
  Live session 1cdaf033 now shows 7 prompts / 493.6s open. 117 tests pass.
- Review subagents were skipped because this session disallows subagents;
  changes were inspected directly and tested. No commit was made: the
  worktree contains unrelated untracked project files.
