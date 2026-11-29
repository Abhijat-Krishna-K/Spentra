# Spentra prototype

Mobile-friendly, local-first receipt and personal-expense tracker.

```bash
python backend/server.py                 # from repository root; terminal 1
cd frontend && npm install && npm run dev # terminal 2
```

Open the URL printed by Vite. `python -m unittest discover -s backend/tests`
checks the API, `npm run test` checks ledger and scan parsing, and
`npm run build` checks types and generates a production build. The first use
asks only for your name. Add a solo expense, or create a group and choose
participants when splitting a shared receipt. Splits must add up to the full
receipt; only your own share appears in the monthly totals.

Images are processed in the browser with Tesseract.js. Its worker and English
language data may need downloading on first use; if OCR is unavailable or
wrong, fill in or edit the receipt manually. Nothing is auto-saved from a scan,
and original images are not stored. Corrections and names are stored in this
browser's local storage, with **no account, backup or cross-device sync**.
The SQLite backend stores a second copy at `backend/data/spentra.db`, and
existing browser data is imported when the backend is initially empty. The
browser remains usable offline and retries unsynced changes. If the browser
and backend diverge, neither copy is silently replaced: the app asks which
copy to keep. Back up the SQLite file and browser data separately before
clearing either; there is no account-based sync or automatic backup.
This is still a personal prototype, not a durable financial record.

The server listens on `127.0.0.1:8787` only. Vite proxies `/api` locally;
the Android emulator can continue using `adb reverse tcp:5173 tcp:5173`.
Do not expose this API publicly: it has no authentication or multi-user
isolation. A hosted or cross-device backend requires authentication,
authorization, TLS, migrations, and a deliberate sync/conflict design.

MVP assumptions: INR currency and one category per receipt. A mixed-category
receipt, taxes/discounts and cash owed by friends require further product
decisions; no one is contacted or charged. See the draft PRD at
`../_bmad-output/planning-artifacts/prds/prd-Spentra-2026-11-27/prd.md`.
