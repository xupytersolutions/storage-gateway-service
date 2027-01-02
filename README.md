# Storage Gateway Service

Tenant-isolated file storage gateway for Xupyter applications. Provides app-scoped API keys (read/write/delete), DB-managed storage providers with limits and auto-switch, dedupe, compression/archive transforms, one-time upload URLs, public/private delivery, retention cleanup, and admin overview.

## Project

- Gateway project: `prj_storage-gateway-service-h0w5st`
- Linear project: `P-XUP-16` (Storage Gateway Service)
- Repo: https://github.com/xupytersolutions/storage-gateway-service

## Stack

- Python 3.12, FastAPI, Pydantic v2
- PostgreSQL + SQLAlchemy 2 async + asyncpg, Alembic
- S3-compatible/object storage adapters (filesystem/s3/backblaze)
- SlowAPI rate limiting, Secure security headers, structured JSON/text logging

## Setup

```sh
./scripts/setup-hooks.sh
cp .env.example .env
uv sync --all-groups
make db-migrate
make dev
```

The default local port is `8011`. `make check` runs lint, format check, strict Pyright, colint (when authenticated), and pytest.

## API (v1)

- Meta: `GET /`, `GET /health`, `GET /ready`
- Admin auth: `/api/v1/admin/bootstrap|login|logout|session`
- Admin apps and keys: `/api/v1/admin/applications...` (scopes: `files:read|files:write|files:delete`)
- Admin providers: `/api/v1/admin/providers...`
- Files (Bearer app key): `POST/GET /api/v1/files`, `POST /api/v1/files/upload-urls`, `POST /api/v1/files/download-bundle`, `GET/DELETE /api/v1/files/{id}`, `GET /api/v1/files/{id}/download` (`format=original|stored|zip`)
- Public capability upload: `PUT /api/v1/uploads/{token}` (raw body, token is authorization)
- Admin overview: `GET /api/v1/admin/overview` and `GET /api/v1/admin/overview/applications/{application_id}` (capacity plus request analytics over optional `from`/`to` UTC window)

## Conventions

- JSON success responses use `{ "data": ..., "meta": { "requestId", "correlationId", ... } }`.
- JSON errors use `{ "data": { "errors": [...] }, "status": "...", "meta": { "requestId", "correlationId" } }`.
- Binary file downloads remain raw bytes with ETag/range/compression headers.
- Request and correlation IDs are accepted/generated, echoed in headers, and propagated into logs and errors.
- Admin write routes use session-bound CSRF plus trusted-Origin validation.
- List endpoints support pagination, search/filter, and sort parameters.
- Files are tenant-isolated by application; dedupe and retention follow per-file policy.
