---
status: published
stepsCompleted: [requirements-extracted, epics-proposed, stories-drafted]
inputDocuments:
  - briefs/brief-Spentra-2026-11-27/brief.md
  - prds/prd-Spentra-2026-11-27/prd.md
jiraProject: KAN
jiraStatus: published-and-verified
jiraStoryPointsField: customfield_10016
---

# Spentra - Epic and Story Backlog

Backlog for a personal-use MVP. Estimates are relative Fibonacci story points
(SP), not hours or promises. A point includes UI, business rules, accessibility,
local persistence and meaningful verification. No Jira issues have been created.
Architecture and UX contracts are not yet available, so technical assumptions
from the draft PRD may change the estimates. The in-progress `app/` scaffold
is not evidence that these stories are complete. The PRD remains a draft, so
estimates and scope may need refinement before implementation.

## Requirements Inventory

### Functional Requirements

- FR-1: Owner name, reusable groups, selectable outing participants.
- FR-2: Receipt image OCR with editable preview and manual fallback.
- FR-3: Correct merchant/date/items/total, expose mismatches.
- FR-4: Allocate private unequal shares; total shares must reconcile with payment.
- FR-5: Suggest a category and allow correction.
- FR-6: Store receipts locally, review and edit history.
- FR-7: Show personal spending this month, previous month and categories.
- FR-8: Offer optional spending reflections and evidence-based savings insights.

### Non-Functional Requirements

- NFR-1: Money calculations use integer minor units; exact reconciliation.
- NFR-2: Receipt images and friend names stay local in the initial build.
- NFR-3: Screen-reader labels, keyboard operation and visible errors.
- NFR-4: OCR failure never blocks manual entry; missing data is not invented.
- NFR-5: Local-only data-loss risk is visible; no silent retention of images.

### Additional Requirements and Open Decisions

- No architecture or UX contract exists yet; mobile-friendly browser prototype,
  on-device OCR and single INR currency are draft PRD assumptions.
- Before wider reliance, confirm platform, currency, data backup/deletion,
  mixed-category attribution and tax/discount split rules.

### FR Coverage Map

| Requirement | Epic / Stories |
| --- | --- |
| FR-1 | 1.1 (owner), 3.1 (groups and participants) |
| FR-2 | 2.1, 2.2, 2.3 |
| FR-3 | 2.2 |
| FR-4 | 3.2, 3.3 |
| FR-5 | 1.2, 2.3 |
| FR-6 | 1.1, 1.3, 1.4, 3.3 |
| FR-7 | 1.2 (initial total), 4.1, 4.2 |
| FR-8 | 4.3 |

## Epic List

1. **Know what I personally spent** (16 SP): use a private, useful tracker
   immediately, even without a receipt scanner or friends. FR-1, FR-5, FR-6,
   FR-7 (basic monthly total).
2. **Turn a receipt into a trustworthy record** (16 SP): scan and correct a
   receipt before it affects the ledger; retain manual entry when OCR fails.
   Builds on Epic 1. FR-2, FR-3, FR-5.
3. **Track shared outings without involving friends** (18 SP): reuse names
   privately, allocate unequal amounts and separate payment from personal
   spending. Builds on Epic 1; OCR is optional. FR-1, FR-4, FR-6.
4. **Understand patterns and possible savings** (13 SP): compare months,
   inspect categories and receive honest, attributable suggestions. Builds
   on the personal ledger from Epic 1; group and OCR data improve it but are
   not required. FR-7, FR-8.

**Total: 13 stories, 63 SP.** Sequence: 1 -> (2 and 3) -> 4.

## Jira Issue Map

- Epic 1: KAN-4
- Epic 2: KAN-5
- Epic 3: KAN-6
- Epic 4: KAN-7
- Story 1.1: KAN-8 (3 SP, parent KAN-4; verified)
- Story 1.2: KAN-9 (5 SP, parent KAN-4)
- Story 1.3: KAN-10 (5 SP, parent KAN-4)
- Story 1.4: KAN-11 (3 SP, parent KAN-4)
- Story 2.1: KAN-12 (8 SP, parent KAN-5)
- Story 2.2: KAN-13 (5 SP, parent KAN-5)
- Story 2.3: KAN-14 (3 SP, parent KAN-5)
- Story 3.1: KAN-15 (5 SP, parent KAN-6)
- Story 3.2: KAN-16 (8 SP, parent KAN-6)
- Story 3.3: KAN-17 (5 SP, parent KAN-6)
- Story 4.1: KAN-18 (5 SP, parent KAN-7)
- Story 4.2: KAN-19 (3 SP, parent KAN-7)
- Story 4.3: KAN-20 (5 SP, parent KAN-7)

