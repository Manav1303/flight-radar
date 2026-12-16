# Project Structure

This is the known logical structure of the project. It is not guaranteed to list every file in the current local workspace. Confirm the actual tree with `find . -maxdepth 4 -type f` before large refactors.

```text
flight-radar/
|
|-- .github/
|   `-- workflows/
|       `-- ci.yml
|
|-- app/
|   |-- agents/
|   |   |-- __init__.py
|   |   |-- base.py
|   |   |-- events.py
|   |   |-- registry.py
|   |   |-- orchestrator.py
|   |   `-- airport_agent.py
|   |
|   |-- database/
|   |   |-- client.py
|   |   |-- health_check.py
|   |   |-- quota.py
|   |   |-- routes.py
|   |   `-- airport_repository.py
|   |
|   |-- services/
|   |   |-- scan_engine.py
|   |   |-- date_planner.py
|   |   |-- airport_catalog_importer.py
|   |   |-- airport_classification.py
|   |   `-- airport_geo.py
|   |
|   |-- config.py
|   `-- main.py
|
|-- data/
|   `-- raw/
|       `-- ourairports_airports.csv   [ignored by Git]
|
|-- scripts/
|   `-- import_airports.py
|
|-- supabase/
|   `-- migrations/
|       |-- 202612160001_...sql
|       `-- 202612160002_global_airport_catalog.sql
|
|-- tests/
|   |-- test_agent_framework.py
|   |-- test_airport_agent.py
|   |-- test_airport_repository.py
|   |-- test_airport_geo.py
|   `-- test_airport_catalog_importer.py
|
|-- .env                         [local secret file, never commit]
|-- .env.example
|-- .gitignore
|-- AGENTS.md
|-- DECISIONS.md
|-- MEMORY.md
|-- WORKFLOWS.md
|-- standards.config
|-- requirements.txt
`-- README.md
```

## Directory responsibilities

### `app/agents/`

Runtime agent classes and the orchestration framework. Keep agent responsibilities narrow.

### `app/database/`

Supabase client, database operations, quota reservation, and repositories.

### `app/services/`

Reusable deterministic business logic. Services should be testable without live paid API calls.

### `app/providers/`

Target location for provider adapters, provider registry, and provider manager. Verify the current local tree before relying on exact filenames.

### `scripts/`

Manual operational scripts such as reference data import.

### `supabase/migrations/`

Versioned database schema changes. Do not rewrite migrations that have already been applied.

### `tests/`

Automated unit and integration tests. Tests must not send live Telegram alerts or require paid provider API calls.

### `.github/workflows/`

CI automation for pushes and pull requests.

## Commands to inspect the real workspace

```bash
pwd
git branch --show-current
git status --short
find . -maxdepth 4 -type f \
  -not -path './.git/*' \
  -not -path './.venv/*' \
  -not -path './__pycache__/*' | sort
```
