# Flight Radar

**Flight Radar** is an open-source, low-cost, **multi-agent international flight deal monitoring and intelligence platform**. It searches return economy fares, preserves timestamped fare observations, validates itinerary structure, evaluates deals against configurable thresholds and price history, checks connection practicality, and delivers deduplicated Telegram alerts.

---

## Multi-Agent Runtime Architecture

Flight Radar uses **one `Orchestrator` coordinating eight specialist agents** communicating via shared `AgentContext` state and an `EventBus`:

```mermaid
flowchart LR
    O[Orchestrator] --> A1[1. Airport Agent]
    A1 --> A2[2. Route Agent]
    A2 --> A3[3. Fare Agent]
    A3 --> A4[4. Validation Agent]
    A4 --> A5[5. Deal Agent]
    A5 --> A6[6. Transit Agent]
    A6 --> A7[7. Alert Agent]
    A7 --> A8[8. Quality Agent]
```

| Component | Responsibility |
|---|---|
| **Orchestrator** | Sequential execution, shared `AgentContext`, `EventBus` lifecycle events, fail-fast error handling |
| **1. Airport Agent** | Resolves IATA/ICAO/IDs across 86,551 OurAirports records; discovers eligible nearby airports via Haversine |
| **2. Route Agent** | Expands monitored routes + approved/nearby alternates into deduplicated, budget-bounded `RoutePairTask`s |
| **3. Fare Agent** | Reserves atomic provider quota in Supabase (`consume_provider_quota`), queries adapters, and appends `fare_observations` |
| **4. Validation Agent** | Verifies positive prices, ISO currencies, UTC timestamps, segment continuity, and booking URL integrity |
| **5. Deal Agent** | Converts currencies using timestamped FX (`api.frankfurter.dev`), scores deals vs. thresholds & historical baselines |
| **6. Transit Agent** | Analyzes layover durations, overnight stops, airport changes, and self-transfer risks |
| **7. Alert Agent** | Formats Telegram messages, enforces 24h cooldown deduplication in `alert_notifications`, and respects dry-run defaults |
| **8. Quality Agent** | Cross-cutting `EventBus` monitor tracking timings, provider errors, freshness, and quota utilization |

---

## Key Features

- **Multi-Provider Adapter Boundary:** Isolated adapters for **IgnAv**, **Duffel**, and **Amadeus** (`live_enabled=False` and `dry_run=True` by default).
- **Worldwide Airport Catalogue:** 86,551 OurAirports records in Supabase with live worldwide autocomplete (`GET /api/airports?q=...`).
- **Interactive Agentic Terminal Dashboard:** Real-time web UI (`python -m app.dashboard_server`) with From/To/Budget search form, animated 9-node agent entanglement map, Score Ladder, INR trajectory curve, and live `EventBus` log tail.
- **24/7 Cloud & Scheduled Automation:** Hourly GitHub Actions workflow (`.github/workflows/scheduled_scan.yml`) plus `Dockerfile`, `render.yaml`, and `Procfile` for Render/Railway deployment.
- **Strict Safety & Data Integrity:** Append-only fare history, atomic quota reservation before live requests, Row-Level Security on all Supabase tables, and 125 automated unit/integration tests.

---

## Quickstart

### 1. Clone & Install
```bash
git clone https://github.com/Manav1303/flight-radar.git
cd flight-radar
python -m venv .venv
# Windows: .venv\Scripts\activate | macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### 2. Run Automated Tests (No API Keys Required)
```bash
pip install pytest
python -m pytest -q
```

### 3. Run Locally
```bash
# Safe dry-run scan (zero provider quota consumed)
python -m app.worker --mode dry

# Launch the interactive Agentic Terminal Dashboard (http://127.0.0.1:8080)
python -m app.dashboard_server
```

---

## Project Documentation

- [Project Overview & Agent Contracts](PROJECT_OVERVIEW.md)
- [Engineering Rules](AGENTS.md)
- [System Architecture](flight-radar-docs/ARCHITECTURE.md)
- [Implementation Roadmap](flight-radar-docs/IMPLEMENTATION_STEPS.md)
- [Database & Migrations](flight-radar-docs/DATABASE_AND_DATA.md)

---

## Contributing

Contributions are welcome! Whether you want to add new provider adapters, improve transit/deal scoring, expand test coverage, or enhance the dashboard:

1. **Fork** the repository and create a feature branch (`git checkout -b feat/your-feature`).
2. Follow the engineering & safety standards in [AGENTS.md](AGENTS.md):
   - Use Python type hints and small, testable functions.
   - Keep `dry_run=True` and live provider/alert calls disabled by default.
   - Never commit `.env`, API keys, or real credentials.
   - Never fabricate booking URLs or hardcode exchange rates.
3. Run verification before opening a PR:
   ```bash
   python -m compileall -q app scripts tests
   python -m pytest -q
   git diff --check
   ```
4. Open a **Pull Request** against `main` describing your changes and test results.
