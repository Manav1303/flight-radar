# Flight Radar — Project Overview, Architecture & Agent Team Guide

> **Project Title:** Flight Radar
> **Purpose:** A low-cost, multi-agent international flight deal monitoring and intelligence platform that searches return economy fares, preserves timestamped observations, validates itinerary structure, evaluates opportunities, checks transit practicality, and delivers qualified alerts.

---

## 1. Languages, Dependencies & Tools Used

| Category | Technology / Tool | Role in Flight Radar |
|---|---|---|
| **Language** | Python (`3.12` local `.venv`; `3.14` CI target in `.github/workflows/ci.yml` & `standards.config`) | Core application, agents, services, scripts, and tests |
| **Database** | Supabase (hosted PostgreSQL + PostgREST + PL/pgSQL RPC) | Persistent storage (`flight_routes`, `scan_runs`, `provider_usage`, `fare_observations`, `airports`, `airport_alternates`) and atomic quota reservation (`consume_provider_quota`) |
| **Database SDK** | `supabase>=2,<3` | Python client for Supabase tables and RPC calls |
| **HTTP Client** | `httpx>=0.28,<1` | Isolated provider HTTP adapters (with timeouts, retries, and `MockTransport` testing) |
| **Configuration** | `python-dotenv>=1.1,<2` | Environment variable loading from `.env` (`.env.example` template tracked; `.env` ignored) |
| **Testing** | `pytest` (`9.2.0` in `.venv`) | Automated unit, repository, provider, agent, and orchestrator tests |
| **Airport Dataset** | OurAirports CSV (`airports.csv`) | Global airport master catalogue (86,551 records schema) |
| **CI / Version Control** | Git, GitHub, GitHub Actions | Source control and automated compile + pytest verification on `main` |
| **Notification Channel (Planned Phase 10)** | Telegram Bot API | Dry-run-first deal alert delivery |
| **Flight Providers (Integrating in Phase 5+)** | Amadeus API (primary candidate), Duffel (disabled), IgnAv (researched) | External fare sources accessed strictly behind isolated adapters |

---

## 2. How the Runtime Agent Team Works Together

Flight Radar runs as **one Orchestrator coordinating eight specialist agents** (nine runtime components total). Engineering roles (Design, Architecture, Development, QA, Deployment) remain separate from runtime agents.

### Team Communication Architecture
1. **Shared Memory (`AgentContext`):** Each scan creates an `AgentContext(scan_id, data, metadata)`. When an agent returns `AgentResult(status=SUCCESS)`, `Orchestrator` writes its structured output into `context.data[agent.name]` so downstream agents consume verified upstream results without redundant database or API calls.
2. **Event-Driven Messaging (`EventBus` + `AgentEvent`):** Agents publish structured lifecycle and domain events (`agent.started`, `airport.resolved`, `airport.nearby_discovered`, `route.loaded`, `route.expanded`, `route.budget_trimmed`, `agent.completed`, `agent.failed`). Subscribers (including `QualityAgent` and telemetry loggers) react to events without coupling agents directly together.
3. **Fail-Safe Sequential Control (`Orchestrator`):** Executes a configured sequence of registered agents (`AgentRegistry`) and stops immediately if any required stage fails or raises an exception—never silently converting a failure into success.
4. **How the Team Improves Day by Day:**
   - **Append-Only Price Memory (`fare_observations`):** Every valid fare observation is stored with its UTC timestamp and original currency rather than overwritten, building route-level historical baselines so `DealAgent` distinguishes true drops from normal price noise.
   - **Quota & Cost Telemetry (`provider_usage`):** Every provider call is metered atomically before execution (`consume_provider_quota`), letting `RouteAgent` and `FareAgent` prioritize primary routes and high-yield alternates inside budget.
   - **Quality Feedback Loop (`QualityAgent`):** Monitors `EventBus` outcomes, provider errors/latencies, incomplete payloads, and quota burn so operators and scheduling logic continuously refine route caps, alternate approvals (`airport_alternates` `pending` -> `approved`/`rejected`), and provider selection.
   - **Deterministic First, AI Only Where Valuable:** Predictable work (geo math, date pairs, quota checks, normalization, validation, thresholds) runs in deterministic Python; LLM reasoning is reserved for future tasks where natural-language trade-off explanation or anomaly synthesis adds measurable value.

### Agent Responsibilities & Team Contracts

