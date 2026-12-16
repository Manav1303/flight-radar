# Runtime Workflow

## 1. Intended end to end flow

```mermaid
flowchart TD
    A[Scheduler or manual scan trigger] --> B[Orchestrator]
    B --> C[Airport Agent]
    C --> D[Route Agent]
    D --> E[Fare Agent]
    E --> F[Validation Agent]
    F --> G[Deal Agent]
    G --> H[Transit Agent]
    H --> I[Alert Agent]
    I --> J[Persist results and notification status]
    Q[Quality Agent] -. monitors .-> B
    Q -. monitors .-> C
    Q -. monitors .-> D
    Q -. monitors .-> E
    Q -. monitors .-> F
    Q -. monitors .-> G
    Q -. monitors .-> H
    Q -. monitors .-> I
```

The diagram represents the target workflow. It must not be mistaken for a currently operational pipeline.

## 2. Stage responsibilities

### Stage 1: Trigger and Orchestrator

A scheduled or manual scan creates a scan context. The Orchestrator loads the configured agent sequence, coordinates execution, tracks events, and handles failure.

### Stage 2: Airport Agent

Resolve airport identifiers and metadata. Discover nearby geographic candidates using a configured radius. Return candidates with distance and classification.

### Stage 3: Route Agent

Expand monitored routes into normalized origin and destination combinations. Apply route constraints and avoid duplicate combinations.

### Stage 4: Fare Agent

Generate date and passenger search tasks. Select eligible providers, reserve quota, execute provider adapters, and normalize results.

### Stage 5: Validation Agent

Reject malformed or incomplete results. Validate itinerary dates, segments, currency, amounts, and required fields. Keep provider claims separate from independent booking verification.

### Stage 6: Deal Agent

Compare normalized fares with configured thresholds and available history. Rank opportunities using price and itinerary quality. Avoid treating a threshold alone as proof of a good deal.

### Stage 7: Transit Agent

Evaluate connection count, layover durations, airport changes, overnight stops, and route feasibility. Flag risky or inconvenient itineraries.

### Stage 8: Alert Agent

Create a concise Telegram message. Deduplicate repeated alerts and send only when live notification mode is enabled.

### Stage 9: Quality Agent

Monitor failures, missing data, stale provider results, quota consumption, and abnormal agent behavior. It is a cross-cutting monitor, not necessarily a step that runs only at the end.

## 3. Shared infrastructure

1. Supabase persistence.
2. Provider adapters and provider manager.
3. Quota reservation.
4. Normalized route and itinerary schemas.
5. UTC timestamps.
6. Event bus.
7. Structured logs.
8. Configuration and secrets.
9. Dry run controls.

## 4. Failure policy

1. A failed required stage must not be silently converted into success.
2. Preserve the scan ID and agent failure details.
3. Do not send alerts from unvalidated data.
4. Retry only errors that are safe and useful to retry.
5. Respect provider rate limits and quota.
6. Keep raw provider responses where appropriate for diagnosis.

## 5. Current versus target execution

Current verified scan behavior is a planning-only dry scan: it creates a scan record, reads active routes, records a completed or failed status, and makes zero flight provider requests.

The agent framework can execute a supplied ordered list of registered agents, but the complete airport-to-alert chain has not yet been integrated into the scan engine.
