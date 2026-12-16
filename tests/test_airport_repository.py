from dataclasses import dataclass
from typing import Any

import pytest

from app.database.airport_repository import AirportRepository


@dataclass
class FakeResponse:
    data: list[dict[str, Any]]


class FakeQuery:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = list(rows)
        self._filters: list[tuple[str, str, Any]] = []
        self._order_col: str | None = None
        self._limit: int | None = None
        self._range: tuple[int, int] | None = None

    def select(self, *_args: Any) -> "FakeQuery":
        return self

    def eq(self, column: str, value: Any) -> "FakeQuery":
        self._filters.append(("eq", column, value))
        return self

    def gte(self, column: str, value: Any) -> "FakeQuery":
        self._filters.append(("gte", column, value))
        return self

    def lte(self, column: str, value: Any) -> "FakeQuery":
        self._filters.append(("lte", column, value))
        return self

    def in_(self, column: str, values: list[Any]) -> "FakeQuery":
        self._filters.append(("in", column, set(values)))
        return self

    def order(self, column: str) -> "FakeQuery":
        self._order_col = column
        return self

    def limit(self, count: int) -> "FakeQuery":
        self._limit = count
        return self

    def range(self, start: int, end: int) -> "FakeQuery":
        self._range = (start, end)
        return self

    def execute(self) -> FakeResponse:
        matched = []
        for row in self._rows:
            ok = True
            for op, col, target in self._filters:
                val = row.get(col)
                if op == "eq" and val != target:
                    ok = False
                elif op == "gte" and (val is None or val < target):
                    ok = False
                elif op == "lte" and (val is None or val > target):
                    ok = False
                elif op == "in" and val not in target:
                    ok = False
                if not ok:
                    break
            if ok:
                matched.append(dict(row))

        if self._order_col:
            matched.sort(key=lambda r: (r.get(self._order_col) is None, r.get(self._order_col)))

        if self._range is not None:
            start, end = self._range
            matched = matched[start : end + 1]
        elif self._limit is not None:
            matched = matched[: self._limit]

        return FakeResponse(data=matched)


class FakeSupabaseClient:
    def __init__(self, tables: dict[str, list[dict[str, Any]]]) -> None:
        self._tables = tables
        self.calls: list[str] = []

    def table(self, name: str) -> FakeQuery:
        self.calls.append(name)
        return FakeQuery(self._tables.get(name, []))


def sample_airports() -> list[dict[str, Any]]:
    return [
        {
            "source_record_id": 1934,
            "ident": "CYYZ",
            "airport_type": "large_airport",
            "name": "Toronto Pearson International Airport",
            "latitude": 43.6777,
            "longitude": -79.6248,
            "scheduled_service": True,
            "iata_code": "YYZ",
            "icao_code": "CYYZ",
            "country_code": "CA",
        },
        {
            "source_record_id": 1941,
            "ident": "CYTZ",
            "airport_type": "medium_airport",
            "name": "Billy Bishop Toronto City Airport",
            "latitude": 43.6275,
            "longitude": -79.3962,
            "scheduled_service": True,
            "iata_code": "YTZ",
            "icao_code": "CYTZ",
            "country_code": "CA",
        },
        {
            "source_record_id": 1945,
            "ident": "CYHM",
            "airport_type": "medium_airport",
            "name": "John C. Munro Hamilton International Airport",
            "latitude": 43.1736,
            "longitude": -79.9350,
            "scheduled_service": True,
            "iata_code": "YHM",
            "icao_code": "CYHM",
            "country_code": "CA",
        },
        {
            "source_record_id": 1950,
            "ident": "CYKF",
            "airport_type": "medium_airport",
            "name": "Region of Waterloo International Airport",
            "latitude": 43.4608,
            "longitude": -80.3786,
            "scheduled_service": True,
            "iata_code": "YKF",
            "icao_code": "CYKF",
            "country_code": "CA",
        },
        {
            "source_record_id": 1955,
            "ident": "CZBA",
            "airport_type": "small_airport",
            "name": "Burlington Executive Airport",
            "latitude": 43.4417,
            "longitude": -79.8503,
            "scheduled_service": False,
            "iata_code": None,
            "icao_code": "CZBA",
            "country_code": "CA",
        },
        {
            "source_record_id": 3431,
            "ident": "KBUF",
            "airport_type": "large_airport",
            "name": "Buffalo Niagara International Airport",
            "latitude": 42.9405,
            "longitude": -78.7322,
            "scheduled_service": True,
            "iata_code": "BUF",
            "icao_code": "KBUF",
            "country_code": "US",
        },
    ]