| Runtime Component | Status | Consumes (`AgentContext` / Repo) | Produces (`context.data[name]`) | Events Emitted |
|---|---|---|---|---|
| **Orchestrator** (`app/agents/orchestrator.py`) | Implemented | `AgentContext`, ordered agent names, `AgentRegistry` | Populates `context.data[agent_name]`, returns `list[AgentResult]` | `agent.started`, `agent.completed`, `agent.failed` |
| **1. Airport Agent** (`app/agents/airport_agent.py`) | Implemented (Phase 3) | `airport_request` (`lookup` or `nearby`), `AirportRepository` | `airport` / `primary_airport`, `candidates` (eligible), `excluded_candidates`, `approved_alternates` | `airport.resolved`, `airport.nearby_discovered`, `airport.failed` |
| **2. Route Agent** (`app/agents/route_agent.py`) | Implemented (Phase 4) | `route_request` + `RouteRepository` + upstream `context.data["airport"]` | Bounded deduplicated `tasks` (`RoutePairTask`), query estimate `summary`, `excluded` audit trail | `route.loaded`, `route.expanded`, `route.budget_trimmed`, `route.failed` |
| **3. Fare Agent** (`app/agents/fare_agent.py`) | Implemented (Phase 6) | `fare_request` + `context.data["route"]["tasks"]`, `ProviderManager`, `FareObservationRepository` | `dry_run`, bounded search stats, deduplicated `offers`, `observations_persisted`, `errors` | `fare.planned`, `fare.searched`, `fare.observed`, `fare.partial_failure`, `fare.failed` |
| **4. Validation Agent** (`app/agents/validation_agent.py`) | Implemented (Phase 7) | `validation_request.offers` or upstream `context.data["fare"]["offers"]` | `valid_offers`, `rejected_offers` (with structured issue codes), `summary`, `dry_run` | `validation.completed`, `validation.rejected`, `validation.failed` |
| **5. Deal Agent** (`app/agents/deal_agent.py`) | Implemented (Phase 8) | `deal_request.offers` or upstream `context.data["validation"]["valid_offers"]` + `FareObservationRepository` + FX quotes | `evaluated_offers`, `qualified_deals`, `summary`, `errors`, `dry_run` | `deal.evaluated`, `deal.qualified`, `deal.failed` |
| **6. Transit Agent** (`app/agents/transit_agent.py`) | Implemented (Phase 9) | `transit_request.offers` or upstream `context.data["deal"]["qualified_deals"]` | `assessed_deals`, `feasible_deals`, `flagged_deals`, `adjusted_deal_score`, `summary` | `transit.assessed`, `transit.risk_flagged`, `transit.failed` |
| **7. Alert Agent** (`app/agents/alert_agent.py`) | Implemented (Phase 10) | `alert_request.deals` or upstream `transit.feasible_deals` + `AlertRepository` + `TelegramClient` | `alerts`, `skipped_duplicates`, `summary`, `dry_run` | `alert.formatted`, `alert.dry_run`, `alert.sent`, `alert.skipped`, `alert.failed` |
| **8. Quality Agent** (`app/agents/quality_agent.py`) | Implemented (Phase 11) | Subscribes to `EventBus` via `ScanEventTracker` + all stage outputs + `get_quota_usage()` | `overall_status`, `agent_outcomes`, `provider_health`, `data_quality`, `quota_status`, actionable `findings` | `quality.reported`, `quality.warning`, `quality.failed` |

---

## 3. What Has Been Built Till Now

