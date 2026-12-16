# Product Requirements

## 1. Product vision

Build a reliable, low cost international flight deal monitoring platform that continuously gathers fare observations from available sources, identifies unusually attractive return economy fares, and alerts the user with enough information to evaluate and book the itinerary.

The system must be honest about provider coverage. No single source should be assumed to cover every airline, route, date, online travel agency, or booking channel.

## 2. Initial user and search scope

1. Initial origin focus: Toronto Pearson, YYZ.
2. Initial destinations: Delhi, DEL; Ahmedabad, AMD; Mumbai, BOM.
3. Search nearby alternate airports on both origin and destination sides.
4. Trip type: return journey.
5. Cabin: economy.
6. Travel period: any suitable dates in calendar year 2027.
7. Stops: any number of stops may be considered.
8. Initial geographic scope: Canada, Europe, North America, India, and nearby regions including Dubai and Saudi Arabia.
9. Passenger assumptions must be configurable. Do not hardcode nationality or visa eligibility into fare discovery.

## 3. Fare monitoring and history

1. Query supported providers using route and date tasks.
2. Preserve each valid fare observation with its observation timestamp.
3. Store original currency and original amount.
4. Normalize itineraries into a common internal representation.
5. Deduplicate equivalent itinerary results without deleting historical observations.
6. Retain provider identity, provider request context, and booking URL when supplied.
7. Distinguish a provider displayed price from a price independently rechecked at booking.
8. Do not fabricate booking URLs or claim bookability without evidence.

## 4. Deal thresholds

Initial configurable alert thresholds:

| Level | Initial threshold |
|---|---:|
| Strong alert | INR 40,000 |
| Opportunity alert | INR 45,000 |

These are initial project settings, not universal definitions of a good fare. The final comparison must account for trip dates, itinerary quality, currency conversion, baggage where available, and historical observations.

## 5. Monitoring frequency and cost

1. The desired long term target is automated monitoring, ideally hourly where provider terms and quotas permit.
2. Hourly execution is not an initial implementation requirement.
3. First implement batching, query prioritization, caching, deduplication, and quota reservation.
4. Calculate the expected request volume and cost before enabling a frequent schedule.
5. Store provider quota usage and handle rate limits.

## 6. Notifications

1. Telegram is the intended first notification channel.
2. Alert only after fare validation and deal evaluation.
3. Include route, dates, total price, currency, stops, provider, observation time, and booking link when available.
4. Avoid repeatedly sending the same unchanged deal.
5. Tests must never send real Telegram messages.

## 7. Reliability and security

1. Dry run must remain the default until live execution is explicitly enabled.
2. API credentials must be stored in environment secrets, never source code.
3. Provider errors must be recorded and surfaced.
4. Store timestamps in UTC.
5. Database access must follow least privilege and row level security.
6. Automated tests must not require paid API calls.

## 8. Acceptance criteria for the first usable release

1. Airport catalogue can be imported and queried.
2. Routes can be configured and expanded through nearby airport candidates.
3. Date search tasks can be generated without excessive duplicate requests.
4. At least one fare provider adapter returns normalized results.
5. Fare results pass validation before storage or alerting.
6. Each valid fare observation is retained with timestamp and provider identity.
7. Deal evaluation applies configurable thresholds.
8. Telegram alert formatting can be tested in dry run mode.
9. A scheduled worker can run safely with quota controls.
10. Logs, tests, and operational status make failures diagnosable.
