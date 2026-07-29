.DEFAULT_GOAL := help
.PHONY: help dev up down test test-core lint fmt typecheck check migrate

help:  ## Список целей
	@grep -E '^[a-z-]+:.*?##' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n",$$1,$$2}'

up:  ## Поднять Postgres и Redis
	docker compose up -d --wait

down:  ## Остановить инфраструктуру
	docker compose down

dev: up migrate  ## Полное локальное окружение
	uv run uvicorn tyin.api.app:app --reload --port 8000

migrate:  ## Применить миграции
	uv run alembic upgrade head

test:  ## Все тесты
	uv run pytest

test-core:  ## Только ядро расчётов — без Postgres, без сети, без API-ключей
	uv run pytest tests/test_core.py -v

lint:  ## Линтер
	uv run ruff check src tests

fmt:  ## Форматирование
	uv run ruff format src tests
	uv run ruff check --fix src tests

typecheck:  ## Проверка типов
	uv run mypy src

check: lint typecheck test  ## Всё, что проверяет CI
