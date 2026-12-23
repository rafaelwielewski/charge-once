.PHONY: install down test lint format

install:
	poetry install

down:
	docker compose down -v

test:
	docker compose up -d --wait postgres
	poetry run pytest

lint:
	poetry run ruff check .
	poetry run ruff format --check .

format:
	poetry run ruff check --fix .
	poetry run ruff format .
