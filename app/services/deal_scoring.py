from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from decimal import Decimal
from enum import Enum
from statistics import median
from typing import Any

from app.providers.schemas import CURRENCY_PATTERN
from app.services.currency import ExchangeRateQuote, convert_amount


class DealTier(str, Enum):
    STRONG = "strong"
    OPPORTUNITY = "opportunity"
    WATCH = "watch"
    NOT_A_DEAL = "not_a_deal"


@dataclass(frozen=True)
class DealThresholds:
    """Configurable price thresholds for evaluating fare deals."""

    target_currency: str = "INR"
    strong_threshold: Decimal = Decimal("40000")
    opportunity_threshold: Decimal = Decimal("45000")

    def __post_init__(self) -> None:
        currency = self.target_currency.strip().upper()
        if not CURRENCY_PATTERN.fullmatch(currency):
            raise ValueError(f"Invalid target_currency: {self.target_currency!r}")
        object.__setattr__(self, "target_currency", currency)

        strong = Decimal(str(self.strong_threshold))
        opportunity = Decimal(str(self.opportunity_threshold))
        if not strong.is_finite() or not opportunity.is_finite():
            raise ValueError("Thresholds must be finite numbers")
        if strong <= 0 or opportunity < strong:
            raise ValueError(
                "Thresholds must satisfy 0 < strong_threshold <= opportunity_threshold"
            )
        object.__setattr__(self, "strong_threshold", strong)
        object.__setattr__(self, "opportunity_threshold", opportunity)


def parse_deal_thresholds(raw: Mapping[str, Any] | None) -> DealThresholds:
    """Build ``DealThresholds`` from configuration mapping."""
    if raw is None:
        return DealThresholds()
    if not isinstance(raw, Mapping):
        raise ValueError("thresholds must be a mapping")
    return DealThresholds(
        target_currency=str(raw.get("target_currency", "INR")),
        strong_threshold=Decimal(str(raw.get("strong_threshold", "40000"))),
        opportunity_threshold=Decimal(str(raw.get("opportunity_threshold", "45000"))),
    )


@dataclass(frozen=True)
class HistoricalComparison:
    """Summary of current converted price against past observations."""

    sample_count: int
    historical_min: float | None = None
    historical_median: float | None = None
    historical_avg: float | None = None
    pct_below_median: float | None = None
    is_new_historical_low: bool = False


def compare_with_history(
    current_amount: Decimal,
    target_currency: str,
    historical_rows: list[Mapping[str, Any]],
    *,
    cabin: str | None = None,
    passengers: int | None = None,
    rate_lookup: Callable[[str, str], ExchangeRateQuote | None] | None = None,
) -> HistoricalComparison:
    """Compare a current fare against historical observations for the same route."""
    comparable_prices: list[float] = []

    for row in historical_rows:
        if cabin and str(row.get("cabin", "")).upper() != cabin.upper():
            continue
        if passengers is not None and row.get("passengers") not in (None, passengers):
            continue

        raw_price = row.get("total_price")
        raw_curr = row.get("currency")
        if raw_price is None or not raw_curr:
            continue

        try:
            conv = convert_amount(
                raw_price,
                str(raw_curr),
                target_currency,
                rate_lookup=rate_lookup,
            )
            comparable_prices.append(float(conv.converted_amount))
        except Exception:
            # Skip historical rows whose currency lacks a timestamped rate
            continue

    if not comparable_prices:
        return HistoricalComparison(sample_count=0)

    hist_min = min(comparable_prices)
    hist_med = float(median(comparable_prices))
    hist_avg = sum(comparable_prices) / len(comparable_prices)
    current_val = float(current_amount)
    pct_below = (
        round(((hist_med - current_val) / hist_med) * 100.0, 2)
        if hist_med > 0
        else 0.0
    )

    return HistoricalComparison(
        sample_count=len(comparable_prices),
        historical_min=round(hist_min, 2),
        historical_median=round(hist_med, 2),
        historical_avg=round(hist_avg, 2),
        pct_below_median=pct_below,
        is_new_historical_low=current_val < hist_min,
    )


def _itinerary_quality_points(offer: Mapping[str, Any]) -> tuple[float, str]:
    stops = int(offer.get("total_stops", 0))
    if stops == 0:
        return 20.0, "nonstop itinerary (+20)"
    if stops == 1:
        return 15.0, "1 total stop (+15)"
    if stops == 2:
        return 9.0, "2 total stops (+9)"
    return 4.0, f"{stops} total stops (+4)"


