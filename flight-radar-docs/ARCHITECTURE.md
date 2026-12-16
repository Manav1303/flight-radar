# System Architecture

## 1. Architectural style

Flight Radar is a modular Python application with a sequential agent orchestration layer, deterministic domain services, provider adapters, and Supabase persistence.

The architecture is multi agent at the runtime responsibility level. It does not require every agent to be a separate LLM process.

## 2. Logical layers

```text
Trigger / Scheduler
        |
        v
Orchestrator and Agent Framework
        |
        +---- Airport Agent
        +---- Route Agent
        +---- Fare Agent
        +---- Validation Agent
        +---- Deal Agent
        +---- Transit Agent
        +---- Alert Agent
        +---- Quality Agent
        |
        v
Domain Services
        |
        +---- Airport geo and classification
        +---- Date planning
        +---- Fare normalization and validation
        +---- Deal scoring
        +---- Currency conversion
        +---- Alert formatting
        |
        v
Infrastructure
        |
        +---- Provider manager and adapters
        +---- Quota reservation
        +---- Supabase repositories
        +---- Telegram client
        +---- Logging and configuration
```

## 3. Orchestration contract

`AgentContext` contains a scan identifier, shared data, and metadata.

`AgentResult` contains the agent name, status, output data, and optional error.

`AgentRegistry` maps names to agent implementations.

`EventBus` publishes agent lifecycle events.

`Orchestrator` runs a caller supplied ordered list of agent names. Successful agent output is placed into shared context under the agent name. A failed result or raised exception stops the current sequence.

## 4. Provider boundary

Provider-specific authentication, requests, response parsing, and error handling belong in adapters. The Fare Agent should call a provider manager or common interface, not make provider-specific assumptions.

Normalized fare records should include provider identity, itinerary segments, price, currency, observation timestamp, and booking URL when supplied.

## 5. Persistence boundary

Database queries belong in repository or database modules. Agent logic should not contain ad hoc SQL or provider payload persistence logic.

Supabase is the current database. Schema changes use versioned migrations.

## 6. Deterministic versus AI responsibilities

Good deterministic tasks:

1. Airport lookup and geographic distance.
2. Date pair generation.
3. Quota reservation.
4. Provider request construction.
5. Currency arithmetic using a sourced rate.
6. Segment parsing and validation.
7. Duplicate detection.
8. Threshold comparison.
9. Alert formatting.

Potential AI-assisted tasks, only if justified:

1. Explaining why a complex itinerary may be inconvenient.
2. Summarizing tradeoffs between several valid itineraries.
3. Answering natural language questions about stored results.

Do not use an LLM where a deterministic rule is clearer, cheaper, and testable.

## 7. Reliability boundaries

1. Provider timeout must not crash unrelated provider tasks.
2. A partial provider outage should be represented explicitly.
3. Database failure must not be represented as a successful scan.
4. Validation must precede deal scoring.
5. Deal scoring must precede alert delivery.
6. Alert delivery status must be recorded.
7. Historical observations must be append oriented.
