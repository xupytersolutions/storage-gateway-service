.PHONY: install dev build lint format format-check typecheck test colint check db-migrate db-revision db-rollback

install:
	uv sync --all-groups

dev:
	uv run uvicorn app.main:app --reload --host $${HOST:-0.0.0.0} --port $${PORT:-8011} --app-dir src

build:
	uv build

lint:
	uv run ruff check src tests

format:
	uv run ruff format src tests

format-check:
	uv run ruff format --check src tests

typecheck:
	uv run pyright

test:
	uv run pytest

colint:
	@if npx --yes --package=@xupytersolutions/colint@1.2.0 colint --version >/dev/null 2>&1; then \
		npx --yes @xupytersolutions/colint@1.2.0 check --scope all --format text; \
	else \
		echo 'WARN: colint skipped (grant repo read access to @xupytersolutions/colint package for GITHUB_TOKEN)'; \
	fi

check: lint format-check typecheck colint test

db-migrate:
	uv run alembic upgrade head

db-revision:
	uv run alembic revision --autogenerate -m "$(m)"

db-rollback:
	uv run alembic downgrade -1
