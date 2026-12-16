
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.database.client import get_supabase_client


def consume_quota(
    provider: str,
    endpoint: str,
    request_limit: int | None = None,
    estimated_cost: Decimal = Decimal("0"),
) -> bool:
    """Atomically reserve one provider API request."""

    if not provider.strip() or not endpoint.strip():
        raise ValueError("Provider and endpoint are required")

    if request_limit is not None and request_limit < 0:
        raise ValueError("request_limit cannot be negative")

    cost = Decimal(str(estimated_cost))

    if not cost.is_finite() or cost < 0:
        raise ValueError("estimated_cost must be finite and nonnegative")

    today = datetime.now(timezone.utc).date()
    period_start = today.replace(day=1)

    if today.month == 12:
        next_month = today.replace(
            year=today.year + 1,
            month=1,
            day=1,
        )
    else:
        next_month = today.replace(
            month=today.month + 1,
            day=1,
        )

    period_end = next_month - timedelta(days=1)

    supabase = get_supabase_client()

    response = supabase.rpc(
        "consume_provider_quota",
        {
            "p_provider": provider,
            "p_endpoint": endpoint,
            "p_period_start": period_start.isoformat(),
            "p_period_end": period_end.isoformat(),
            "p_request_limit": request_limit,
            "p_estimated_cost": float(cost),
        },
    ).execute()

    return bool(response.data)


def get_quota_usage(
    supabase: Any | None = None,
    *,
    period_start: date | None = None,
) -> list[dict[str, Any]]:
    """Fetch provider quota usage records for the active or specified UTC month."""
    client = supabase or get_supabase_client()
    target_start = period_start or datetime.now(timezone.utc).date().replace(day=1)
    response = (
        client.table("provider_usage")
        .select("*")
        .eq("period_start", target_start.isoformat())
        .order("provider")
        .execute()
    )
    return response.data or []
