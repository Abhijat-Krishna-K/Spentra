# BMAD value check

## Devin usage on this computer

This installation also records Devin CLI/Desktop session and token counters through
Devin's opt-in OpenTelemetry export. It does **not** infer billing credits or cost
from tokens, and it cannot reconstruct usage before telemetry was enabled.

In a terminal, keep the receiver running while using Devin:

```bash
python scripts/dashboard/devin_usage.py
```

Devin must have `"otel": {"endpoint": "http://127.0.0.1:4318",
"disable_user_prompt_logging": true, "disable_tool_logging": true}` in its
**user** `config.json` (`%APPDATA%\devin\config.json` on Windows). Restart
Devin after changing that setting. On this machine it was already configured;
no credentials or config file were changed during setup. The receiver binds
only to the loopback interface, accepts OTLP protobuf or JSON metrics and
logs, and discards all raw log payloads (including any prompt/tool content).
It stores session and token counters plus precise `user_prompt` timestamps in
`~/.bmad-dashboard/devin-metrics.sqlite`. User, session and prompt IDs are
stored as salted pseudonyms, not raw IDs. The dashboard groups token and
prompt events by pseudonymous member; missing user IDs are Unattributed.
The Devin database is retained until deliberately removed: the dashboard's
`purge` command affects `history.sqlite`, **not** `devin-metrics.sqlite`.
Other providers' history stays in `history.sqlite`. Keep the terminal running:
if the receiver is stopped, Devin cannot deliver telemetry. The report is a
static snapshot; rebuild to refresh it:

```bash
python scripts/dashboard/bmad_dashboard.py build --collect
```

Then open `~/.bmad-dashboard/report/dashboard.html`. `--collect` scans
Claude Code/Copilot history separately; Devin metrics arrive through the
running receiver, not through `--collect`. The original ZIP's value/cost cards
apply to Claude/Copilot and any manually logged tasks, not to Devin.
`python scripts/dashboard/bmad_dashboard.py status` shows the most recent
Devin sample separately from Claude/Copilot history. The receiver is not an
automatic Windows startup service: restart it after reboot. This loopback-only
endpoint does not collect coworkers' usage; each person must explicitly opt
into an authorized collector before team figures are possible. Prompt events
mark chat starts, not ticket completion or successful tests. AI elapsed time
for a session runs from its first prompt to an explicit end: either the CLI's
own `session_end` event or a manual completion marker you record after the
task's tests pass:

```bash
python scripts/dashboard/devin_usage.py --complete KAN-12
```

The marker stamps the most recent session with an optional ticket id. Sessions
without one show "open" and elapsed-so-far only — never a measured completion
time.
If `status` still reports no Devin samples after a new prompt, restart Devin
while the receiver is running and send another prompt; events sent before the
receiver started cannot be replayed. Check the receiver with
`curl http://127.0.0.1:4318/health` (expected: `{"status":"ok"}`).

A local, read-only dashboard that tries to answer four questions, and says so plainly when it cannot:

1. What value did BMAD provide in this period?
2. What did that value cost us?
3. Did BMAD appear to save effort or money, or cause extra effort, rework or cost?
4. How much evidence supports the answer, and how uncertain is it?

It adds files only: it does not change gates, hooks, models, personas, skills, `gate.py`, or
`scripts/bmad-token-report.py` (which keeps working as before).

```bash
python scripts/dashboard/bmad_dashboard.py build --collect   # scan usage, read the task log, write the page
# open ~/.bmad-dashboard/report/dashboard.html in a browser
```

Needs Python 3.11+, no packages. Windows: `python scripts\dashboard\bmad_dashboard.py build --collect`.

