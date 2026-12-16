from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest

from app.database.fare_observations import FareObservationRepository
from app.providers.schemas import ItinerarySegment, NormalizedFareOffer, utc_now
from app.services.fare_search import build_fare_search_tasks, deduplicate_offers


@dataclass
class InsertFakeResponse:
    data: list[dict[str, Any]]


class InsertFakeTable:
    def __init__(self, store: list[dict[str, Any]]) -> None:
        self._store = store
        self._op: str | None = None
        self._payload: list[dict[str, Any]] = []
        self._filters: list[tuple[str, Any]] = []
        self._limit: int | None = None

    def insert(self, rows: list[dict[str, Any]]) -> "InsertFakeTable":
        self._op = "insert"
        self._payload = [dict(r) for r in rows]
        return self

    def select(self, *_args: Any) -> "InsertFakeTable":
        self._op = "select"
        return self

    def eq(self, col: str, val: Any) -> "InsertFakeTable":
        self._filters.append((col, val))
        return self

    def order(self, *_args: Any, **_kwargs: Any) -> "InsertFakeTable":
        return self

    def limit(self, count: int) -> "InsertFakeTable":
        self._limit = count
        return self

    def execute(self) -> InsertFakeResponse:
        if self._op == "insert":
            self._store.extend(self._payload)
            return InsertFakeResponse(data=list(self._payload))

        matched = []
        for row in self._store:
            if all(row.get(col) == val for col, val in self._filters):
                matched.append(dict(row))
        matched.sort(key=lambda r: str(r.get("observed_at", "")), reverse=True)
        if self._limit is not None:
            matched = matched[: self._limit]
        return InsertFakeResponse(data=matched)


class InsertFakeSupabase:
    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {"fare_observations": []}

    def table(self, name: str) -> InsertFakeTable:
        self.tables.setdefault(name, [])
        return InsertFakeTable(self.tables[name])


def make_offer(
    offer_id: str,
    price: str,
    *,
    inbound_flight: str = "43",
) -> NormalizedFareOffer:
    return NormalizedFareOffer(
        provider="Amadeus",
        provider_offer_id=offer_id,
        origin_code="YYZ",
        destination_code="DEL",
        departure_date="2027-02-10",
        return_date="2027-02-24",
        trip_type="ROUND_TRIP",
        cabin="ECONOMY",
        passengers=1,
        total_price=Decimal(price),
        currency="INR",
        outbound_segments=(
            ItinerarySegment(
                origin="YYZ",
                destination="DEL",
                departure_at="2027-02-10T18:00:00Z",
                arrival_at="2027-02-11T22:00:00Z",
                marketing_carrier="AC",
                flight_number="42",
            ),
        ),
        inbound_segments=(
            ItinerarySegment(
                origin="DEL",
                destination="YYZ",
                departure_at="2027-02-24T02:00:00Z",
                arrival_at="2027-02-24T12:30:00Z",
                marketing_carrier="AC",
                flight_number=inbound_flight,
            ),
        ),
        observed_at=utc_now(),
    )


def test_fare_observation_repository_appends_history_without_overwriting():
    db = InsertFakeSupabase()
    repo = FareObservationRepository(supabase=db)

    first = make_offer("o1", "42000.00").to_observation_record(scan_id="scan-1")
    second = make_offer("o1", "39500.00").to_observation_record(scan_id="scan-2")

    repo.insert_observations([first], batch_size=1)
    repo.insert_observations([second], batch_size=1)

    stored = repo.get_observations_for_route("yyz", "del")
    assert len(stored) == 2
    assert {row["total_price"] for row in stored} == {42000.0, 39500.0}


def test_fare_observation_repository_validates_batch_size():
    repo = FareObservationRepository(supabase=InsertFakeSupabase())
    assert repo.insert_observations([]) == []
    with pytest.raises(ValueError, match="batch_size"):
        repo.insert_observations([{"x": 1}], batch_size=0)


def test_build_fare_search_tasks_prioritizes_and_bounds_queries():
    route_tasks = [
        {
            "origin_code": "YTZ",
            "destination_code": "DEL",
            "priority": 2,
            "alternate_distance_km": 19.2,
            "trip_type": "ROUND_TRIP",
            "date_start": "2027-02-01",
            "date_end": "2027-02-15",
            "min_trip_days": 7,
            "max_trip_days": 8,
            "passengers": 1,
            "cabin": "ECONOMY",
            "source_route_ids": ["r1"],
        },
        {
            "origin_code": "YYZ",
            "destination_code": "DEL",
            "priority": 1,
            "alternate_distance_km": 0.0,
            "trip_type": "ROUND_TRIP",
            "date_start": "2027-02-01",
            "date_end": "2027-02-15",
            "min_trip_days": 7,
            "max_trip_days": 8,
            "passengers": 1,
            "cabin": "ECONOMY",
            "source_route_ids": ["r1"],
        },
    ]

    planned = build_fare_search_tasks(
        route_tasks,
        max_searches_per_pair=2,
        max_total_searches=3,
    )

    assert len(planned) == 3
    assert planned[0].request.origin_code == "YYZ"
    assert planned[1].request.origin_code == "YYZ"
    assert planned[2].request.origin_code == "YTZ"


def test_deduplicate_offers_uses_outbound_and_inbound_segments():
    dup_high = make_offer("o-high", "43000.00", inbound_flight="43")
    dup_low = make_offer("o-low", "39000.00", inbound_flight="43")
    diff_inbound = make_offer("o-diff", "41000.00", inbound_flight="99")

    deduped, removed = deduplicate_offers([dup_high, dup_low, diff_inbound])

    assert removed == 1
    assert len(deduped) == 2
    prices = sorted(o.total_price for o in deduped)
    assert prices == [Decimal("39000.00"), Decimal("41000.00")]
