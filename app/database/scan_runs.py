from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from app.database.client import get_supabase_client


class ScanRunRepository:
    """Repository managing scan lifecycle records and overlap locking."""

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

    def has_active_scan(
        self,
        *,
        stale_after_minutes: int = 30,
        now_utc: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Return an active non-stale ``running`` scan record if one exists."""
        if stale_after_minutes < 1:
            raise ValueError("stale_after_minutes must be at least 1")

        reference_now = now_utc or datetime.now(timezone.utc)
        cutoff = (reference_now - timedelta(minutes=stale_after_minutes)).isoformat()

        response = (
            self.supabase.table("scan_runs")
            .select("*")
            .eq("status", "running")
            .gte("started_at", cutoff)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return rows[0] if rows else None

    def mark_stale_scans_failed(
        self,
        *,
        stale_after_minutes: int = 30,
        now_utc: datetime | None = None,
    ) -> int:
        """Close abandoned ``running`` scans older than ``stale_after_minutes``."""
        if stale_after_minutes < 1:
            raise ValueError("stale_after_minutes must be at least 1")

        reference_now = now_utc or datetime.now(timezone.utc)
        cutoff = (reference_now - timedelta(minutes=stale_after_minutes)).isoformat()

        response = (
            self.supabase.table("scan_runs")
            .update(
                {
                    "status": "failed",
                    "finished_at": reference_now.isoformat(),
                    "error_message": "Marked failed: exceeded stale scan timeout",
                }
            )
            .eq("status", "running")
            .lt("started_at", cutoff)
            .execute()
        )
        return len(response.data or [])

    def create_scan(self, metadata: dict[str, Any] | None = None) -> str:
        """Insert a new ``running`` scan record and return its ``id``."""
        started_at = datetime.now(timezone.utc).isoformat()
        response = (
            self.supabase.table("scan_runs")
            .insert(
                {
                    "started_at": started_at,
                    "status": "running",
                    "routes_checked": 0,
                    "searches_performed": 0,
                    "fares_found": 0,
                    "metadata": metadata or {},
                }
            )
            .execute()
        )
        if not response.data:
            raise RuntimeError("Could not create scan record in Supabase")
        return str(response.data[0]["id"])

    def complete_scan(
        self,
        scan_id: str,
        *,
        routes_checked: int,
        searches_performed: int,
        fares_found: int,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Mark a scan as completed with final counts and metadata."""
        (
            self.supabase.table("scan_runs")
            .update(
                {
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "status": "completed",
                    "routes_checked": routes_checked,
                    "searches_performed": searches_performed,
                    "fares_found": fares_found,
                    "metadata": metadata or {},
                }
            )
            .eq("id", scan_id)
            .execute()
        )

    def fail_scan(
        self,
        scan_id: str,
        error_message: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Mark a scan as failed while preserving diagnostic metadata."""
        payload: dict[str, Any] = {
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "status": "failed",
            "error_message": error_message,
        }
        if metadata is not None:
            payload["metadata"] = metadata

        (
            self.supabase.table("scan_runs")
            .update(payload)
            .eq("id", scan_id)
            .execute()
        )