def evaluate_offer_deal(
    offer: Mapping[str, Any],
    *,
    thresholds: DealThresholds,
    historical_rows: list[Mapping[str, Any]] | None = None,
    rate_lookup: Callable[[str, str], ExchangeRateQuote | None] | None = None,
) -> dict[str, Any]:
    """
    Convert currency if required, compare against thresholds and history, and
    produce an explainable, reproducible deal evaluation record.
    """
    orig_price = offer.get("total_price_str", offer.get("total_price"))
    orig_curr = str(offer["currency"]).strip().upper()
    conversion = convert_amount(
        orig_price,
        orig_curr,
        thresholds.target_currency,
        rate_lookup=rate_lookup,
    )
    converted = conversion.converted_amount

    reasons: list[str] = []
    if converted <= thresholds.strong_threshold:
        tier = DealTier.STRONG
        margin = float(
            (thresholds.strong_threshold - converted) / thresholds.strong_threshold
        )
        threshold_pts = min(55.0, round(45.0 + margin * 25.0, 2))
        reasons.append(
            f"{converted} {thresholds.target_currency} <= strong threshold {thresholds.strong_threshold}"
        )
    elif converted <= thresholds.opportunity_threshold:
        tier = DealTier.OPPORTUNITY
        span = thresholds.opportunity_threshold - thresholds.strong_threshold
        ratio = (
            float((thresholds.opportunity_threshold - converted) / span)
            if span > 0
            else 1.0
        )
        threshold_pts = round(32.0 + ratio * 12.0, 2)
        reasons.append(
            f"{converted} {thresholds.target_currency} <= opportunity threshold {thresholds.opportunity_threshold}"
        )
    else:
        over_ratio = float(
            (converted - thresholds.opportunity_threshold)
            / thresholds.opportunity_threshold
        )
        threshold_pts = max(0.0, round(25.0 - over_ratio * 50.0, 2))
        tier = DealTier.WATCH if over_ratio <= 0.15 else DealTier.NOT_A_DEAL
        reasons.append(
            f"{converted} {thresholds.target_currency} exceeds opportunity threshold {thresholds.opportunity_threshold}"
        )

    history = compare_with_history(
        converted,
        thresholds.target_currency,
        historical_rows or [],
        cabin=str(offer.get("cabin", "")),
        passengers=offer.get("passengers"),
        rate_lookup=rate_lookup,
    )

    if history.sample_count > 0 and history.pct_below_median is not None:
        if history.pct_below_median > 0:
            history_pts = min(25.0, round(10.0 + history.pct_below_median * 0.5, 2))
            reasons.append(f"{history.pct_below_median}% below historical median")
        else:
            history_pts = max(0.0, round(10.0 + history.pct_below_median * 0.25, 2))
            reasons.append(f"{abs(history.pct_below_median)}% above historical median")
        if history.is_new_historical_low:
            reasons.append("new historical low price")
    else:
        history_pts = 10.0
        reasons.append("no prior route history available (neutral baseline)")

    itinerary_pts, itinerary_reason = _itinerary_quality_points(offer)
    reasons.append(itinerary_reason)

    total_score = round(min(100.0, threshold_pts + history_pts + itinerary_pts), 2)
    qualified = tier in (DealTier.STRONG, DealTier.OPPORTUNITY)

    evaluated = dict(offer)
    evaluated.update(
        {
            "original_amount": float(conversion.original_amount),
            "original_currency": conversion.original_currency,
            "converted_amount": float(conversion.converted_amount),
            "converted_currency": conversion.converted_currency,
            "exchange_rate": float(conversion.exchange_rate),
            "exchange_rate_source": conversion.exchange_rate_source,
            "exchange_rate_observed_at": conversion.exchange_rate_observed_at.isoformat(),
            "deal_tier": tier.value,
            "qualified": qualified,
            "deal_score": total_score,
            "score_breakdown": {
                "threshold_points": threshold_pts,
                "history_points": history_pts,
                "itinerary_points": itinerary_pts,
            },
            "history_stats": asdict(history),
            "reasons": reasons,
        }
    )
    return evaluated


def deduplicate_evaluated_deals(
    deals: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Collapse repeated deal opportunities by normalized ``itinerary_key``."""
    best_by_key: dict[str, dict[str, Any]] = {}
    removed = 0

    for deal in deals:
        key = str(
            deal.get("itinerary_key")
            or f"{deal.get('origin_code')}>{deal.get('destination_code')}:"
            f"{deal.get('departure_date')}:{deal.get('return_date')}:"
            f"{deal.get('total_stops')}:{deal.get('provider_offer_id')}"
        )
        if key not in best_by_key:
            best_by_key[key] = deal
            continue

        removed += 1
        existing = best_by_key[key]
        if (deal["deal_score"], -deal["converted_amount"]) > (
            existing["deal_score"],
            -existing["converted_amount"],
        ):
            best_by_key[key] = deal

    ranked = sorted(
        best_by_key.values(),
        key=lambda d: (-d["deal_score"], d["converted_amount"], str(d.get("origin_code", ""))),
    )
    return ranked, removed
