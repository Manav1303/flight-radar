from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from app.database.client import get_supabase_client


class AlertRepository:
    """Repository for alert deduplication and delivery status tracking."""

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

    def has_recent_alert(
        self,
        dedup_key: str,
        *,
        cooldown_hours: int = 24,
        statuses: tuple[str, ...] = ("sent",),
    ) -> bool:
        """Return True if a matching alert was already recorded within cooldown."""
        if not dedup_key.strip():
            raise ValueError("dedup_key cannot be empty")
        if isinstance(cooldown_hours, bool) or cooldown_hours < 0:
            raise ValueError("cooldown_hours must be a non-negative integer")

        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=cooldown_hours)
        ).isoformat()

        response = (
            self.supabase.table("alert_notifications")
            .select("id")
            .eq("dedup_key", dedup_key)
            .in_("status", list(statuses))
            .gte("created_at", cutoff)
            .limit(1)
            .execute()
        )
        return bool(response.data)

    def record_alert(self, record: dict[str, Any]) -> dict[str, Any]:
        """Persist an alert notification status record."""
        response = (
            self.supabase.table("alert_notifications")
            .insert(record)
            .execute()
        )
        rows = response.data or []
        return rows[0] if rows else dict(record)
