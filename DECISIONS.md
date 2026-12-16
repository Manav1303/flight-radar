# Architecture Decisions

## 2026 12 16: Runtime agents and engineering roles are separate

Decision:

Flight Radar has nine runtime specialist agents coordinated by an Orchestrator.

Design, Architecture, Development, QA, and Deployment are engineering collaboration roles, not runtime agents.

Reason:

The runtime system performs flight monitoring. Engineering roles govern how the software is built and maintained.

## 2026 12 16: Deterministic work stays in Python

Decision:

Use normal Python services for database operations, quota management, date generation, parsing, normalization, and validation.

Use AI reasoning only when it provides a clear benefit.

Reason:

Calling language models for predictable operations increases cost, latency, and failure modes without adding meaningful value.

## 2026 12 16: Supabase is the initial persistence layer

Decision:

Use Supabase for routes, scan history, provider usage, and fare observations.

Reason:

The current implementation already has a working database client, schema, and quota reservation function.

## 2026 12 16: Dry run remains the default

Decision:

The scan engine must not make live provider requests unless live execution is explicitly enabled.

Reason:

The existing scan engine is planning only. Provider integration and validation must be tested before live execution.

## 2026 12 16: Provider adapters are isolated

Decision:

Each flight data provider must have a dedicated adapter that returns normalized internal data.

Reason:

Provider formats, coverage, pricing, and reliability differ. Agent logic must not depend directly on provider specific payload structures.

## 2026 12 16: Booking verification is separate from fare discovery

Decision:

A provider reported verified status does not automatically mean that a fare is independently bookable.

Decision:

A booking URL must never be fabricated.

Reason:

A low displayed fare is not useful if it cannot be confirmed through a usable booking path.

## 2026 12 16: Airport data needs an explicit model

Decision:

Airport master data and alternate airport relationships must be designed before completing the Airport Agent.

Reason:

The current flight_routes table stores only origin and destination IATA codes. It does not represent airport metadata or alternate airport groups.

## 2026 12 16: Preserve fare observations

Decision:

Store each valid observation with its observation timestamp rather than overwriting historical prices.

Reason:

Historical observations are needed to evaluate price movement and distinguish genuine opportunities from ordinary price variation.

## 2026 12 16: Provider coverage must be evidence based

Decision:

Do not describe any single provider as a complete source of all global flight fares.

Reason:

Provider coverage and booking availability vary by route, airline, date, and distribution channel.
