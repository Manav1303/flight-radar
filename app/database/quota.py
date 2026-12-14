from datetime import date
from decimal import Decimal

from app.database.client import get_supabase_client


def consume_quota(
    provider: str,
    endpoint: str,
    request_limit: int | None = None,
    estimated_cost: Decimal = Decimal("0"),
) -> bool:
    """
    Atomically reserve one API request in Supabase.

    Returns True if quota is available and consumed.
    Returns False if the configured quota is exhausted.
    """
    if request_limit is not None and request_limit < 0:
        raise ValueError("request_limit cannot be negative")

    today = date.today()
    period_start = today.replace(day=1)

    # Calculate the final day of the current calendar month.
    if today.month == 12:
        next_month = date(today.year + 1, 1, 1)
    else:
        next_month = date(today.year, today.month + 1, 1)

    period_end = date.fromordinal(next_month.toordinal() - 1)

    supabase = get_supabase_client()

    response = supabase.rpc(
        "consume_provider_quota",
        {
            "p_provider": provider,
            "p_endpoint": endpoint,
            "p_period_start": period_start.isoformat(),
            "p_period_end": period_end.isoformat(),
            "p_request_limit": request_limit,
            "p_estimated_cost": float(estimated_cost),
        },
    ).execute()

    return bool(response.data)
