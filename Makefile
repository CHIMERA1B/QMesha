# ═══════════════════════════════════════════════════════════════
# QMesha v1.0 — Makefile
# ═══════════════════════════════════════════════════════════════

.PHONY: help install dev test lint format typecheck clean docker-build docker-up docker-down serve

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

install: ## Install production dependencies
	pip install -e .

dev: ## Install development dependencies
	pip install -e ".[dev]"

test: ## Run test suite
	pytest --cov=qmesha --cov-report=term-missing

test-fast: ## Run tests without slow markers
	pytest -m "not slow" --cov=qmesha

lint: ## Run linter
	ruff check qmesha/ tests/

format: ## Format code
	ruff format qmesha/ tests/

typecheck: ## Run type checker
	mypy qmesha/ --ignore-missing-imports

check: lint typecheck test ## Run all checks (lint + typecheck + test)

clean: ## Clean build artifacts
	rm -rf build/ dist/ *.egg-info/ .pytest_cache/ .mypy_cache/ .ruff_cache/ htmlcov/
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true

docker-build: ## Build Docker image
	docker build -t qmesha:latest .

docker-up: ## Start all services with Docker Compose
	docker compose up -d

docker-down: ## Stop all services
	docker compose down

docker-logs: ## View Docker logs
	docker compose logs -f qmesha

serve: ## Start the MCP server locally
	python -m qmesha.mcp_servers.qmesha_platform_server

status: ## Show platform status
	python -m qmesha.cli status

research: ## Run an AutoResearch loop (usage: make research DIRECTIVE="improve X")
	python -m qmesha.cli research "$(DIRECTIVE)" --target main

council: ## Convene a council (usage: make council TOPIC="should we X")
	python -m qmesha.cli council "$(TOPIC)"
