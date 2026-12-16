# Runtime Agents

## 1. Team structure

Flight Radar has eight specialist agents coordinated by one Orchestrator.

The Orchestrator is a coordinator, not a specialist. Total runtime components: nine.

Engineering collaboration roles such as Design, Architecture, Development, QA, and Deployment are not runtime agents.

## 2. Agent responsibilities and status

| Runtime component | Responsibility | Current status |
|---|---|---|
| Orchestrator | Runs agents in order, shares context, publishes events, stops on failure | Framework implemented and unit tested |
| Airport Agent | Airport lookup, metadata, classification, nearby airport discovery | Implemented and unit tested (`app/agents/airport_agent.py`); integrated with Route Agent |
| Route Agent | Builds normalized route tasks using primary and eligible alternate airports | Implemented and unit tested (`app/agents/route_agent.py`); chained after Airport Agent |
| Fare Agent | Coordinates provider searches, deduplicates itineraries, and persists normalized fare observations | Implemented and unit tested (`app/agents/fare_agent.py`); chained after Route Agent |
| Validation Agent | Checks fare structure, dates, currency, segments, stops, booking URLs, and completeness | Implemented and unit tested (`app/agents/validation_agent.py`); chained after Fare Agent |
| Deal Agent | Scores validated fares against configurable thresholds, timestamped FX, and historical observations | Implemented and unit tested (`app/agents/deal_agent.py`); chained after Validation Agent |
| Transit Agent | Evaluates stopovers, connections, layovers, airport changes, and itinerary feasibility | Implemented and unit tested (`app/agents/transit_agent.py`); chained after Deal Agent |
| Alert Agent | Formats, deduplicates, tracks, and sends Telegram notifications | Implemented and unit tested (`app/agents/alert_agent.py`); chained after Transit/Deal Agent |
| Quality Agent | Monitors data quality, agent execution, provider reliability, quota, and pipeline health | Implemented and unit tested (`app/agents/quality_agent.py`); cross-cutting EventBus tracker + full 8-specialist chain |

## 3. Orchestrator framework already present

The current framework contains:

1. `BaseAgent`
2. `AgentContext`
3. `AgentResult`
4. `AgentStatus`
5. `AgentRegistry`
6. `EventBus`
7. `AgentEvent`
8. `Orchestrator`

The Orchestrator accepts an ordered list of registered agent names. It publishes start and completion or failure events, stores successful results in shared context, and stops the sequence when an agent fails or raises an exception.

This is a sequential orchestration foundation. It is not yet the complete production workflow.

## 4. Airport Agent details

### Implemented and verified (unit & orchestrator tests with fake Supabase client)

1. Lookup by IATA, ICAO, ident, or OurAirports source ID (`AirportRepository.resolve_airport`).
2. Airport classification based on scheduled service, airport type, and valid IATA requirement (`app/services/airport_classification.py`).
3. Geographic distance calculation using Haversine (`app/services/airport_geo.py`).
4. Geographic bounding box generation, including antimeridian (`+/-180`) splitting (`calculate_bounding_boxes`).
5. Repository query for nearby scheduled service candidates with deterministic pagination and deduplication (`AirportRepository.find_nearby_candidates`).
6. `AirportAgent` supporting `"lookup"` (single or batch) and `"nearby"` modes, exact Haversine radius filtering, separate `candidates` vs `excluded_candidates` vs `approved_alternates`, and `EventBus` domain events (`airport.resolved`, `airport.nearby_discovered`, `airport.failed`).
7. Unit, repository, agent, and orchestrator integration tests (`tests/test_airport_geo.py`, `tests/test_airport_classification.py`, `tests/test_airport_repository.py`, `tests/test_airport_agent.py`).

### Remaining optional verification

1. Read-only live Supabase smoke check against imported airports once `.env` credentials are configured locally.

### Important distinction

A nearby airport is only a geographic candidate. It is not automatically a useful flight alternative. Route and Fare stages must determine whether it has relevant provider coverage and useful itineraries.

## 5. Agent contract standard

Every agent must document:

1. Name and single primary responsibility.
2. Required `AgentContext` fields.
3. Output data schema.
4. Success, failure, and skipped behavior.
5. External dependencies.
6. Side effects.
7. Unit tests and integration tests.
8. Events emitted or consumed.

Agents should use deterministic Python for deterministic tasks. Do not create an LLM call merely to make a component look agentic.
