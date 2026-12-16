# Database and Data Model

## 1. Current database

Supabase hosted PostgreSQL is the current persistence layer. The Python application uses the Supabase client. Table operations use the Supabase API, and quota reservation uses an RPC function.

## 2. Known application tables

| Table | Purpose |
|---|---|
| `flight_routes` | Configured routes to monitor |
| `scan_runs` | Scan execution records and status |
| `provider_usage` | Provider quota usage |
| `fare_observations` | Timestamped fare observations |
| `airports` | Global airport reference catalogue |
| `airport_alternates` | Candidate or approved airport relationships |
| `alert_notifications` | Alert deduplication keys and delivery status history |
| `user_subscriptions` | User route subscriptions and alert preferences |

The first four tables were part of the original application database design. The airport tables were added by the global airport catalogue migration.

## 3. Airport catalogue

Source: OurAirports global `airports.csv`.

Import results verified in Supabase:

| Metric | Imported result |
|---|---:|
| Total records | 86,551 |
| Unique source IDs | 86,551 |
| Records with IATA | 9,052 |
| Unique IATA codes | 9,052 |
| Scheduled service records | 4,341 |
| Countries | 247 |
| Airport types | 7 |

The source contains 19 columns and does not provide a timezone column. Do not assume timezone is available from this dataset.

## 4. Airport schema design

`airports` uses `source_record_id` as the stable primary key. IATA and ICAO codes are optional. IATA is unique when present. Coordinates have range constraints. The table records source and import timestamps.

`airport_alternates` stores a relationship between two airport source IDs. It includes distance, discovery method, status, source, notes, and timestamps. Status values include pending, approved, and rejected.

Geographic discovery should create candidates, not automatically mark them approved.

## 5. Quota reservation

The Python quota module calls the Supabase RPC function `consume_provider_quota`. It passes provider, endpoint, UTC monthly period, request limit, and estimated cost. The database function is intended to reserve quota atomically.

Do not make a provider request before quota reservation succeeds.

## 6. Data integrity rules

1. Store observation timestamps in UTC.
2. Keep original currency and price.
3. Preserve historical fare observations.
4. Do not overwrite an earlier fare observation when a new price appears.
5. Store provider identity.
6. Store itinerary segments for outbound and inbound journeys.
7. Store booking URL only when the provider supplies one.
8. Record currency conversion source and timestamp if converting.
9. Distinguish airport geographic proximity from actual flight availability.
10. Use migrations for schema changes.

## 7. Security

Row level security is enabled for airport tables. Access is restricted to the service role in the current migration. The service role key must never be exposed in client applications or committed to Git.

## 8. Next data model work

Before the Fare Agent is considered complete, define and test a normalized itinerary model. It should represent:

1. Provider and provider offer identifier.
2. Total amount and currency.
3. Outbound and inbound segments.
4. Marketing and operating carriers when available.
5. Departure and arrival airport codes.
6. Departure and arrival timestamps.
7. Stop count and connection details.
8. Booking URL when supplied.
9. Observation timestamp.
10. Raw payload reference or controlled raw payload storage.
11. Validation status and reason.
12. Currency conversion metadata where relevant.
