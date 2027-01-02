# Overview module

- `GET /`: service metadata, version, environment, and API prefix.
- `GET /api/v1/health`: process liveness only; no database access.
- `GET /api/v1/ready`: database readiness probe with timeout and 200/503 status.
- All responses use the shared envelope with `requestId` and `correlationId`.
- Repository root metadata lives in `pyproject.toml`; deployment templates in `Dockerfile` and `compose.prod.yml`.

## Admin analytics
- `GET /api/v1/admin/overview`: capacity totals plus core request metrics in `totals`, provider capacity, and request-sorted application rows with capacity and request metrics. Optional `from`/`to` ISO-8601 UTC window (defaults to last 24 hours), plus `skip`/`limit`.
- `GET /api/v1/admin/overview/applications/{application_id}`: per-application request totals and capacity details for the same optional `from`/`to` window; returns standard 404 when missing.
- Responses include top-level `service` (`storage-gateway-service`) and `period` (`from`, `to`).
