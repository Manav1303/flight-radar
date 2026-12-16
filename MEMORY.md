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

The database also has an atomic consume_provider_quota function.

## Current implementation status

1. Supabase client and health check exist.
2. Active route retrieval exists.
3. Date pair generation exists.
4. Provider manager supports task based provider selection and quota reservation.
5. Amadeus and Duffel are registered but disabled.
6. Agent base classes, registry, event bus, and sequential Orchestrator exist.
7. Scan engine currently performs a planning only dry scan.
8. Ignav has been evaluated externally but is not yet integrated as an application adapter.
9. Automated tests previously passed with 11 tests.

## Known architecture gaps

1. There is no airport master table yet.
2. Alternate airport relationships are not yet represented in the database.
3. There is no normalized fare itinerary schema in application code yet.
4. There is no independent booking verification workflow yet.
5. Live provider execution is not implemented in the scan engine.
6. Currency conversion must be implemented with a timestamped source.
7. Agent execution contracts and workflow dependencies need further definition.

## Operating principles

Keep dry run safe by default.

Do not invent booking links or claim unverified fares are bookable.

Preserve individual fare observations for historical analysis.

Control provider costs through quotas, batching, caching, and prioritized searches.

Use deterministic code for deterministic operations.
