.PHONY: install up down test lint format demo

install:
	poetry install

up:
	docker compose up -d --build --wait

down:
	docker compose down -v

test:
	docker compose up -d --wait postgres redis
	poetry run pytest

lint:
	poetry run ruff check .
	poetry run ruff format --check .

format:
	poetry run ruff check --fix .
	poetry run ruff format .

demo: down up
	poetry run python -m demo.incident