## Epic 1: Know What I Personally Spent - 16 SP

### Story 1.1: Enter my name and keep my data private - 3 SP
As the owner, I want my name and entries to persist on this device so I can
return to my own ledger. Covers FR-1, FR-6; NFR-2, NFR-5.

- Given a first visit, when I enter a non-blank name, then my private ledger
  opens and my name appears as the owner.
- Given I return in the same browser, when the app loads, then my name and
  previously saved data remain; the app explains that clearing local storage
  can erase them.
- Given no account exists, when the app starts, then no friend is contacted
  and no data is sent to an external backend; corrected records can sync
  with the loopback-only SQLite service on this device.

### Story 1.2: Record a solo expense and its category - 5 SP
As the owner, I want to enter an amount, date, merchant and editable category
so I can begin tracking without a scan. Covers FR-5, FR-7; NFR-1.

- Given a valid positive amount and date, when I save a solo expense, then its
  payment and my share are equal and the month's total includes that share.
- Given an invalid amount, when I try to save, then I see a correction prompt
  and no partial record is written.
- Given a category suggestion, when I select another category, then the saved
  expense uses my choice.

### Story 1.3: Find and correct my expense history - 5 SP
As the owner, I want to revisit saved expenses and edit mistakes so I can
trust the ledger. Covers FR-6.

- Given saved expenses, when I open history, then each shows date, merchant,
  payment, personal share and category, newest first.
- Given a saved expense, when I correct its date, amount or category, then the
  history and monthly total reflect the new value without duplicating it.

### Story 1.4: Control local records - 3 SP
As the owner, I want clear retention and explicit deletion so I am not
surprised by private data left on my device. Covers FR-6; NFR-2, NFR-5.

- Given an expense I no longer want, when I explicitly delete it, then the
  record disappears and totals recalculate; cancellation leaves it untouched.
- Given local-only storage, when I first use the app, then I see a clear
  warning that no cross-device backup exists; raw scan images are not kept.

## Epic 2: Turn a Receipt into a Trustworthy Record - 16 SP

### Story 2.1: Capture or upload a receipt image - 8 SP
As the owner, I want OCR to propose a receipt so I can avoid retyping it.
Covers FR-2; NFR-2, NFR-4.

- Given an image, when OCR completes, then the app proposes readable merchant,
  date, items, amounts and total for review, without auto-saving any value.
- Given an offline language model or an unreadable photo, when OCR fails, then
  the error is visible and I can still enter the receipt manually.
- Given a scanned image, when I leave the form, then raw image data is not
  persisted as part of the ledger.

### Story 2.2: Correct scanned lines before saving - 5 SP
As the owner, I want to edit detected details and see discrepancies so an OCR
mistake cannot corrupt a split. Covers FR-2, FR-3; NFR-1, NFR-3.

- Given OCR output, when I change a line's name, amount, merchant, date or
  total, then the preview uses the corrected values before allocation.
- Given item amounts that do not match the stated total, when I review the
  receipt, then the discrepancy is shown; neither side changes silently.
- Given a missing total, when I attempt to save, then I must supply a valid
  total instead of accepting an invented one.

### Story 2.3: Handle receipts OCR cannot classify - 3 SP
As the owner, I want to finish the expense manually when recognition or
classification fails. Covers FR-2, FR-5; NFR-4.

- Given incomplete OCR lines, when I manually add, edit or remove an item,
  then the form retains my corrected entries.
- Given no reliable category, when I review, then the app labels the
  suggestion as uncertain and allows me to select a category.

## Epic 3: Track Shared Outings Without Involving Friends - 18 SP

### Story 3.1: Save groups and choose outing participants - 5 SP
As the owner, I want reusable friend names with per-outing selection so I
don't retype names or include absent friends. Covers FR-1; NFR-2.

