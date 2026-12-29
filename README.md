# Storage Gateway Service

Tenant-isolated file storage gateway for Xupyter applications. Provides app-scoped API keys (read/write/delete), DB-managed storage providers with limits and auto-switch, dedupe, public/private delivery, retention cleanup, and admin overview.

## Project

- Gateway project: `prj_storage-gateway-service-h0w5st`
- Linear project: `P-XUP-16` (Storage Gateway Service)
- Linear task: `XUP-147`
- Repo: https://github.com/xupytersolutions/storage-gateway-service

## Stack

- Python 3.12, FastAPI, Pydantic v2
- PostgreSQL + SQLAlchemy 2 async + asyncpg, Alembic
- S3-compatible/object storage adapters (filesystem/s3/backblaze)

## Setup

```sh
cp .env.example .env
uv sync --all-groups
make db-migrate
make dev
```

## API (v1)

- `GET /health`, `GET /ready`
- Admin: `/api/v1/admin/bootstrap|login|logout|session`
- Admin apps/keys: `/api/v1/admin/applications...` (scopes: `files:read|files:write|files:delete`)
- Admin providers: `/api/v1/admin/providers...`
- Files (Bearer app key): `POST/GET /api/v1/files`, `GET/DELETE /api/v1/files/{id}`, `GET /api/v1/files/{id}/download`
- Admin overview: `GET /api/v1/admin/overview`

## Notes

- Files are tenant-isolated by application.
- Private files require `files:read`; public files expose stable URL and anonymous byte download only.
- Dedupe: per-app SHA-256 with `on_duplicate=allow|reuse|reject`.
- Retention: `keep|expires_at|idle` + cleanup worker (`storage-gateway-worker`).
