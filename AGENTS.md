# Agent Instructions

- Gateway project: `prj_storage-gateway-service-h0w5st`
- Linear project: `P-XUP-16` (Storage Gateway Service, team XUP)
- Active task: `XUP-147` Build Storage Gateway Service (v1)
- Repo: `xupytersolutions/storage-gateway-service` (main)

## Rules
- Follow Xupyter KB conventions (`_base`, `backend-coding`, `task-management`, `git-workflow`).
- No secrets in code. Use `.env` / DB-managed encrypted provider secrets.
- Run `make check` before finishing changes.

## Layout
- `src/app` FastAPI app (`api`, `core`, `db`, `modules`, `shared`)
- `migrations` Alembic
- `tests` unit/integration (real Postgres for integration)
- `docs` module docs
- `api-collection` Bruno
