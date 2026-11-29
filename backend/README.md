# Local Spentra API

`python backend/server.py` starts the development API on
`127.0.0.1:8787`. It uses only the Python standard library and stores an
atomic, versioned copy of the ledger at `backend/data/spentra.db` (ignored
by Git). `SPENTRA_DB` overrides the path for testing. `GET /api/state`
returns the current `{revision, state}`; `PUT /api/state` accepts
`{revision, state}` and rejects stale revisions with HTTP 409 or invalid
allocations with HTTP 400. `GET /api/health` is a readiness check.

No raw images are received. This is single-owner, unauthenticated and
loopback-only. Do not bind the server to a network interface or deploy it
publicly; a production backend would need authentication, access control,
TLS and a deliberate migration/backup policy.