| Command | What it does |
| --- | --- |
| `collect` | Reads `~/.claude/projects` and `~/.copilot/session-state`, then upserts normalized events into `~/.bmad-dashboard/history.sqlite`. Safe to re-run; never double counts. |
| `build [--collect]` | Writes `dashboard.html` (one self-contained file, no network) and `dashboard-data.json` (every figure and its inputs) to `~/.bmad-dashboard/report/`. Options: `--task-log FILE`, `--from-date` / `--to-date` (adds a "Chosen dates" period), `--no-repo`. |
| `status` | What the store holds and when it was last scanned. |
| `export [--out F]` | Normalized usage events as JSON lines (ids and counts; no text). |
| `purge --yes --all` / `--before YYYY-MM-DD` | Delete stored history. |

## What the page shows

**Value check** (main page). A period picker, a one-line statement of the data used, then six cards under the four questions:

| Card | Shows | Appears only when |
| --- | --- | --- |
| Estimated time saved | Effort expected without BMAD minus actual effort, with a range | The task log has enough BMAD tasks per size **and** a documented comparison (see below) |
| AI cost | Known Claude cost from recorded tokens, kept separate from savings | A dated price list is configured |
| Rework linked to BMAD | Rework minutes the team attributed to BMAD | Tasks record `rework_minutes`; only `rework_cause = bmad` counts |
| Estimated net value | Value of time saved minus AI cost, with a range | Time saved, an hourly rate, a complete AI cost in the same currency, and `same_scope_as_usage = true` all exist. Otherwise it reads "Not final" with an upper bound and what is missing |
| Work measured | How many BMAD and non-BMAD tasks sit behind the figures and how many were used | A task log exists |
| Evidence quality | Status and one-line reason for each figure | Always |

Every card has a **How this was worked out** panel: what was counted, what it was compared with, the formula,
the period and coverage, the assumptions and the limits. Observed facts (recorded minutes, tokens) are kept
apart from estimates (what would have happened without BMAD).

**Details** (secondary). Task comparison by size, AI usage in the period, data health, a short setup check and
how to record tasks. Nothing there is a value measure on its own.

### Status words

| Status | Meaning |
| --- | --- |
| Measured | Counted directly from records (tasks you logged, tokens recorded) |
| Estimated | Depends on a comparison or assumption, so it carries a range and caveats |
| Incomplete | Some needed data is missing; the figure covers only part of the picture |
| Not measured yet | The data does not exist. The card says what is needed. **Not zero** |
| No data in this period | Data exists in other periods; nothing matches these dates. **Not zero** |
| Zero | A real 0 from records that exist, shown as a normal number such as "0 min" |

## How value is compared

Time saved only appears when there is a defined comparison, chosen per task size:

