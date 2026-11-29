# Spentra

Spentra is a personal receipt and expense tracker. A local-first React/Vite
frontend lives in `frontend/`; a loopback-only Python/SQLite API lives in
`backend/`. Neither component requires an API key.

## Run locally

Open two terminals from the repository root:

```bash
python backend/server.py
```

```bash
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173/`. The Vite dev server proxies `/api` to
`http://127.0.0.1:8787/`. For the Android emulator, forward the frontend
port with `adb -s emulator-5554 reverse tcp:5173 tcp:5173` and open the same
URL in its browser. The backend is intentionally unavailable from other
devices without this development proxy.

Run checks with `python -m unittest discover -s backend/tests`,
`cd frontend && npm test`, and `cd frontend && npm run build`.
See `frontend/README.md` for data/backup limitations and privacy notes.
