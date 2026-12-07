SHELL := /bin/sh

ifeq ($(OS),Windows_NT)
VENV_PY := .venv/Scripts/python.exe
else
VENV_PY := .venv/bin/python
endif

PYTHON ?= python
COMPOSE ?= docker compose

.PHONY: setup up down logs migrate seed demo run test eval report approval clean db-reset

setup:
	@if command -v uv >/dev/null 2>&1; then \
		uv sync --extra dev; \
	elif $(PYTHON) -m uv --version >/dev/null 2>&1; then \
		$(PYTHON) -m uv sync --extra dev; \
	else \
		$(PYTHON) -m venv .venv && $(VENV_PY) -m pip install -e ".[dev]"; \
	fi

up:
	$(COMPOSE) up -d --wait db

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f db

migrate: setup
	$(VENV_PY) -m app.cli db upgrade

seed: setup
	$(VENV_PY) -m app.cli seed

demo: setup up
	$(VENV_PY) -m app.cli demo

run: setup up seed
	@if [ -z "$(INBOX)" ]; then echo "Usage: make run INBOX=path/to/tickets.jsonl"; exit 1; fi
	$(VENV_PY) -m app.cli run --inbox "$(INBOX)"

test: setup
ifeq ($(CI),true)
	$(VENV_PY) -m pytest
else
	$(MAKE) up
	$(VENV_PY) -m pytest
endif

eval: setup up seed
	$(VENV_PY) -m app.cli eval --runs $(or $(RUNS),5)

report: setup
	$(VENV_PY) -m app.cli report $(ARGS)

approval: setup
	$(VENV_PY) -m app.cli approval $(ARGS)

clean:
	rm -rf .pytest_cache .ruff_cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true

db-reset:
	$(COMPOSE) down -v
