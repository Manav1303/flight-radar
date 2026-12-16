# Tools and Technologies

This file separates technologies already present from technologies intended for later phases.

## 1. Current application stack

| Technology | Purpose | Status |
|---|---|---|
| Python 3.14 | Main application language | Configured in project standards and CI |
| Supabase | Hosted PostgreSQL database and API | In use |
| Supabase Python client | Database access | Listed in requirements and used by database modules |
| PostgREST | Supabase table query interface | Used through Supabase client |
| Supabase RPC | Atomic provider quota reservation | Used by quota module |
| python-dotenv | Load environment configuration | Installed and used |
| httpx | HTTP client for future or provider integrations | Dependency present; verify actual adapter usage before claiming live integration |
| pytest | Automated tests | Used |
| Git and GitHub | Source control and repository hosting | In use |
| GitHub Codespaces | Cloud development environment | In use |
| GitHub Actions | Continuous integration | CI workflow exists |
| OurAirports CSV | Global airport reference dataset | Imported into Supabase |
| Telegram Bot API | Intended notifications | Configuration placeholders exist; live delivery not verified |

## 2. Database and data sources

### Supabase

Used for persistent application data. Known tables include `flight_routes`, `scan_runs`, `provider_usage`, `fare_observations`, `airports`, and `airport_alternates`.

The `consume_provider_quota` database function is called through Supabase RPC.

### OurAirports

Official public airport dataset source:

https://davidmegginson.github.io/ourairports-data/airports.csv

The project downloaded and imported 86,551 records. The local CSV is stored under `data/raw/` and ignored by Git.

OurAirports is reference data. Its scheduled service flag is not proof that an airport currently has a bookable commercial flight.

## 3. Flight data providers

| Provider | Current project status | Notes |
|---|---|---|
| Amadeus | Credentials/configuration placeholders exist; provider is intended but live production integration is not verified | Test environment configured by default |
| Duffel | Previously registered in provider planning as disabled | Do not assume requests are being made |
| IgnAv | Evaluated during provider research | Not confirmed as an integrated application adapter |
| Other sources | Future evaluation | Must be assessed for coverage, price, quotas, terms, and booking links |

Provider support must be implemented through adapters. Agent code should not depend directly on provider-specific response formats.

## 4. Development and verification tools

1. GitHub Codespaces terminal.
2. Python virtual environment `.venv`.
3. `python -m pytest -q` for tests.
4. `python -m compileall -q app scripts tests` for compilation.
5. `git diff --check` for whitespace and patch hygiene.
6. GitHub Actions for automated CI.
7. Supabase SQL migrations for schema changes.

## 5. Environment variables

The current `.env.example` includes:

| Variable | Purpose |
|---|---|
| `APP_NAME` | Application display name |
| `APP_ENV` | Runtime environment |
| `LOG_LEVEL` | Logging verbosity |
| `TELEGRAM_BOT_TOKEN` | Telegram bot credential |
| `TELEGRAM_CHAT_ID` | Notification destination |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Private server-side database credential |
| `AMADEUS_API_KEY` | Amadeus credential |
| `AMADEUS_API_SECRET` | Amadeus secret |
| `AMADEUS_ENV` | Amadeus environment, currently defaulted to test |

Never paste real values into documentation, GitHub commits, issue comments, or logs. The service role key must remain private.

## 6. Not selected or not yet verified

Do not document these as current dependencies unless they are actually introduced and tested:

1. Redis or another distributed cache.
2. Celery, Dramatiq, or another task queue.
3. A dedicated scheduler such as APScheduler.
4. LangChain, LangGraph, CrewAI, or AutoGen.
5. A paid LLM provider.
6. A production hosting platform beyond the current Codespaces and Supabase development setup.

The multi agent design does not require a framework for LLM agents. The current orchestration framework is implemented in Python.
