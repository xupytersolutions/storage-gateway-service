# Architecture

FastAPI service with layered modules: router -> service -> repository/adapter.

- `app/api/router.py`: mounts module routers under `/api/v1`.
- `app/core`: config, errors/registry, logging, security, crypto.
- `app/db`: SQLAlchemy async models/session and Alembic migrations.
- `app/modules`: auth, applications(api keys), providers, files, overview, health.
- `app/shared`: ids/time/envelope helpers.

Storage: DB-managed providers (filesystem/s3/backblaze) selected by priority + limits + health; secrets encrypted at rest. Files stored via provider adapters; metadata in Postgres.
