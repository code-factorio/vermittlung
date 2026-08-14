.PHONY: check test lint format format-check typecheck

check: lint format-check typecheck test

test:
	uv run pytest

lint:
	uv run ruff check src tests

format:
	uv run ruff format src tests

format-check:
	uv run ruff format --check src tests

typecheck:
	uvx --from mypy==2.3.0 --with-editable . mypy
