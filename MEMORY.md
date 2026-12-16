# Flight Radar Project Memory

## Product goal

Build a low cost international flight deal monitoring system that can expand to additional regions and providers.

The system should collect fare observations over time, identify meaningful price opportunities, and send Telegram alerts.

## Initial monitoring scope

1. Origin focus: Toronto Pearson, YYZ.
2. Initial destinations: Delhi, DEL; Ahmedabad, AMD; Mumbai, BOM.
3. Consider nearby alternate airports on both ends.
4. Return economy itineraries.
5. Initial travel window: 2027.
6. Allow any number of stops.
7. Initial geographic expansion scope: Canada, Europe, North America, India, and nearby regions including Dubai and Saudi Arabia.

## Alert thresholds

Strong alert threshold: INR 40,000.

Opportunity alert threshold: INR 45,000.

These are initial configurable thresholds, not universal definitions of a good fare.

## Runtime team

The system uses an Orchestrator and nine specialist agents:

Airport, Route, Fare, Validation, Deal, Transit, Alert, and Quality agents, coordinated by the Orchestrator.

Engineering collaboration roles such as Design, Architecture, Development, QA, and Deployment are separate from runtime agents.

## Current technology

1. Python application.
2. Supabase database.
3. httpx for HTTP requests.
4. python-dotenv for environment configuration.
5. pytest for automated tests.
6. Telegram is the intended alert channel.

## Current database tables

1. flight_routes
2. scan_runs
3. provider_usage
4. fare_observations
5. airports
6. airport_alternates
7. alert_notifications
8. user_subscriptions

The database also has an atomic consume_provider_quota function.

## Current implementation status

1. Supabase client and health check exist.
2. Active route retrieval exists.
3. Date pair generation exists.
4. Provider manager supports task based provider selection and quota reservation.
5. Amadeus and Duffel adapters are implemented (`enabled=False` and `live_enabled=False` by default).
6. Agent base classes, registry, event bus, and sequential Orchestrator exist.
7. Global airport catalogue schema and OurAirports CSV importer exist.
8. Airport Agent (`app/agents/airport_agent.py`), `AirportRepository`, `airport_geo`, and `airport_classification` are implemented with lookup, nearby radius discovery, eligibility filtering, and EventBus integration.
9. Route Agent (`app/agents/route_agent.py`), `RouteRepository`, and `route_planner` are implemented with route normalization, alternate expansion, country/continent/exclusion filters, deduplication, query estimation, and Airport -> Route Orchestrator chaining.
10. Provider Adapter Foundation (`app/providers/schemas.py`, `app/providers/base.py`, `app/providers/amadeus.py`, `app/providers/duffel.py`) and quota-guarded `ProviderManager.execute_fare_search()` are implemented with mocked `httpx` tests; live provider calls remain disabled by default.
11. Fare Agent (`app/agents/fare_agent.py`), `fare_search.py`, and append-only `FareObservationRepository` (`app/database/fare_observations.py`) are implemented with dry-run defaults, bounded search prioritization, itinerary deduplication, partial-failure tracking, and `Airport -> Route -> Fare` Orchestrator chaining.
12. Validation Agent (`app/agents/validation_agent.py`) and `fare_validation.py` are implemented with price, currency, segment continuity, stop-count, and booking-URL integrity checks, plus `Airport -> Route -> Fare -> Validation` Orchestrator chaining.
13. Deal Agent (`app/agents/deal_agent.py`), `currency.py`, `fx_feed.py`, and `deal_scoring.py` are implemented with timestamped FX conversion (no hardcoded rates), configurable INR 40,000 / 45,000 thresholds, historical route comparison, explainable scoring, validation guard, and 5-agent Orchestrator chaining.
14. Transit Agent (`app/agents/transit_agent.py`) and `transit_analysis.py` are implemented with layover calculation, airport-change/overnight/tight-connection/self-transfer flags, practicality-adjusted scoring, and 6-agent Orchestrator chaining.
15. Alert Agent (`app/agents/alert_agent.py`), `app/alerts/telegram.py`, `AlertRepository` (`app/database/alerts.py`), and `202612160003_alert_notifications.sql` are implemented with dry-run/disabled defaults, token-safe Telegram delivery, cooldown deduplication, validation/feasibility guards, and 7-agent Orchestrator chaining.
16. Quality Agent (`app/agents/quality_agent.py`), `quality_monitor.py` (`ScanEventTracker`, `evaluate_scan_quality`), and `get_quota_usage()` are implemented, completing all 9 runtime components (`Orchestrator` + 8 specialist agents) with end-to-end mocked team verification.
17. Scheduler & Deployment foundation (Phase 12) is implemented: `ScanRunRepository` overlap locking & stale recovery, `cost_estimator.py`, `run_agent_scan()` wiring all 9 runtime components into `scan_engine.py`, `app/worker.py` CLI (`--mode dry|live`, `--estimate-only`), explicit kill-switch env flags (`ENABLE_LIVE_PROVIDERS=false`, `ENABLE_LIVE_ALERTS=false`), and conservative daily `.github/workflows/scheduled_scan.yml`.
18. Phase 13 expansion modules are implemented: `DuffelAdapter` with failover, `HttpExchangeRateProvider`, `price_analytics.py`, `regions.py`, `user_subscriptions` RLS migration & `SubscriptionRepository`, and Markdown/HTML reporting (`reporting.py`).
19. Automated test suite passes with 119 tests using fake/mocked dependencies (no live API or `.env` required).

## Known architecture gaps

1. Live Supabase migrations (`202612160003`, `202612160004`) and live Amadeus/Duffel/Telegram verification await `.env` credentials and explicit opt-in (`ENABLE_LIVE_PROVIDERS=true` / `ENABLE_LIVE_ALERTS=true`).
2. IgnAv remains researched/unintegrated unless a verified adapter is later added.
2. Live provider execution is not yet wired into the scan engine.
3. There is no independent booking verification workflow yet.
4. Optional live FX HTTP provider (beyond supplied timestamped quotes) can be added when needed.
5. Long-term cross-scan agent learning/feedback loop (Quality Agent metrics and historical deal feedback) is planned.

## Operating principles

Keep dry run safe by default.

Do not invent booking links or claim unverified fares are bookable.

Preserve individual fare observations for historical analysis.

Control provider costs through quotas, batching, caching, and prioritized searches.

Use deterministic code for deterministic operations.
