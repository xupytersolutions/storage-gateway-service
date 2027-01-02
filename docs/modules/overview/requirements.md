# Overview requirements

- Root metadata and health endpoints must remain unauthenticated.
- Health must not touch the database; readiness must fail with 503 when the database is unavailable.
- Probe requests log at debug level and never include secrets.
- Every response echoes request/correlation identifiers.

- Overview endpoints require admin session authentication; application detail returns 404 for unknown applications.
- `from`/`to` are optional ISO-8601 UTC timestamps; the default period is `to=now`, `from=to-24h`; invalid ranges return 422.
- Request metrics count `api_request_logs` in the inclusive period: requests, server errors (>=500), rate limited (429), error rate, average latency, and p95 latency (null with no requests).
- Every non-probe HTTP request is logged with method, path, status, latency, request id, and application id when present; logging failures never fail requests.
- Existing overview capacity fields and response envelope stay backward-compatible; application rows always include all applications sorted by requests desc then name.
