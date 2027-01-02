# Overview decisions

- Health transport remains in `modules/health/router.py`; database probing lives in `modules/health/service.py`.
- Production deployment uses a frozen `uv sync --frozen --no-dev` build and a separate worker service.
- CI runs lint, format check, typecheck, colint (when authenticated), tests, and build against Postgres 16.

- Request capture uses middleware writing `api_request_logs` in a separate async session after each non-probe response; exceptions record status 500 before re-raising.
- Analytics use PostgreSQL `percentile_cont` for p95 with a portable fallback for non-PostgreSQL sessions.
- Request capture ignores health, root, docs, redoc, and OpenAPI paths to avoid probe noise.
