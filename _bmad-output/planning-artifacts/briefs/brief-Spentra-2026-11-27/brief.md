---
title: Spentra - personal spending, without the group-bill distortion
status: draft
created: 2026-11-27
updated: 2026-11-27
---

# Product Brief: Spentra

## The Idea

Spentra is a private expense tracker for someone who wants a truthful picture of
what *they* spent, even when one receipt covers several friends. Scan or upload
a receipt, check and correct the extracted items, then save it as personal
spending or allocate different amounts to people in a saved group. Monthly views
compare the user's own spending with last month, highlight the largest category,
and offer evidence-based ways to spend less.

This starts as a personal tool, not a bill-collection app or a social network.
Friends do not need accounts, receive requests, or see the user's records.

## Problem and User

After a shared snack run, the person who paid might have a receipt for everyone,
but only part of it was their own spending. Logging the full amount inflates
their food budget; ignoring the receipt loses the purchase history altogether.
Typing every line and friend's name repeatedly is tedious, while OCR mistakes
make automatic totals hard to trust. Generic monthly totals rarely explain
*what changed* or what could be different next month.

The first user is Abhijat, tracking personal expenses and privately recording
friends' unequal shares for later reference. The meaningful distinction is
**amount paid** versus **personal share**; the monthly spending total uses the
latter. The amount paid and per-person allocation remain visible on the receipt.

## Core Experience

1. On first use, enter your name. Create reusable groups with friends' names.
2. Capture or upload a receipt. Extract its date, merchant, items, amounts and
   total where readable. Preview the scan and edit any mistaken or missing item
   before proceeding; mark uncertain results for review.
3. Choose "mine" or a saved group. For a group receipt, select only the people
   present, optionally add a one-off participant, and assign **unequal** item
   shares or amounts. Show the remaining unallocated amount and require the
   allocation to reconcile with the corrected receipt total before saving.
   Keep taxes, service charges and discounts visible when present, with editable
   handling if the scan cannot place them reliably.
4. Suggest categories such as food, grocery, fuel and entertainment; allow
   correction. Optionally mark *your share* "planned" or "impulse" in one tap,
   with no label required to finish.
5. Review a month: personal total and change from last month, category
   breakdown and top category, plus specific hypothetical savings insights
   grounded in prior spending (and in planned/impulse labels only if supplied).
   Never present guesses as money actually saved.

## First-Version Boundary

Include manual correction and manual expense entry when there is no usable
receipt, private group/participant management, receipt-level unequal splits,
editable categories, and a monthly summary. Do not send payment requests,
settle balances, connect bank accounts, or automatically charge anyone.
Friend shares are a private record, not a verified debt ledger.

**[ASSUMPTION]** Start mobile-first for camera capture, but the target platform
has not been chosen. OCR provider, on-device versus cloud processing, offline
behavior, backup and data retention are open decisions. No currency is assumed.
Receipt images and friends' names are sensitive: data handling and deletion
must be decided before implementation, not improvised after launch.

## How We'll Know It Helps

- A scanned receipt can be corrected and saved with the intended personal and
  friend shares, and the allocations agree with its total.
- Monthly personal totals do not rise by the friends' shares merely because
  the user paid the whole bill; the user can still inspect the full payment.
- On a return visit, a saved group avoids re-entering names, and a partial
  outing does not force all group members into the split.
- Comparison and savings messages point to the transactions or categories
  behind them; with too little history, the app says so rather than inventing
  a recommendation.

## Next Decisions

Confirm target platform, currency and whether the month-end view should also
show cash paid and outstanding friend shares alongside personal consumption.
Test real receipts before committing to an OCR approach, especially mixed
taxes, discounts, blurry photos and multi-category shopping.
