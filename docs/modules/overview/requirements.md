# Overview requirements

- Root metadata and health endpoints must remain unauthenticated.
- Health must not touch the database; readiness must fail with 503 when the database is unavailable.
- Probe requests log at debug level and never include secrets.
- Every response echoes request/correlation identifiers.
