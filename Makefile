# Trazo developer entry points. Requires: docker compose v2, uv, node 20 + npm.

COMPOSE := docker compose --project-name trazo --env-file deploy/.env -f deploy/docker-compose.yml
PROD_COMPOSE := docker compose --env-file deploy/.env.production -f deploy/docker-compose.prod.yml
PHASE ?= 0
AGENT ?= research-assistant

.PHONY: up down nuke seed dev-server dev-dash test test-int lint fmt smoke demo gen-api-types benchmark \
	prod-init prod-up prod-down prod-logs prod-ps prod-backup

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

nuke:
	$(COMPOSE) down --volumes --remove-orphans

seed:
	bash scripts/seed.sh

dev-server:
	cd control-plane && uv run python -m trazo_server

dev-dash:
	cd dashboard && npm run dev

test:
	cd sdk && uv run pytest
	cd control-plane && uv run pytest

test-int:
	# Same suite as 'test': the integration tests self-skip without live
	# Postgres/Redis and execute for real once 'make up' has provided them.
	# Run `make up` first.
	cd sdk && uv run pytest
	cd control-plane && uv run pytest

lint:
	uvx ruff check .
	uvx ruff format --check .
	cd sdk && uv run mypy
	cd control-plane && uv run mypy
	cd dashboard && npm run lint && npm run format

fmt:
	uvx ruff format .
	cd dashboard && npx prettier --write .

smoke:
	bash scripts/smoke/phase$(PHASE).sh

demo:
	# Start the stack and trace one run: AGENT=research-assistant (default,
	# LangGraph) or AGENT=content-pipeline (CrewAI). Open the dashboard at
	# http://localhost:5173 first to watch it arrive.
	$(COMPOSE) up -d --build
	case "$(AGENT)" in \
		research-assistant) EXTRA=langgraph ;; \
		content-pipeline) EXTRA=crewai ;; \
		*) echo "unknown AGENT=$(AGENT) (expected research-assistant or content-pipeline)" >&2; exit 1 ;; \
	esac; \
	uv run --project sdk --extra "$$EXTRA" --extra demos \
		python demos/$(AGENT)/run.py --endpoint http://localhost:8420

benchmark:
	# Offline; see benchmark/README.md for what the numbers mean.
	uv run --project sdk python benchmark/detection/runner.py
	uv run --project sdk python benchmark/fidelity/run_harness.py

gen-api-types:
	cd control-plane && uv run python ../scripts/export_openapi_schema.py
	cd dashboard && npm run gen-api-types

# --- production (deploy/README.md) ---

prod-init:
	# Usage: make prod-init DOMAIN=trazo.example.com EMAIL=ops@example.com
	python3 scripts/prod/init_env.py --domain "$(DOMAIN)" --email "$(EMAIL)"

prod-up:
	$(PROD_COMPOSE) up -d --build

prod-down:
	$(PROD_COMPOSE) down

prod-logs:
	$(PROD_COMPOSE) logs -f --tail=200

prod-ps:
	$(PROD_COMPOSE) ps

prod-backup:
	bash scripts/prod/backup.sh
