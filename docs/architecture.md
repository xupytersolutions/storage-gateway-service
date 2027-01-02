# Architecture

FastAPI service with layered modules: router -> service -> repository/adapter.

- `app/api/router.py`: mounts admin/auth, applications, providers, files, uploads, and overview routers under `/api/v1`.
- `app/config/settings.py`: environment-driven settings (with `core/config.py` compatibility shim).
- `app/core`: errors/registry, structured logging with request/correlation/user/tenant context, middleware, CSRF, rate limiting, security headers, crypto/security helpers.
- `app/db`: SQLAlchemy async models/session and Alembic migrations.
- `app/modules`:
  - `auth`: admin bootstrap/login/session/logout and session-bound CSRF.
  - `applications`: tenant applications and scoped API keys.
  - `providers`: DB-managed storage providers, encrypted secrets, health checks.
  - `files`: upload, transform, delivery, download, upload capabilities, cleanup, and provider adapters.
  - `overview`: admin aggregate capacity and request analytics (overview and per-application).
  - `health`: process liveness and database readiness service/router split.
- `app/shared`: IDs, time, pagination, API envelope helpers.
- `app/worker.py`: retention and upload-capability cleanup loop.

Storage: DB-managed providers (filesystem/s3/backblaze) selected by priority + limits + health; secrets encrypted at rest. Files stored via provider adapters; metadata in Postgres.
