# Decisions and Assumptions

This file records project-level decisions and assumptions that should be revisited when evidence changes.

## Confirmed architecture decisions

1. Flight Radar is a multi agent runtime system coordinated by an Orchestrator.
2. There are eight specialist agents and one Orchestrator.
3. Engineering collaboration roles are separate from runtime agents.
4. Deterministic tasks should use ordinary Python services.
5. Provider integrations must use adapters and normalized output.
6. Supabase is the current persistence layer.
7. Dry run is the default.
8. Fare observations must be preserved historically.
9. Provider-reported fare data is not automatically independent booking verification.
10. Booking URLs must never be invented.
11. Schema changes use versioned SQL migrations.
12. API credentials must not be committed.

## Initial product assumptions

1. Initial route focus is YYZ to DEL, AMD, and BOM.
2. Nearby airports should be considered at both ends.
3. Return economy trips are the initial target.
4. The target travel window is 2027.
5. Any number of stops can be considered.
6. Initial alert thresholds are INR 40,000 and INR 45,000.
7. Telegram is the first planned alert channel.
8. Hourly monitoring is a long term target, not a current guarantee.

## Assumptions requiring validation

1. Whether each provider supports the target routes and dates.
2. Whether providers expose all-in return prices and usable booking links.
3. Whether provider quotas make the desired monitoring frequency affordable.
4. Whether alternate airport expansion improves useful deal discovery enough to justify added requests.
5. Which airports should be eligible for flight searches beyond geographic proximity.
6. Whether exchange rate conversion should use a live API or a maintained rate source.
7. Which deployment and scheduler platform best fits the operating budget.

## Important design warning

The project must not optimize for the number of agents, number of API calls, or number of airports. It must optimize for useful, verifiable fare opportunities per unit of cost.
