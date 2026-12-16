from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from statistics import median
from typing import Any

from app.services.currency import ExchangeRateQuote, convert_amount


@dataclass(frozen=True)
class RoutePriceAnalytics:
    """Historical price distribution and trend analytics for one route."""

    origin_code: str
    destination_code: str
    target_currency: str
    sample_count: int
    min_price: float | None = None
    max_price: float | None = None
    avg_price: float | None = None
    median_price: float | None = None
    p25_price: float | None = None
    p75_price: float | None = None
    latest_price: float | None = None
    trend_direction: str = "insufficient_data"
    best_provider: str | None = None
    best_departure_month: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        raise ValueError("Cannot compute percentile of empty list")
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * pct
    low = int(pos)
    high = min(len(sorted_values) - 1, low + 1)
    frac = pos - low
    return sorted_values[low] * (1.0 - frac) + sorted_values[high] * frac


def analyze_route_price_history(
    origin_code: str,
    destination_code: str,
    observations: list[Mapping[str, Any]],
    *,
    target_currency: str = "INR",
    rate_lookup: Callable[[str, str], ExchangeRateQuote | None] | None = None,
) -> RoutePriceAnalytics:
    """Compute distribution, trend, best provider, and cheapest month from history."""
    origin = origin_code.strip().upper()
    dest = destination_code.strip().upper()
    target = target_currency.strip().upper()

    parsed: list[tuple[str, float, str, str]] = []
    for row in observations:
        raw_price = row.get("total_price")
        raw_curr = row.get("currency")
        if raw_price is None or not raw_curr:
            continue
        try:
            conv = convert_amount(
                raw_price,
                str(raw_curr),
                target,
                rate_lookup=rate_lookup,
            )
        except Exception:
            continue

        obs_at = str(row.get("observed_at") or "")
        provider = str(row.get("provider") or "Unknown")
        dep_month = str(row.get("departure_date") or "")[:7]
        parsed.append((obs_at, float(conv.converted_amount), provider, dep_month))

    if not parsed:
        return RoutePriceAnalytics(
            origin_code=origin,
            destination_code=dest,
            target_currency=target,
            sample_count=0,
        )

    parsed.sort(key=lambda item: item[0])
    chronological_prices = [item[1] for item in parsed]
    sorted_prices = sorted(chronological_prices)

    if len(chronological_prices) >= 4:
        mid = len(chronological_prices) // 2
        early_avg = sum(chronological_prices[:mid]) / mid
        recent_avg = sum(chronological_prices[mid:]) / (len(chronological_prices) - mid)
        change_ratio = (recent_avg - early_avg) / early_avg if early_avg > 0 else 0.0
        if change_ratio <= -0.05:
            trend = "falling"
        elif change_ratio >= 0.05:
            trend = "rising"
        else:
            trend = "stable"
    else:
        trend = "insufficient_data"

    provider_prices: dict[str, list[float]] = defaultdict(list)
    month_prices: dict[str, list[float]] = defaultdict(list)
    for _, price, provider, dep_month in parsed:
        provider_prices[provider].append(price)
        if len(dep_month) == 7:
            month_prices[dep_month].append(price)

    best_provider = min(
        provider_prices.items(),
        key=lambda kv: (sum(kv[1]) / len(kv[1]), kv[0]),
    )[0]
    best_month = (
        min(
            month_prices.items(),
            key=lambda kv: (sum(kv[1]) / len(kv[1]), kv[0]),
        )[0]
        if month_prices
        else None
    )

    return RoutePriceAnalytics(
        origin_code=origin,
        destination_code=dest,
        target_currency=target,
        sample_count=len(sorted_prices),
        min_price=round(sorted_prices[0], 2),
        max_price=round(sorted_prices[-1], 2),
        avg_price=round(sum(sorted_prices) / len(sorted_prices), 2),
        median_price=round(float(median(sorted_prices)), 2),
        p25_price=round(_percentile(sorted_prices, 0.25), 2),
        p75_price=round(_percentile(sorted_prices, 0.75), 2),
        latest_price=round(chronological_prices[-1], 2),
        trend_direction=trend,
        best_provider=best_provider,
        best_departure_month=best_month,
    )