| Phase | Scope | Implemented Modules & Tests |
|---|---|---|
| **Phase 0: Foundation** | Config, Supabase client, initial schema, quota RPC, dry scan, date planner, CI | `app/config.py`, `app/main.py`, `app/database/client.py`, `app/database/health_check.py`, `app/database/quota.py`, `app/services/scan_engine.py`, `app/services/date_planner.py`, `app/provider_manager.py`, `supabase/migrations/202612140001_initial_schema.sql`, `.github/workflows/ci.yml`, `tests/test_date_planner.py`, `tests/test_provider_manager.py` |
| **Phase 1: Agent Framework** | Base classes, registry, event bus, sequential orchestrator | `app/agents/base.py`, `app/agents/registry.py`, `app/agents/events.py`, `app/agents/orchestrator.py`, `tests/test_agent_framework.py` |
| **Phase 2: Global Airport Catalogue** | Worldwide OurAirports schema (`airports`, `airport_alternates`) and validated batch CSV importer | `supabase/migrations/202612160001_airport_catalog.sql`, `supabase/migrations/202612160002_global_airport_catalog.sql`, `app/services/airport_catalog_importer.py`, `scripts/import_airports.py`, `tests/test_airport_catalog_importer.py` |
| **Phase 3: Airport Agent** | Haversine + antimeridian bounding boxes, commercial/IATA classification, paginated read-only repository, lookup & nearby discovery agent | `app/services/airport_geo.py`, `app/services/airport_classification.py`, `app/database/airport_repository.py`, `app/agents/airport_agent.py`, `tests/test_airport_geo.py`, `tests/test_airport_classification.py`, `tests/test_airport_repository.py`, `tests/test_airport_agent.py` |
| **Phase 4: Route Agent** | Injectable `RouteRepository`, route normalization, alternate expansion, country/continent/exclusion filters, cross-route deduplication, query estimation & budget bounds, `Airport -> Route` chaining | `app/database/routes.py`, `app/services/route_planner.py`, `app/agents/route_agent.py`, `tests/test_route_planner.py`, `tests/test_route_agent.py` |
| **Phase 5: Provider Adapter Foundation** | Implemented & verified — Normalized fare/itinerary schema (`NormalizedFareOffer`, `ItinerarySegment`), `BaseProviderAdapter`, `AmadeusAdapter` (OAuth2, timeouts, retries, 429 handling, mocked HTTP tests), and quota-guarded `ProviderManager` (live calls disabled by default) | `app/providers/schemas.py`, `app/providers/base.py`, `app/providers/amadeus.py`, `app/provider_manager.py`, `tests/test_provider_adapter_amadeus.py`, `tests/test_provider_manager.py` |
| **Phase 6: Fare Agent & Persistence** | Implemented & verified — Search task expansion & bounding (`fare_search.py`), append-only `FareObservationRepository`, `FareAgent` (dry-run default, partial-outage reporting, itinerary dedup, 3-agent Orchestrator chain) | `app/database/fare_observations.py`, `app/services/fare_search.py`, `app/agents/fare_agent.py`, `tests/test_fare_observations.py`, `tests/test_fare_agent.py` |
| **Phase 7: Validation Agent** | Implemented & verified — Price, currency, UTC timestamp, segment continuity, stop counts, booking URL integrity (`None` vs valid HTTP/HTTPS), verification separation, provider fixtures, and 4-agent chain | `app/services/fare_validation.py`, `app/agents/validation_agent.py`, `tests/test_fare_validation.py`, `tests/test_validation_agent.py` |
| **Phase 8: Deal Agent** | Implemented & verified — Timestamped FX conversion (`currency.py`), INR 40k/45k configurable thresholds, historical comparison, explainable scoring, opportunity dedup, validation guard, and 5-agent chain | `app/services/currency.py`, `app/services/deal_scoring.py`, `app/agents/deal_agent.py`, `tests/test_deal_scoring.py`, `tests/test_deal_agent.py` |
| **Phase 9: Transit Agent** | Implemented & verified — Connection parsing, layover calculation, airport-change/overnight/tight/self-transfer flags, practicality & adjusted deal scoring, and 6-agent chain | `app/services/transit_analysis.py`, `app/agents/transit_agent.py`, `tests/test_transit_analysis.py`, `tests/test_transit_agent.py` |
| **Phase 10: Alert Agent** | Implemented & verified — `alert_notifications` RLS migration, `AlertRepository`, Telegram formatter & token-safe `TelegramClient` (dry-run & `live_enabled=False` defaults), `AlertAgent` validation/dedup gates, and 7-agent chain | `supabase/migrations/202612160003_alert_notifications.sql`, `app/database/alerts.py`, `app/alerts/telegram.py`, `app/agents/alert_agent.py`, `tests/test_alert_agent.py` |
| **Phase 11: Quality Agent & Observability** | Implemented & verified — `ScanEventTracker`, `evaluate_scan_quality()`, `get_quota_usage()`, `QualityAgent`, mid-pipeline failure diagnostics, and full 9-component team chain | `app/database/quota.py`, `app/services/quality_monitor.py`, `app/agents/quality_agent.py`, `tests/test_quality_agent.py` |
| **Phase 12: Scheduler & Deployment** | Implemented & verified — Operational kill-switches (`ENABLE_LIVE_PROVIDERS`, `ENABLE_LIVE_ALERTS`), `ScanRunRepository` overlap locking & stale scan recovery, `estimate_scan_cost()`, `run_agent_scan()`, `app/worker.py`, and conservative daily GitHub Actions workflow (`scheduled_scan.yml`) | `app/config.py`, `.env.example`, `app/database/scan_runs.py`, `app/services/cost_estimator.py`, `app/services/scan_engine.py`, `app/worker.py`, `.github/workflows/scheduled_scan.yml`, `tests/test_scan_engine_phase12.py` |
| **Phase 13: Expansion** | Implemented & verified — `DuffelAdapter` & failover, `HttpExchangeRateProvider`, `price_analytics.py`, `regions.py` presets (`CANADA`, `NORTH_AMERICA`, `EUROPE`, `INDIA`, `GULF_MIDDLE_EAST`), `user_subscriptions` RLS migration & `SubscriptionRepository`, and Markdown/HTML reporting | `app/providers/duffel.py`, `app/services/fx_feed.py`, `app/services/price_analytics.py`, `app/services/regions.py`, `supabase/migrations/202612160004_subscriptions_and_regions.sql`, `app/database/subscriptions.py`, `app/services/reporting.py`, `tests/test_phase13_expansion.py` |

