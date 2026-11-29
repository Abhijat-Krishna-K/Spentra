---
title: Spentra - personal expense tracking MVP
status: draft
created: 2026-11-27
updated: 2026-11-29
---

# PRD: Spentra

## Purpose and Vision

This PRD defines a personal-use MVP based on
`../briefs/brief-Spentra-2026-11-27/brief.md`. Spentra turns a receipt into
an accurate record of *my* spending, even if I paid for several people.
Correcting the scan comes before splitting; monthly views use my share, not
the total I handed the cashier. Friends never have to join or approve anything.

**[ASSUMPTION: The first build is a mobile-friendly, local-first web app. OCR
runs in the browser; a loopback-only SQLite backend mirrors corrected records
for local durability. No account or cloud sync is required.]**
**[ASSUMPTION: Prototype amounts use a single INR currency.]**

## User and Journeys

Primary user: a person tracking private spending across solo and group
purchases. Friends are names in a personal record, not product users.

- **UJ-1, shared snacks:** Abhijat opens a photo or uploads an invoice, checks
  extracted lines and total, corrects mistakes, chooses who attended from a
  saved group, enters unequal shares, then sees only his own share count
  toward the food total.
- **UJ-2, solo purchase:** Abhijat adds a receipt or manually enters a
  purchase, checks its suggested category and saves the entire amount as his
  own spending.
- **UJ-3, month end:** Abhijat compares his own total to the prior month,
  checks his highest category and sees an evidence-based possible saving
  instead of an invented "money saved" claim.

## Terminology

- **Receipt:** Corrected merchant/date/items/total of a purchase.
- **Payment:** Full amount paid at checkout, regardless of who consumed it.
- **Share:** Amount attributed to a participant for this Receipt; the
  owner's Share contributes to personal spending.
- **Group:** Reusable private list of names; only selected participants are
  included in a particular Receipt.
- **Category:** Editable label for personal-spending analysis.

## Functional Requirements

### Capture and Correct

- **FR-1. Profile and Groups:** The owner enters a name at first use and can
  create Groups, add names, and select a subset for each Receipt. A one-off
  participant does not have to join the Group. Given a saved Group, when
  selected on a new Receipt, then its names are available without re-entry;
  unselected members receive no Share.
- **FR-2. Scan and preview:** The owner can upload or capture an image; the app
  attempts to extract item names, prices, merchant, date and total, and shows
  editable results before saving. Given an OCR failure or unreadable image,
  when correction is needed, then manual entry remains available and no
  extracted value is saved without review. Flag uncertain or missing totals.
- **FR-3. Manual correction:** Item names and amounts, date, merchant and
  total can be corrected. Given a changed item amount, when the item sum and
  Payment disagree, then the mismatch is visible rather than silently
  changing either value.

### Allocate and Record

- **FR-4. Private split:** A Receipt may be mine alone or split among named
  people with different amounts. Given a Payment of 600 and Shares of 200,
  250 and 150, when saved, then personal spending rises by 200 and Payment
  remains 600. Given Shares that do not sum to Payment, saving is blocked
  with the remaining amount displayed. Zero Shares are allowed for someone
  who attended but bought nothing.
- **FR-5. Categories:** The app suggests a Category from available Receipt
  information; the owner can override it. Given a saved Receipt, when the
  Category changes, then monthly grouping changes without modifying the
  Payment or Shares. **[ASSUMPTION: The first slice uses one Category per
  Receipt; mixed-category line-level attribution is deferred.]**
- **FR-6. Storage and history:** The owner can review and edit saved Receipts
  and their Shares. Duplicate-looking Receipts are not automatically merged.
  Corrected records are cached in the browser and mirrored to the local
  backend when reachable; conflicts must not silently overwrite either copy.
  Clearing browser storage or deleting the SQLite file may erase one copy.
  No image or OCR text is retained beyond corrected Receipt fields without
  explicit future consent.

### Monthly Review

- **FR-7. Monthly summary:** Show current month personal Share total, prior
  month total and difference, top Category and Category breakdown. Given a
  group Receipt paid in full by the owner, the summary uses only the owner's
  Share; Payment is separately inspectable.
- **FR-8. Savings lens:** Suggest how spending *could* have been reduced using
  actual category changes or a voluntary "planned"/"impulse" mark on the
  owner's Share. Given insufficient history, show "not enough data" rather
  than a fabricated saving. Suggestions are hypothetical, not financial advice.

## Quality and Privacy

- Store and calculate monetary values as integer minor units; never use
  floating-point sums for allocation. Dates and monthly boundaries follow
  the device's local calendar.
- Screen-reader labels, keyboard controls and visible validation must cover
  scanning, editing and saving. A failed OCR attempt must not block manual use.
- Scanned images are processed on-device in the initial build; OCR language
  files may need a network download on first use. Corrected friend names and
  Receipt fields may be sent to the loopback backend, but images and data
  must not be sent to an external backend or analytics service.
- The loopback backend has no authentication and must never be exposed on a
  public interface. Make limitations of browser/SQLite storage conspicuous;
  remote backup/sync and retention/deletion need decisions before public use.

## Non-Goals and MVP Slice

No friend accounts, payment requests, debt settlement, bank integrations,
automatic charges, multi-currency conversion or claims of verified savings.
First build: onboarding, Groups, local Receipts, editable OCR preview with
manual fallback, unequal private splits, history and month-end view.
Subsequent work: reliable line-item Category allocations, evidence thresholds
for OCR confidence and cross-device backup.

## Success and Counter-Metrics

- Success: the owner can complete UJ-1 end to end, see matching Payment and
  Shares, and find the saved Receipt on return (FR-1 through FR-7).
- Success: monthly personal totals reconcile to the owner's saved Shares;
  all suggested savings reference an actual comparison (FR-7, FR-8).
- Counter-metric: do not reduce entry time by silently accepting wrong OCR,
  inventing participants or hiding unallocated amounts.

## Open Decisions

1. Confirm target platform and single currency before broader use.
2. Decide local backup, deletion and whether to retain original images.
3. Decide how to attribute tax/discounts and mixed-category items to Shares;
   the MVP must not claim item-level accuracy it does not have.
4. Validate OCR quality on real invoices, including blurry photos, discounts
   and receipts with totals unlike the sum of extracted item prices.
