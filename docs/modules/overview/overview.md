# Overview module

- `GET /`: service metadata, version, environment, and API prefix.
- `GET /api/v1/health`: process liveness only; no database access.
- `GET /api/v1/ready`: database readiness probe with timeout and 200/503 status.
- All responses use the shared envelope with `requestId` and `correlationId`.
- Repository root metadata lives in `pyproject.toml`; deployment templates in `Dockerfile` and `compose.prod.yml`.
