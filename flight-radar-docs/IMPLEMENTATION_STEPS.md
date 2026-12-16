# Implementation Roadmap

This is the recommended build sequence. Each phase should be completed and tested before the next phase adds more moving parts.

## Phase 0: Project foundation

Status: substantially completed.

1. Establish repository and Python project.
2. Add configuration loading and `.env.example`.
3. Connect Supabase.
4. Add initial database schema and migrations.
5. Add safe dry scan.
6. Add quota reservation foundation.
7. Add CI and engineering rules.
8. Establish tests and Git discipline.

Exit criteria: application imports, database health check works, dry scan records a scan without provider requests, CI passes.

## Phase 1: Agent framework

Status: implemented and unit tested.

1. BaseAgent and shared context.
2. AgentResult and status model.
3. AgentRegistry.
4. EventBus.
5. Sequential Orchestrator.
6. Failure propagation and event tests.

Exit criteria: agents can be registered, executed in order, share successful outputs, and stop safely on failure.

## Phase 2: Global airport catalogue

Status: completed and imported.

1. Select OurAirports as initial reference data.
2. Download global CSV.
3. Design `airports` and `airport_alternates`.
4. Apply versioned migration.
5. Implement CSV importer.
6. Validate records before writing.
7. Import in batches.
8. Verify row counts and constraints.

Verified import: 86,551 records, 9,052 records with IATA codes, 4,341 scheduled service airports, and 247 countries in the imported dataset.

## Phase 3: Airport Agent

Status: implemented and unit tested (read-only live Supabase check pending `.env`).

1. Identifier lookup (`app/database/airport_repository.py`).
2. Airport classification (`app/services/airport_classification.py`).
3. Haversine distance & geographic bounding boxes with antimeridian handling (`app/services/airport_geo.py`).
4. Nearby candidate repository query with pagination and deduplication.
5. Nearby discovery and lookup modes in `AirportAgent` (`app/agents/airport_agent.py`) with exact radius filtering, IATA/scheduled eligibility, and EventBus events.
6. Unit, repository, agent, and orchestrator integration tests.

Exit criteria: Airport Agent can resolve a primary airport and return correct nearby candidates without writing or approving alternate relationships automatically. (Met in mocked/unit/orchestrator tests; live Supabase read-only check optional once `.env` is configured.)

## Phase 4: Route Agent

Status: implemented and unit tested (read-only live Supabase route check pending `.env`).

1. Route configuration & constraint schemas (`app/services/route_planner.py`).
2. Active route loading (`RouteRepository` in `app/database/routes.py`) and optional upstream `AirportAgent` context reuse.
3. Eligible airport alternative expansion (`approved_only`, `nearby_candidates`, `approved_and_nearby`, or `none`).
4. Unique origin/destination pair generation and cross-route deduplication.
5. Region, country, continent, exclusion, and per-route/total query budget bounds.
6. Deterministic query volume estimation and `RouteAgent` (`app/agents/route_agent.py`) with `EventBus` + `Orchestrator` integration.

Exit criteria: route expansion is deterministic, deduplicated, and produces a bounded search plan. (Met in unit and orchestrator tests with fake Supabase clients.)

## Phase 5: Provider adapter foundation

Status: implemented and unit tested with mocked HTTP/quota (live calls disabled by default).

1. Common provider request, result, and normalized fare/itinerary schemas (`app/providers/schemas.py`).
2. Typed provider exception hierarchy and `BaseProviderAdapter` (`app/providers/base.py`).
3. Isolated `AmadeusAdapter` (`app/providers/amadeus.py`) with OAuth2 caching/refresh, timeouts, bounded retries, and HTTP 429 handling.
4. Mocked `httpx.MockTransport` tests (`tests/test_provider_adapter_amadeus.py`).
5. Quota-guarded execution in `ProviderManager.execute_fare_search()` (`app/provider_manager.py`, `tests/test_provider_manager.py`), with `dry_run=True` and `enabled=False` defaults preserved.

Exit criteria: one provider returns normalized fixture tested results, with quota and failure behavior verified. (Met in mocked HTTP and quota tests; live test-env credentials optional.)

## Phase 6: Fare Agent

Status: implemented and unit tested with mocked HTTP/quota/Supabase (dry-run default preserved).

1. Normalized route and date-pair task expansion (`app/services/fare_search.py`).
2. Prioritized, bounded search execution (`max_searches_per_pair`, `max_total_searches`).
3. Quota-guarded `ProviderManager` and `AmadeusAdapter` integration (`app/agents/fare_agent.py`).
4. Normalized itinerary segments and scan-level `itinerary_key` deduplication.
5. Raw provider payload preservation (`raw_payload` in `fare_observations`).
6. Append-only observation persistence (`FareObservationRepository` in `app/database/fare_observations.py`).

Exit criteria: controlled provider searches create auditable fare observations. (Met in mocked HTTP, quota, and repository tests; live DB write verification pending `.env`.)

## Phase 7: Validation Agent

Status: implemented and unit tested with provider-specific fixtures.

1. Price, currency, cabin, and passenger validation (`app/services/fare_validation.py`).
2. Outbound and inbound segment continuity and arrival/departure order checks.
3. Date, airport, and stop-count consistency checks.
4. Booking URL integrity (`None` preserved; invalid/blank rejected; independent verification separated from provider verification).
5. Segregated `valid_offers` and `rejected_offers` via `ValidationAgent` (`app/agents/validation_agent.py`) with `EventBus` events and 4-agent `Orchestrator` integration.
6. Amadeus and Duffel validation fixtures (`tests/test_fare_validation.py`, `tests/test_validation_agent.py`).