1. **Logged tasks done without BMAD.** If a size has at least `min_tasks_per_size` (default 5) BMAD tasks and
   the same number of `without_bmad` tasks in the chosen period, the saving is
   `(average minutes without BMAD − average minutes with BMAD) × number of BMAD tasks`.
   The range is a 95% range from the spread in the logged minutes (Welch's t interval).
2. **Documented baseline.** Otherwise, if `dashboard.toml` has a `[[value.baseline]]` for that size, the saving is
   the sum of `baseline minutes − actual minutes` over the BMAD tasks. The range is the `low` / `high` you
   gave for the baseline. A baseline must name its source and which tasks it covers.
3. **Neither.** The size is left out and the card says why. If no size can be compared, time saved is "Not measured yet".

How comparable tasks are chosen, and what is *not* handled:

- Tasks are compared **only within the same size label**, and only tasks finished in the chosen period are used.
  Size should be set before work starts; the dashboard cannot check that.
- Minutes mean hands-on effort **including** any rework, counted the same way with and without BMAD.
  Rework is therefore already inside time saved; the rework card shows how much of it the team put down to BMAD.
- **Team experience, tooling and difficulty beyond the size label are not adjusted for.** Easier tasks given to BMAD,
  or people getting faster over time, can make the saving look bigger than it is. This is stated on the page.
- Sizes are added together, so the combined range is wider than strictly necessary.
- Blank `rework_minutes` means "not recorded", never zero. Revisions with an unknown or other cause are not blamed on BMAD.

## Net value and AI cost

- Net value = time saved (hours) × `hourly_rate` − AI cost. It is shown only with one currency, a complete AI cost,
  and `same_scope_as_usage = true` (you confirm every logged task was done on this computer, where usage is recorded).
  Otherwise the page shows "Not final" and a "at most" figure that subtracts only the known AI cost.
- AI cost counts **all** recorded usage in the period, whether or not a BMAD skill was active, so it does not understate
  cost. The share with a BMAD skill active is shown separately as a best guess.
- Only Claude Code usage can be priced. Copilot is recorded as tokens, not money or premium requests, so it is never priced;
  if Copilot usage exists in the period the AI cost reads "Incomplete".
- Other costs of using BMAD (training, set-up, unlogged review time) are not included.

## Recording tasks (the only new data)

Create `~/.bmad-dashboard/task-log.csv` (or set `[value] log_file` or pass `--task-log`). One row per finished task,
labels and numbers only. See `task-log.example.csv`.

```csv
date,size,method,actual_minutes,rework_minutes,rework_cause
2026-11-03,medium,bmad,240,30,bmad
2026-11-04,medium,without_bmad,360,,
```

| Column | Meaning |
| --- | --- |
| `date` | Day the task finished, `YYYY-MM-DD` |
| `size` | One of `[value] sizes` (default `small`, `medium`, `large`) |
| `method` | `bmad` or `without_bmad` |
| `actual_minutes` | Hands-on effort, including rework, above zero |
| `rework_minutes` | Minutes redoing work, 0 to `actual_minutes`; blank = not recorded |
| `rework_cause` | `bmad`, `other` or `unknown` (blank counts as unknown when there is rework) |

Rows that fail these checks are ignored and listed (by line number) under Details → Data health.
Any other column, such as a free-text note, is ignored and never stored. **Do not put task titles, prompts or names in the file.**
The file lives outside the repo and the dashboard only ever reads it.

## Configure

`dashboard.toml`: timezone (also decides which calendar day an event belongs to), project pattern, role groups (used by `export`),
optional `[[pricing]]`, and the new `[value]` section (`log_file`, `sizes`, `min_tasks_per_size`, `hourly_rate` + `currency` +
`rate_source`, `same_scope_as_usage`, `[[value.baseline]]`). A missing setting never produces a guess: the matching figure
reads "Not measured yet" and lists what it needs. The optional `[copilot_allowance]` snapshot appears only as a side note under AI cost.

## Guarantees

- **Read-only.** It reads transcripts, the task log and repo files; it never approves, revokes, writes to the repo,
  or runs `apply_models` / `sync_qa_skills`.
- **Usage collection is unchanged.** Same attribution as `scripts/bmad-token-report.py`; Copilot usage is attributed to the
  latest preceding skill invocation.
- **Local and minimal.** No prompts, replies or raw context paths are stored. Project labels retain only a match to
  `project_pattern` or an anonymous hash. History lives outside the repo.
- **No guessed values.** No time, money or quality figure is shown without its inputs; each figure lists its assumptions.
- **Traceable.** `dashboard-data.json` holds every figure for every period plus the anonymous task rows it was computed from.

## Limits (also shown in the page)

Only local Claude Code transcripts and Copilot session events on this machine, plus the task log: no teammates or CI.
Missing Copilot logs are unavailable/not collected, not zero usage. Skill runs and attribution are inferred. Claude Code
deletes old transcripts, so usage history starts at your first `collect`. Activity (tokens, skill runs, approvals) is never
used as proof of savings or quality. Gate, artifact, QA and configuration pages were removed from the page; a short setup check
remains under Details and the full snapshot is still in `dashboard-data.json` (`repo`).

## What would make BMAD's value measurable

Minimal, privacy-conscious additions, all numbers and labels: (1) the task log above, kept by whoever finishes the task
or exported from the tracker with only date, size label and minutes; (2) a documented baseline per size or at least 5 logged
`without_bmad` tasks per size; (3) an hourly rate and a Claude price list for money values; (4) for team-wide figures,
usage collected from every contributor, or `same_scope_as_usage` kept false.

## Tests

```bash
python -m unittest discover -s scripts/dashboard/tests -v
```
