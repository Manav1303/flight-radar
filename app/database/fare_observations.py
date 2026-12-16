from collections.abc import Callable
from typing import Any

from app.database.client import get_supabase_client

DEFAULT_INSERT_BATCH_SIZE = 200


class FareObservationRepository:
    """Append-only repository for timestamped fare observations."""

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

    def insert_observations(
        self,
        records: list[dict[str, Any]],
        *,
        batch_size: int = DEFAULT_INSERT_BATCH_SIZE,
    ) -> list[dict[str, Any]]:
        """
        Append valid fare observations to ``fare_observations``.

        Never updates or overwrites earlier observations so historical price
        series remain intact.
        """
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise ValueError("batch_size must be a positive integer")
        if not records:
            return []

        inserted: list[dict[str, Any]] = []
        for idx in range(0, len(records), batch_size):
            batch = records[idx : idx + batch_size]
            response = (
                self.supabase.table("fare_observations")
                .insert(batch)
                .execute()
            )
            inserted.extend(response.data or [])
        return inserted

    def get_observations_for_route(
        self,
        origin_code: str,
        destination_code: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Fetch recent historical fare observations for a normalized route pair."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")

        origin = origin_code.strip().upper()
        destination = destination_code.strip().upper()
        response = (
            self.supabase.table("fare_observations")
            .select("*")
            .eq("origin_code", origin)
            .eq("destination_code", destination)
            .order("observed_at", desc=True)
            .limit(limit)
            .execute()
        )
        return response.data or []