Exit criteria: invalid data cannot reach deal evaluation or alerts. (Met in unit, fixture, and 4-agent orchestrator tests.)

## Phase 8: Deal Agent

Status: implemented and unit tested with mocked repository and timestamped FX quotes.

1. Configurable INR 40,000 (strong) and INR 45,000 (opportunity) initial thresholds (`app/services/deal_scoring.py`).
2. Timestamped exchange rate conversion preserving original amounts & rate provenance (`app/services/currency.py`; never hardcoded).
3. Historical route price comparison against `fare_observations` (`compare_with_history`).
4. Explainable deal scoring combining threshold margin, historical discount, and itinerary stop quality (`evaluate_offer_deal`).
5. Opportunity deduplication (`deduplicate_evaluated_deals`) and `DealAgent` (`app/agents/deal_agent.py`) with strict validation guard and 5-agent `Orchestrator` integration.

Exit criteria: deal decisions are explainable and reproducible. (Met in unit and 5-agent orchestrator tests.)

## Phase 9: Transit Agent

Status: implemented and unit tested with 6-agent orchestrator chain.

1. Connection segment parsing (`app/services/transit_analysis.py`).
2. Layover duration calculation (`LayoverDetail`).
3. Airport-change and overnight connection detection.
4. Explicit self-transfer and carrier-change risk flagging (`TransitPolicy`).
5. Practicality-adjusted deal ranking (`TransitAgent` in `app/agents/transit_agent.py`) with `EventBus` events and 6-agent `Orchestrator` integration (`tests/test_transit_analysis.py`, `tests/test_transit_agent.py`).

Exit criteria: deal ranking can account for itinerary practicality. (Met in unit and 6-agent orchestrator tests.)

## Phase 10: Alert Agent

Status: implemented and unit tested with mocked Telegram HTTP & repository (dry-run default preserved).

1. Telegram message formatting without fabricating booking links (`format_telegram_deal_message` in `app/alerts/telegram.py`).
2. Dry-run default (`dry_run=True`, `TelegramClient.live_enabled=False`) making zero network calls.
3. Deterministic `dedup_key` & cooldown deduplication (`AlertRepository` in `app/database/alerts.py`).
4. Send status tracking (`supabase/migrations/202612160003_alert_notifications.sql` with RLS).
5. Strict validation, qualification, and transit-feasibility guards in `AlertAgent` (`app/agents/alert_agent.py`) with 7-agent `Orchestrator` integration (`tests/test_alert_agent.py`).

Exit criteria: no alert is sent for unvalidated or duplicate data. (Met in mocked unit and 7-agent orchestrator tests.)

## Phase 11: Quality Agent and observability

Status: implemented and unit tested with full 9-component runtime team chain.

1. Cross-cutting `ScanEventTracker` recording agent outcomes & timings (`app/services/quality_monitor.py`).
2. Provider error rate and search health tracking (`evaluate_scan_quality`).
3. Stale observation, validation rejection, and missing booking-link diagnostics.
4. Monthly quota utilization checks (`get_quota_usage` in `app/database/quota.py`).
5. Health summaries (`healthy` / `degraded` / `failed`), actionable `findings`, mid-pipeline failure diagnosis, and `QualityAgent` (`app/agents/quality_agent.py`, `tests/test_quality_agent.py`).

Exit criteria: operators can identify where and why a scan failed. (Met in unit, mid-pipeline failure, and full 9-component orchestrator tests.)

## Phase 12: Scheduler and deployment

Status: implemented and unit tested with mocked Supabase, HTTP, and CLI tests (dry run and kill switches preserved).

1. Query volume & monthly cost envelope estimator (`app/services/cost_estimator.py`).
2. Bounded worker CLI (`app/worker.py` with `--mode dry|live`, `--max-searches`, `--estimate-only`).
3. Conservative daily scheduled workflow (`.github/workflows/scheduled_scan.yml` at `06:15 UTC` with GitHub `concurrency` lock).
4. DB-level overlapping scan prevention & stale-lock recovery (`ScanRunRepository` in `app/database/scan_runs.py`).
5. End-to-end 9-component pipeline runner (`run_agent_scan()` in `app/services/scan_engine.py`) with `ENABLE_LIVE_PROVIDERS` / `ENABLE_LIVE_ALERTS` kill switches (`app/config.py`, `.env.example`).
6. Cost, overlap, failure-diagnosis, and worker CLI tests (`tests/test_scan_engine_phase12.py`).

Exit criteria: unattended scans run safely within a documented cost envelope. (Met in unit, overlap, and mocked pipeline tests; live secrets & opt-in required to activate scheduled live calls.)

## Phase 13: Expansion

Status: initial expansion foundation implemented and unit tested (mocked HTTP/Supabase).

1. Regional expansion presets (`CANADA`, `NORTH_AMERICA`, `EUROPE`, `INDIA`, `GULF_MIDDLE_EAST` in `app/services/regions.py`).
2. Second provider adapter (`DuffelAdapter` in `app/providers/duffel.py`, `live_enabled=False` by default, with multi-provider quota failover) + optional timestamped FX feed (`app/services/fx_feed.py`).
3. Historical price analytics (`analyze_route_price_history` in `app/services/price_analytics.py` for percentiles, trend direction, best provider & month).
4. User route subscriptions & preferences (`supabase/migrations/202612160004_subscriptions_and_regions.sql` with RLS, `SubscriptionRepository` in `app/database/subscriptions.py`).
5. Markdown & escaped static HTML reporting (`app/services/reporting.py`, `tests/test_phase13_expansion.py`).
