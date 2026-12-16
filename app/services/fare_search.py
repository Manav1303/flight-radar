from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any

from app.providers.schemas import NormalizedFareOffer, ProviderSearchRequest
from app.services.date_planner import generate_date_pairs


@dataclass(frozen=True)
class PlannedFareSearch:
    """Single prioritized, deduplicated fare-provider query unit."""

    request: ProviderSearchRequest
    priority: int
    is_primary_pair: bool
    source_route_id: str | None = None


def _iter_one_way_dates(task: Mapping[str, Any]) -> Iterable[dict[str, Any]]:
    start = date.fromisoformat(str(task["date_start"]))
    end = date.fromisoformat(str(task["date_end"]))
    current = start
    while current <= end:
        yield {
            "origin": task["origin_code"],
            "destination": task["destination_code"],
            "departure_date": current.isoformat(),
            "return_date": None,
            "cabin": task.get("cabin", "ECONOMY"),
            "passengers": int(task.get("passengers", 1)),
        }
        current += timedelta(days=1)


def build_fare_search_tasks(
    route_tasks: list[Mapping[str, Any]],
    *,
    currency: str | None = None,
    max_results_per_search: int = 20,
    non_stop: bool = False,
    max_searches_per_pair: int | None = None,
    max_total_searches: int | None = 25,
) -> list[PlannedFareSearch]:
    """
    Expand prioritized ``RoutePairTask`` dicts into bounded, deduplicated
    ``PlannedFareSearch`` requests.
    """
    for name, val in (
        ("max_results_per_search", max_results_per_search),
        ("max_searches_per_pair", max_searches_per_pair),
        ("max_total_searches", max_total_searches),
    ):
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 1):
            raise ValueError(f"{name} must be a positive integer")

    sorted_tasks = sorted(
        route_tasks,
        key=lambda t: (
            int(t.get("priority", 99)),
            float(t.get("alternate_distance_km", 0.0)),
            str(t.get("origin_code", "")),
            str(t.get("destination_code", "")),
            str(t.get("date_start", "")),
        ),
    )

    planned: list[PlannedFareSearch] = []
    seen_keys: set[tuple[Any, ...]] = set()

    for task in sorted_tasks:
        trip_type = str(task.get("trip_type", "ROUND_TRIP")).strip().upper()
        if trip_type == "ONE_WAY":
            pair_iter = _iter_one_way_dates(task)
        else:
            pair_iter = generate_date_pairs(dict(task))

        source_ids = task.get("source_route_ids") or ()
        primary_route_id = str(source_ids[0]) if source_ids else None
        priority = int(task.get("priority", 1))
        is_primary = bool(task.get("is_primary_pair", priority == 1))

        added_for_pair = 0
        for date_pair in pair_iter:
            if (
                max_searches_per_pair is not None
                and added_for_pair >= max_searches_per_pair
            ):
                break
            if (
                max_total_searches is not None
                and len(planned) >= max_total_searches
            ):
                return planned

            req = ProviderSearchRequest(
                origin_code=str(date_pair["origin"]),
                destination_code=str(date_pair["destination"]),
                departure_date=str(date_pair["departure_date"]),
                return_date=(
                    str(date_pair["return_date"])
                    if date_pair.get("return_date") is not None
                    else None
                ),
                cabin=str(date_pair.get("cabin", "ECONOMY")),
                passengers=int(date_pair.get("passengers", 1)),
                currency=currency,
                max_results=max_results_per_search,
                non_stop=non_stop,
            )
            dedup_key = (
                req.origin_code,
                req.destination_code,
                req.departure_date,
                req.return_date,
                req.cabin,
                req.passengers,
                req.currency,
                req.non_stop,
            )
            if dedup_key in seen_keys:
                continue

            seen_keys.add(dedup_key)
            planned.append(
                PlannedFareSearch(
                    request=req,
                    priority=priority,
                    is_primary_pair=is_primary,
                    source_route_id=primary_route_id,
                )
            )
            added_for_pair += 1

    return planned


def deduplicate_offers(
    offers: Iterable[NormalizedFareOffer],
) -> tuple[list[NormalizedFareOffer], int]:
    """
    Deduplicate offers within a single scan using normalized ``itinerary_key``.

    When equivalent itineraries appear multiple times in the same scan, retains
    the lowest-priced offer and counts duplicates removed.
    """
    best_by_key: dict[str, NormalizedFareOffer] = {}
    duplicates_removed = 0

    for offer in offers:
        key = offer.itinerary_key
        if key not in best_by_key:
            best_by_key[key] = offer
            continue

        duplicates_removed += 1
        existing = best_by_key[key]
        if offer.currency == existing.currency and offer.total_price < existing.total_price:
            best_by_key[key] = offer

    return list(best_by_key.values()), duplicates_removed


def serialize_offer(
    offer: NormalizedFareOffer,
    *,
    source_route_id: str | None = None,
) -> dict[str, Any]:
    """Convert a ``NormalizedFareOffer`` into a JSON-serializable context dict."""
    return {
        "provider": offer.provider,
        "provider_offer_id": offer.provider_offer_id,
        "source_route_id": source_route_id,
        "origin_code": offer.origin_code,
        "destination_code": offer.destination_code,
        "departure_date": offer.departure_date,
        "return_date": offer.return_date,
        "trip_type": offer.trip_type,
        "cabin": offer.cabin,
        "passengers": offer.passengers,
        "total_price": float(offer.total_price),
        "total_price_str": str(offer.total_price),
        "currency": offer.currency,
        "outbound_stops": offer.outbound_stops,
        "inbound_stops": offer.inbound_stops,
        "total_stops": offer.total_stops,
        "outbound_segments": [asdict(seg) for seg in offer.outbound_segments],
        "inbound_segments": [asdict(seg) for seg in offer.inbound_segments],
        "booking_url": offer.booking_url,
        "provider_verified": offer.provider_verified,
        "independent_booking_verified": offer.independent_booking_verified,
        "observed_at": offer.observed_at.isoformat(),
        "itinerary_key": offer.itinerary_key,
        "raw_payload": offer.raw_payload,
    }
