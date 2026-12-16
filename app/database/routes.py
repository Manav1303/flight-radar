from collections.abc import Callable
from typing import Any

from app.database.client import get_supabase_client


class RouteRepository:
    """Read-only repository for configured monitored routes."""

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

    def get_active_routes(self) -> list[dict[str, Any]]:
        """Fetch all active flight routes from Supabase."""
        response = (
            self.supabase.table("flight_routes")
            .select("*")
            .eq("active", True)
            .order("destination_code")
            .execute()
        )
        return response.data or []


def get_active_routes() -> list[dict[str, Any]]:
    """Fetch all active flight routes from Supabase."""
    return RouteRepository().get_active_routes()
