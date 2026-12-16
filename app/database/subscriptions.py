from collections.abc import Callable, Mapping
from typing import Any

from app.database.client import get_supabase_client


class SubscriptionRepository:
    """Repository for user route subscriptions and deal preferences."""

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

    def get_active_subscriptions(self) -> list[dict[str, Any]]:
        response = (
            self.supabase.table("user_subscriptions")
            .select("*")
            .eq("active", True)
            .execute()
        )
        return response.data or []


def filter_deals_for_subscription(
    deals: list[Mapping[str, Any]],
    subscription: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Filter evaluated/feasible deals matching a user's subscription criteria."""
    if not subscription.get("active", True):
        return []

    sub_origin = subscription.get("origin_code")
    sub_dest = subscription.get("destination_code")
    sub_cabin = subscription.get("preferred_cabin")
    max_price = subscription.get("max_price_inr")
    max_stops = subscription.get("max_stops")

    matched: list[dict[str, Any]] = []
    for deal in deals:
        if sub_origin and str(deal.get("origin_code", "")).upper() != str(sub_origin).upper():
            continue
        if sub_dest and str(deal.get("destination_code", "")).upper() != str(sub_dest).upper():
            continue
        if sub_cabin and str(deal.get("cabin", "")).upper() != str(sub_cabin).upper():
            continue
        if max_price is not None:
            price = deal.get("converted_amount", deal.get("total_price"))
            if price is None or float(price) > float(max_price):
                continue
        if max_stops is not None:
            stops = deal.get("total_stops")
            if stops is None or int(stops) > int(max_stops):
                continue
        matched.append(dict(deal))

    return matched
