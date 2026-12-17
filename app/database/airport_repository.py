from collections.abc import Callable
from typing import Any

from app.database.client import get_supabase_client
from app.services.airport_classification import IATA_PATTERN
from app.services.airport_geo import calculate_bounding_boxes

DEFAULT_PAGE_SIZE = 500


class AirportRepository:
    """Read-only repository for the global airport catalogue and alternates."""

    def __init__(
        self,
        supabase: Any | None = None,
        client_factory: Callable[[], Any] = get_supabase_client,
    ) -> None:
        self._supabase = supabase
        self._client_factory = client_factory

    @property
    def supabase(self) -> Any:
        if self._supabase is None:
            self._supabase = self._client_factory()
        return self._supabase

    def get_by_source_id(self, source_record_id: int) -> dict[str, Any] | None:
        if isinstance(source_record_id, bool) or not isinstance(source_record_id, int):
            raise TypeError("source_record_id must be an integer")
        if source_record_id <= 0:
            raise ValueError("source_record_id must be positive")

        response = (
            self.supabase.table("airports")
            .select("*")
            .eq("source_record_id", source_record_id)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return rows[0] if rows else None

    def get_by_iata(self, iata_code: str) -> dict[str, Any] | None:
        code = iata_code.strip().upper()
        if not IATA_PATTERN.fullmatch(code):
            raise ValueError(f"Invalid IATA code: {iata_code!r}")

        response = (
            self.supabase.table("airports")
            .select("*")
            .eq("iata_code", code)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return rows[0] if rows else None

    def get_by_icao(self, icao_code: str) -> dict[str, Any] | None:
        code = icao_code.strip().upper()
        if len(code) != 4 or not code.isalnum():
            raise ValueError(f"Invalid ICAO code: {icao_code!r}")

        response = (
            self.supabase.table("airports")
            .select("*")
            .eq("icao_code", code)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return rows[0] if rows else None

    def get_by_ident(self, ident: str) -> dict[str, Any] | None:
        cleaned = ident.strip()
        if not cleaned:
            raise ValueError("ident cannot be empty")

        response = (
            self.supabase.table("airports")
            .select("*")
            .eq("ident", cleaned)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return rows[0] if rows else None

    def resolve_airport(self, identifier: str | int) -> dict[str, Any] | None:
        """Resolve an airport by source_record_id, IATA, ICAO, or ident."""
        if isinstance(identifier, bool):
            raise TypeError("identifier cannot be a boolean")
        if isinstance(identifier, int):
            return self.get_by_source_id(identifier)
        if not isinstance(identifier, str):
            raise TypeError("identifier must be a string or integer")

        raw = identifier.strip()
        if not raw:
            raise ValueError("Airport identifier cannot be empty")

        if raw.isdigit():
            match = self.get_by_source_id(int(raw))
            if match is not None:
                return match
            return self.get_by_ident(raw)

        upper = raw.upper()
        if IATA_PATTERN.fullmatch(upper):
            match = self.get_by_iata(upper)
            if match is not None:
                return match

        if len(upper) == 4 and upper.isalnum():
            match = self.get_by_icao(upper)
            if match is not None:
                return match

        match = self.get_by_ident(raw)
        if match is None and upper != raw:
            return self.get_by_ident(upper)
        return match

    def find_nearby_candidates(
        self,
        latitude: float,
        longitude: float,
        radius_km: float,
        *,
        scheduled_only: bool = True,
        airport_types: tuple[str, ...] | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        """
        Fetch airports within the geographic bounding boxes for ``radius_km``.

        Paginates deterministically by ``source_record_id`` and deduplicates
        records across pages and antimeridian-split boxes.
        """
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValueError("page_size must be a positive integer")

        boxes = calculate_bounding_boxes(latitude, longitude, radius_km)
        results: list[dict[str, Any]] = []
        seen_source_ids: set[int] = set()

        for box in boxes:
            offset = 0
            while True:
                query = (
                    self.supabase.table("airports")
                    .select("*")
                    .gte("latitude", box.min_lat)
                    .lte("latitude", box.max_lat)
                    .gte("longitude", box.min_lon)
                    .lte("longitude", box.max_lon)
                )
                if scheduled_only:
                    query = query.eq("scheduled_service", True)
                if airport_types:
                    query = query.in_("airport_type", list(airport_types))

                response = (
                    query.order("source_record_id")
                    .range(offset, offset + page_size - 1)
                    .execute()
                )
                rows = response.data or []
                if not rows:
                    break

                for row in rows:
                    source_id = row.get("source_record_id")
                    if source_id is not None and source_id in seen_source_ids:
                        continue
                    if source_id is not None:
                        seen_source_ids.add(source_id)
                    results.append(row)

                if len(rows) < page_size:
                    break
                offset += page_size

        return results

    def get_approved_alternates(
        self,
        primary_source_record_id: int,
    ) -> list[dict[str, Any]]:
        """Return approved alternate airport relationships for a primary airport."""
        if (
            isinstance(primary_source_record_id, bool)
            or not isinstance(primary_source_record_id, int)
            or primary_source_record_id <= 0
        ):
            raise ValueError("primary_source_record_id must be a positive integer")

        response = (
            self.supabase.table("airport_alternates")
            .select("*")
            .eq("primary_airport_id", primary_source_record_id)
            .eq("status", "approved")
            .order("distance_km")
            .execute()
        )
        return response.data or []

    def search_airports(
        self,
        query: str,
        *,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """
        Search airports worldwide by IATA code, name, or municipality.

        Returns IATA-coded commercial/scheduled airports ordered with exact IATA
        prefix matches first.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")

        cleaned = query.strip()
        if not cleaned:
            response = (
                self.supabase.table("airports")
                .select("source_record_id,iata_code,name,municipality,country_code,airport_type")
                .not_.is_("iata_code", "null")
                .eq("scheduled_service", True)
                .eq("airport_type", "large_airport")
                .order("iata_code")
                .limit(limit)
                .execute()
            )
            return response.data or []

        safe_q = cleaned.replace(",", " ").replace("%", "").strip()
        upper_q = safe_q.upper()
        pattern = f"%{safe_q}%"
        fetch_limit = min(50, limit * 3)

        response = (
            self.supabase.table("airports")
            .select("source_record_id,iata_code,name,municipality,country_code,airport_type")
            .not_.is_("iata_code", "null")
            .or_(
                f"iata_code.ilike.{pattern},name.ilike.{pattern},municipality.ilike.{pattern}"
            )
            .limit(fetch_limit)
            .execute()
        )
        rows = response.data or []

        def _rank(row: dict[str, Any]) -> tuple[int, int, str]:
            iata = str(row.get("iata_code") or "").upper()
            atype = str(row.get("airport_type") or "")
            if iata == upper_q:
                match_tier = 0
            elif iata.startswith(upper_q):
                match_tier = 1
            elif upper_q in str(row.get("municipality") or "").upper():
                match_tier = 2
            else:
                match_tier = 3

            type_tier = (
                0
                if atype == "large_airport"
                else 1
                if atype == "medium_airport"
                else 2
            )
            return (match_tier, type_tier, iata)

        rows.sort(key=_rank)
        return rows[:limit]