---

## 4. Full End-to-End Working Lifecycle & Remaining Phases

```mermaid
flowchart LR
    P02["Phases 0-2: DB, Quota, Dry Scan, Airport Catalog"] --> P3["Phase 3: Airport Agent (Done)"]
    P3 --> P4["Phase 4: Route Agent (Done)"]
    P4 --> P5["Phase 5: Provider Adapters & Normalized Schema (Done)"]
    P5 --> P6["Phase 6: Fare Agent & Observation Persistence (Done)"]
    P6 --> P7["Phase 7: Validation Agent (Done)"]
    P7 --> P8["Phase 8: Deal Agent (Thresholds + History + FX) (Done)"]
    P8 --> P9["Phase 9: Transit Agent (Layovers & Risk) (Done)"]
    P9 --> P10["Phase 10: Alert Agent (Telegram Dry-Run & Live) (Done)"]
    P10 --> P11["Phase 11: Quality Agent & Observability (Done)"]
    P11 --> P12["Phase 12: Bounded Scheduler & Operations (Done)"]
    P12 --> P13["Phase 13: Regional & Provider Expansion (Done)"]
```

### Target End-State Runtime Flow (Phases 5–13)
1. **Phase 5 (Provider Foundation):** Isolated provider adapters normalize external responses into `NormalizedFareOffer`, reserve quota via `consume_provider_quota` before every HTTP request, enforce timeouts/retries/rate limits, and remain disabled in dry-run mode.
2. **Phase 6 (Fare Agent):** Executes prioritized `RoutePairTask` × date-pair searches via `ProviderManager`, records every valid observation in `fare_observations` (append-only, UTC, original currency + raw payload), and never fabricates booking URLs.
3. **Phase 7 (Validation Agent):** Rejects malformed prices, missing outbound/inbound segments, invalid dates/airports, and unverified booking claims before scoring.
4. **Phase 8 (Deal Agent):** Applies configurable thresholds (INR 40,000 strong / INR 45,000 opportunity), timestamped currency conversion, and historical baseline comparison.
5. **Phase 9 (Transit Agent):** Evaluates stop counts, layover durations, airport changes, overnight stops, and self-transfer risks.
6. **Phase 10 (Alert Agent):** Formats concise notifications, deduplicates repeated unchanged deals, logs delivery state, and sends Telegram messages only when explicitly enabled.
7. **Phase 11 (Quality Agent):** Aggregates `EventBus` telemetry, provider error rates, stale results, and quota burn into actionable scan health summaries.
8. **Phase 12–13 (Scheduler & Expansion):** Runs unattended scans on a cost-verified schedule with overlap prevention, then expands coverage across regions, airlines, and additional verified providers.

---

## 5. Security & Reliability Controls (Checked Every Phase)

- **Secret Hygiene:** `.env` is gitignored; no API keys, bearer tokens, or Supabase service-role secrets in source files, tests, logs, error messages, or docs.
- **Dry-Run Default:** `dry_run=True` and provider `enabled=False` by default; zero paid API calls or live Telegram messages in automated tests.
- **Atomic Quota Guard:** No live provider request may execute without a preceding successful `consume_provider_quota` reservation.
- **Database Least Privilege:** Row-level security enabled on all application and airport tables; `anon` and `authenticated` revoked; access restricted to `service_role`.
- **Data Integrity:** UTC timestamps everywhere; missing booking URLs remain `None`; provider-reported verification kept distinct from independent booking verification.
