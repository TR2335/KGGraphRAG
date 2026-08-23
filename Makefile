# 本草通 2.0（tcm-kg）常用任务（GNU make；Windows 用 scripts/tasks.ps1 同名目标）
# 质量门禁：make check（ruff + mypy strict + pytest 全绿，B4 验收 / M1 门禁）

.PHONY: up up-observability down logs neo4j-shell init-db check lint fmt typecheck test sync schema-export

up:
	docker compose up -d

up-observability:
	docker compose --profile observability up -d

down:
	docker compose down

logs:
	docker compose logs -f neo4j

neo4j-shell:
	docker exec -it tcm-kg-neo4j cypher-shell -u neo4j -p $${NEO4J_PASSWORD:-tcmkg-dev-password}

init-db:
	docker exec -i tcm-kg-neo4j cypher-shell -u neo4j -p $${NEO4J_PASSWORD:-tcmkg-dev-password} < scripts/init_constraints.cypher

check: lint typecheck test

lint:
	cd backend && uv run ruff check src tests scripts
	cd backend && uv run ruff format --check src tests scripts

fmt:
	cd backend && uv run ruff format src tests scripts
	cd backend && uv run ruff check --fix src tests scripts

typecheck:
	cd backend && uv run mypy src tests scripts

test:
	cd backend && uv run pytest

sync:
	cd backend && uv sync

schema-export:
	cd backend && uv run python scripts/export_ontology_schema.py
