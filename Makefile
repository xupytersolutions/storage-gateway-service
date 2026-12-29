.PHONY: dev test lint typecheck fmt check build db-migrate db-revision db-rollback

dev:
	uv run uvicorn app.main:app --reload --host $${HOST:-0.0.0.0} --port $${PORT:-8011}

test:
	uv run pytest -q

lint:
	uv run ruff check src tests

typecheck:
	uv run pyright

fmt:
	uv run ruff format src tests
	uv run ruff check --fix src tests

check: lint typecheck test

build:
	uv run python -m compileall src

db-migrate:
	uv run alembic upgrade head

db-revision:
	uv run alembic revision --autogenerate -m "$(m)"

db-rollback:
	uv run alembic downgrade -1
