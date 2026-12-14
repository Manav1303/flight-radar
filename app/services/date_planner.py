from datetime import date, timedelta
from typing import Iterator


def generate_date_pairs(route: dict) -> Iterator[dict]:
    start = date.fromisoformat(route["date_start"])
    end = date.fromisoformat(route["date_end"])

    min_days = int(route["min_trip_days"])
    max_days = int(route["max_trip_days"])

    if min_days < 1 or max_days < min_days:
        raise ValueError("Invalid trip-duration settings")

    departure = start

    while departure <= end:
        for duration in range(min_days, max_days + 1):
            returning = departure + timedelta(days=duration)

            if returning <= end:
                yield {
                    "origin": route["origin_code"],
                    "destination": route["destination_code"],
                    "departure_date": departure.isoformat(),
                    "return_date": returning.isoformat(),
                    "trip_days": duration,
                    "cabin": route["cabin"],
                    "passengers": route["passengers"],
                }

        departure += timedelta(days=1)


def count_date_pairs(route: dict) -> int:
    return sum(1 for _ in generate_date_pairs(route))


def plan_routes(routes: list[dict]) -> dict:
    summaries = []
    total = 0

    for route in routes:
        count = count_date_pairs(route)
        total += count

        summaries.append({
            "origin": route["origin_code"],
            "destination": route["destination_code"],
            "date_pairs": count,
        })

    return {
        "routes": summaries,
        "total_date_pairs": total,
    }
