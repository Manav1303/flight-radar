# API and Provider Integrations

## 1. Current and intended integrations

| Integration | Purpose | Current status |
|---|---|---|
| Supabase API | Read and write application data | In use |
| Supabase RPC | Atomic provider quota reservation | In use |
| OurAirports CSV | Import airport reference data | Used successfully |
| Amadeus APIs | Flight search provider candidate | Isolated `AmadeusAdapter` implemented & mocked-tested; `enabled=False` / `live_enabled=False` by default until credentials & live quota verified |
| Duffel API | Flight offer provider candidate | Isolated `DuffelAdapter` implemented & mocked-tested (`live_enabled=False` by default); disabled in `create_provider_manager()` |
| IgnAv | Provider option researched | Not confirmed integrated |
| Telegram Bot API | Deal notifications | Intended; live delivery not verified |

## 2. OurAirports

Dataset URL:

https://davidmegginson.github.io/ourairports-data/airports.csv

The importer validates the CSV before writes, maps source fields, and upserts in batches. The full 86,551 record import was completed.

The data is suitable for airport identity and geographic reference. It is not a live flight schedule or fare source.

## 3. Amadeus

The environment template includes:

```env
AMADEUS_API_KEY=
AMADEUS_API_SECRET=
AMADEUS_ENV=test
```

The presence of these variables does not mean the provider is active. Before enabling it:

1. Verify account access and current API product permissions.
2. Verify the exact endpoint and current request limits.
3. Confirm whether the selected product returns the required fare and itinerary fields.
4. Implement an isolated adapter.
5. Normalize responses.
6. Add mocked tests.
7. Reserve quota before requests.
8. Keep production calls disabled until explicitly approved.

## 4. Duffel and IgnAv

Duffel was previously identified as a provider candidate but is not to be treated as active without verifying adapter code, credentials, and a successful controlled test.

IgnAv was evaluated during research. It is not an integrated source unless an adapter exists and passes tests.

## 5. Telegram

The environment template has `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

The future Alert Agent should:

1. Format the validated deal.
2. Deduplicate repeated alerts.
3. Support dry run output.
4. Send only when explicitly enabled.
5. Record delivery success or failure.

## 6. Provider adapter contract

Each provider adapter should expose a consistent interface and normalize provider-specific data into a shared schema.

Expected concerns:

1. Authentication.
2. Request and response models.
3. Timeouts.
4. Rate limits.
5. Retryable and non-retryable errors.
6. Quota reservation.
7. Provider request identifiers.
8. Raw response retention policy.
9. Currency and price fields.
10. Booking link semantics.

## 7. Provider selection principles

Do not select a provider only because it advertises a low monthly price or many requests. Compare:

1. Coverage of target routes and airlines.
2. Return fare support.
3. Date flexibility.
4. Currency and tax transparency.
5. Booking link availability.
6. API stability.
7. Rate limits and commercial terms.
8. Cost per useful search.
9. Data freshness.
10. Ability to verify a fare.

No provider should be described as covering the entire global market without evidence.