def test_resolve_airport_supports_iata_icao_ident_and_source_id():
    repo = AirportRepository(supabase=FakeSupabaseClient({"airports": sample_airports()}))

    assert repo.resolve_airport("yyz")["source_record_id"] == 1934
    assert repo.resolve_airport("CYYZ")["iata_code"] == "YYZ"
    assert repo.resolve_airport(1941)["iata_code"] == "YTZ"
    assert repo.resolve_airport("1945")["iata_code"] == "YHM"
    assert repo.resolve_airport("ZZZ") is None


def test_resolve_airport_rejects_invalid_identifiers():
    repo = AirportRepository(supabase=FakeSupabaseClient({"airports": []}))

    with pytest.raises(ValueError):
        repo.resolve_airport("   ")
    with pytest.raises(TypeError):
        repo.resolve_airport(True)  # type: ignore[arg-type]


def test_find_nearby_candidates_paginates_and_filters_scheduled():
    repo = AirportRepository(supabase=FakeSupabaseClient({"airports": sample_airports()}))

    # 5 scheduled airports in Southern Ontario / Buffalo region; page_size=2 forces 3 pages
    candidates = repo.find_nearby_candidates(
        43.6777,
        -79.6248,
        150.0,
        scheduled_only=True,
        page_size=2,
    )

    ids = [row["source_record_id"] for row in candidates]
    assert ids == [1934, 1941, 1945, 1950, 3431]
    assert 1955 not in ids


def test_find_nearby_candidates_deduplicates_across_antimeridian_boxes():
    antimeridian_airports = [
        {
            "source_record_id": 9001,
            "ident": "NFNA",
            "airport_type": "large_airport",
            "name": "Nausori International",
            "latitude": -18.0433,
            "longitude": 178.5590,
            "scheduled_service": True,
            "iata_code": "SUV",
        },
        {
            "source_record_id": 9002,
            "ident": "NFTV",
            "airport_type": "medium_airport",
            "name": "Vava'u International",
            "latitude": -18.5853,
            "longitude": -173.9620,
            "scheduled_service": True,
            "iata_code": "VAV",
        },
        # Airport right on +/-180 could appear in both boxes if queried inclusively
        {
            "source_record_id": 9003,
            "ident": "AT180",
            "airport_type": "medium_airport",
            "name": "Antimeridian Test",
            "latitude": -18.0,
            "longitude": 180.0,
            "scheduled_service": True,
            "iata_code": "AAA",
        },
        {
            "source_record_id": 9004,
            "ident": "AT-180",
            "airport_type": "medium_airport",
            "name": "Antimeridian West Test",
            "latitude": -18.0,
            "longitude": -180.0,
            "scheduled_service": True,
            "iata_code": "BBB",
        },
    ]

    class OverlappingFakeClient(FakeSupabaseClient):
        def table(self, name: str) -> FakeQuery:
            # Force duplicate rows across pages/boxes by ignoring range deduplication check
            return super().table(name)

    repo = AirportRepository(supabase=OverlappingFakeClient({"airports": antimeridian_airports}))
    candidates = repo.find_nearby_candidates(
        -18.0,
        179.5,
        250.0,
        scheduled_only=True,
        page_size=1,
    )
    ids = [row["source_record_id"] for row in candidates]
    assert len(ids) == len(set(ids))
    assert 9001 in ids
    assert 9003 in ids


def test_find_nearby_candidates_deduplicates_duplicate_rows_across_pages():
    duplicate_rows = [sample_airports()[0], sample_airports()[0], sample_airports()[1]]
    repo = AirportRepository(supabase=FakeSupabaseClient({"airports": duplicate_rows}))

    candidates = repo.find_nearby_candidates(
        43.6777,
        -79.6248,
        50.0,
        page_size=1,
    )
    assert [row["source_record_id"] for row in candidates] == [1934, 1941]


def test_get_approved_alternates_filters_to_approved_status():
    tables = {
        "airport_alternates": [
            {
                "id": "1",
                "primary_airport_id": 1934,
                "alternate_airport_id": 1941,
                "distance_km": 20.5,
                "status": "approved",
            },
            {
                "id": "2",
                "primary_airport_id": 1934,
                "alternate_airport_id": 1945,
                "distance_km": 61.3,
                "status": "pending",
            },
            {
                "id": "3",
                "primary_airport_id": 1934,
                "alternate_airport_id": 3431,
                "distance_km": 109.1,
                "status": "rejected",
            },
        ]
    }
    repo = AirportRepository(supabase=FakeSupabaseClient(tables))

    approved = repo.get_approved_alternates(1934)
    assert len(approved) == 1
    assert approved[0]["alternate_airport_id"] == 1941