- Given a saved group, when I start a shared receipt, then I can select only
  those who attended, plus myself, without involving their accounts.
- Given an occasional guest, when I add a name just for this receipt, then
  the guest participates in this split but is not added to the group.

### Story 3.2: Allocate different amounts and reconcile payment - 8 SP
As the owner, I want to enter different shares for each person so my personal
spending remains accurate. Covers FR-4; NFR-1, NFR-3.

- Given a payment of 600 and shares of 200, 250 and 150, when I save, then
  the shares reconcile to 600 and only 200 enters my personal total.
- Given allocations totaling less or more than payment, when I try to save,
  then the remaining or excess amount is visible and saving is blocked.
- Given someone attended but bought nothing, when I allocate zero, then
  that person can remain listed without changing the total.

### Story 3.3: Revisit payment and private split details - 5 SP
As the owner, I want to see and fix a past shared expense so I can remember
who consumed what. Covers FR-4, FR-6.

- Given a saved shared receipt, when I open it, then I see full payment, my
  share and each named person's share, without any payment request being sent.
- Given a corrected split, when I save the edited shares, then the new
  allocations must reconcile and monthly personal totals update once.

## Epic 4: Understand Patterns and Possible Savings - 13 SP

### Story 4.1: Compare my spending month to month - 5 SP
As the owner, I want this month's personal total beside last month's so I
know whether my habits changed. Covers FR-7.

- Given a selected month, when I open the summary, then only my share of
  each expense dated in that month contributes, with the previous month and
  numeric difference alongside it.
- Given no previous-month entries, when I review the comparison, then it
  says there is insufficient history rather than claiming a measured saving.

### Story 4.2: See my highest-spend category - 3 SP
As the owner, I want a category breakdown so I can see where my own money
went. Covers FR-7.

- Given expenses in multiple categories, when I open a month, then the
  highest personal-spend category is identifiable and the categories add up
  to my monthly total.
- Given an edited category or shared split, when I revisit the month,
  then the chart and top category reflect the corrected personal share.

### Story 4.3: Get honest, optional savings reflections - 5 SP
As the owner, I want hypothetical, grounded prompts that help me spend more
intentionally without being told I saved money I did not save. Covers FR-8.

- Given comparable prior spending, when a category rose, then any "could
  have spent less" figure states its basis and is marked hypothetical.
- Given I optionally label my own share "planned" or "impulse", when I review
  the month, then that label can inform the insight; leaving it blank never
  blocks recording.
- Given too little history, when I open insights, then the app explains why
  no reliable suggestion can be made.

## Jira Publication Gate

Published to `KAN` (Merlin Baiju & Co) on
`anniemerlin2002.atlassian.net`: 4 Epic issues (KAN-4 through KAN-7) and
13 Story issues (KAN-8 through KAN-20). Each Story uses the Jira number field
`customfield_10016` ("Story point estimate"). A read-back of all 17 issues
verified the four issue types, every Story's parent Epic, and all 63 SP against
the local issue map; no mismatches were found. The local PRD remains draft
pending platform, currency and data-retention decisions.
Story 1.1's local-only acceptance criterion above reflects the owner's
subsequent request for a local backend; the KAN-8 description was updated to
match on 2026-11-29.

## Implementation Progress (Verified in Jira)

As of 2026-11-29 the React frontend lives in `frontend/`, the loopback-only
SQLite API lives in `backend/`, the UI has 10 passing tests, the API has
3 passing tests, and the frontend production build passes. The Vite proxy
reaches the API and the emulator can reach Vite through `adb reverse`.

- **Done (after In Progress):** KAN-9, KAN-10, KAN-11, KAN-15,
  KAN-16, KAN-17, KAN-18, KAN-19 and KAN-20. Representative UI and
  business-rule tests pass.
- **In Progress:** KAN-8 (local-backend criterion updated in Jira; persistence
  needs a full browser-return verification), KAN-12, KAN-13 and KAN-14
  (receipt OCR and correction still need real-image validation).
- **Epics:** KAN-4 and KAN-5 are In Progress; KAN-6 and KAN-7 are Done.
- On 2026-11-29 all 17 issue statuses were read back from Jira and matched
  this list; no mismatches were found.
