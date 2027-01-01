# Overview decisions

- Health transport remains in `modules/health/router.py`; database probing lives in `modules/health/service.py`.
- Production deployment uses a frozen `uv sync --frozen --no-dev` build and a separate worker service.
- CI runs lint, format check, typecheck, colint (when authenticated), tests, and build against Postgres 16.
