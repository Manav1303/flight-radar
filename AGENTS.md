# Flight Radar Engineering Rules

## 1. Project purpose

Flight Radar is a multi agent flight deal monitoring system.

The system searches international return economy fares, records observations, validates available information, evaluates deals, and sends alerts.

Initial coverage includes Canada, Europe, North America, India, and nearby regions.

The initial monitoring focus includes YYZ to DEL, AMD, and BOM, with nearby alternate airports to be supported.

## 2. Runtime agent architecture

The runtime system has one Orchestrator and nine specialist agents.

1. Airport Agent: airport identity, IATA codes, airport metadata, and alternate airport discovery.
2. Route Agent: converts monitored routes into normalized search tasks.
3. Fare Agent: coordinates fare searches through supported providers.
4. Validation Agent: validates fare structure, currency, dates, segments, and data completeness.
5. Deal Agent: evaluates prices against configured thresholds and historical observations.
6. Transit Agent: evaluates connections, stopovers, and itinerary feasibility.
7. Alert Agent: prepares and delivers qualified notifications.
8. Quality Agent: monitors data quality, execution health, and agent outcomes.
9. Orchestrator: coordinates execution, shared context, events, and failures.

Agents must have clear responsibilities and documented input and output contracts.

Do not create nine independent LLM calls merely to satisfy the architecture. Use deterministic Python for deterministic tasks. Use language models only where reasoning provides measurable value.

## 3. Engineering collaboration roles

Design, Architecture, Development, QA, and Deployment are engineering collaboration roles.

They are not runtime Flight Radar agents.

Keep engineering workflow responsibilities separate from the nine runtime agents.

## 4. Coding rules

1. Use Python with type hints for new application code.
2. Keep provider integrations separate from agent logic.
3. Keep database access inside database modules or clearly defined repositories.
4. Keep business rules testable without live API calls.
5. Avoid duplicated logic.
6. Prefer small functions with explicit inputs and outputs.
7. Use UTC for stored timestamps.
8. Never silently discard provider errors or malformed data.
9. Never hardcode exchange rates, provider quotas, or API credentials.
10. Keep configuration outside business logic.

## 5. Provider and quota rules

1. Every provider must have an explicit adapter.
2. Normalize provider responses into a common internal schema.
3. Reserve quota before making a provider request.
4. Never consume quota during dry runs.
5. Record provider identity and observation time.
6. Handle timeouts, rate limits, invalid responses, and provider outages.
7. Do not claim a provider covers every airline, route, date, or booking channel.
8. Do not mark a fare bookable without evidence of a usable booking path.
9. Keep raw provider payloads for audit and debugging where appropriate.

## 6. Data integrity

1. Preserve every valid fare observation for price history.
2. Do not overwrite earlier observations when a fare changes.
3. Deduplicate search results using normalized itinerary identity.
4. Include both outbound and inbound segments when identifying a return itinerary.
5. Keep original currency and amount.
6. Any converted currency must include its exchange rate source and observation time.
7. Distinguish provider reported verification from independent booking verification.
8. Missing booking URLs must remain missing. Never invent them.

## 7. Database rules

1. Supabase is the current persistent database.
2. Schema changes must use versioned SQL migrations.
3. Never edit an already applied migration to change production schema.
4. Keep service role credentials private.
5. Preserve row level security and least privilege.
6. Test database dependent behavior with mocks where practical.

## 8. Testing rules

Run the test suite after meaningful changes:

    python -m pytest -q

Add tests for new agent behavior, provider normalization, validation rules, failure handling, and database interactions.

Tests must not require paid provider requests.

Never use real API credentials in automated tests.

## 9. Safety and reliability

1. Dry run remains the default until live provider execution is deliberately enabled.
2. Do not send real Telegram alerts during tests.
3. Do not expose secrets in logs, commits, documentation, or error messages.
4. Do not silently convert a failed agent result into success.
5. Do not claim a feature is implemented until code and tests demonstrate it.

## 10. Change discipline

Before changing a module, inspect its current implementation and callers.

Prefer incremental changes over large rewrites.

Update documentation when architecture, schema, configuration, or execution behavior changes.

Run tests before committing.

Never commit .env, credentials, generated caches, or local virtual environments.
