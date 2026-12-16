from dataclasses import asdict, dataclass
from decimal import Decimal
import math
from typing import Any


@dataclass(frozen=True)
class CostEnvelopeEstimate:
    """Projected monthly request volume, quota utilization, and cost envelope."""

    bounded_searches_per_scan: int
    scans_per_day: int
    days_per_month: int
    projected_monthly_requests: int
    monthly_quota_limit: int | None
    quota_utilization_ratio: float | None
    fits_within_quota: bool
    cost_per_search: float
    estimated_monthly_cost: float
    recommended_max_scans_per_day: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_scan_cost(
    *,
    searches_per_scan: int,
    scans_per_day: int = 1,
    days_per_month: int = 30,
    monthly_quota_limit: int | None = None,
    cost_per_search: Decimal | str | float = Decimal("0"),
    safe_quota_buffer: float = 0.80,
) -> CostEnvelopeEstimate:
    """
    Calculate projected monthly provider requests and spend before enabling
    scheduled scans.
    """
    if searches_per_scan < 0:
        raise ValueError("searches_per_scan cannot be negative")
    if scans_per_day < 1:
        raise ValueError("scans_per_day must be at least 1")
    if days_per_month < 1:
        raise ValueError("days_per_month must be at least 1")
    if monthly_quota_limit is not None and monthly_quota_limit < 0:
        raise ValueError("monthly_quota_limit cannot be negative")
    if not 0.0 < safe_quota_buffer <= 1.0:
        raise ValueError("safe_quota_buffer must be in (0.0, 1.0]")

    unit_cost = Decimal(str(cost_per_search))
    if not unit_cost.is_finite() or unit_cost < 0:
        raise ValueError("cost_per_search must be finite and non-negative")

    projected_monthly = searches_per_scan * scans_per_day * days_per_month
    estimated_cost = float((unit_cost * projected_monthly).quantize(Decimal("0.01")))

    if monthly_quota_limit is None:
        return CostEnvelopeEstimate(
            bounded_searches_per_scan=searches_per_scan,
            scans_per_day=scans_per_day,
            days_per_month=days_per_month,
            projected_monthly_requests=projected_monthly,
            monthly_quota_limit=None,
            quota_utilization_ratio=None,
            fits_within_quota=True,
            cost_per_search=float(unit_cost),
            estimated_monthly_cost=estimated_cost,
            recommended_max_scans_per_day=None,
        )

    if monthly_quota_limit == 0:
        ratio = float("inf") if projected_monthly > 0 else 0.0
        return CostEnvelopeEstimate(
            bounded_searches_per_scan=searches_per_scan,
            scans_per_day=scans_per_day,
            days_per_month=days_per_month,
            projected_monthly_requests=projected_monthly,
            monthly_quota_limit=0,
            quota_utilization_ratio=None if projected_monthly > 0 else 0.0,
            fits_within_quota=projected_monthly == 0,
            cost_per_search=float(unit_cost),
            estimated_monthly_cost=estimated_cost,
            recommended_max_scans_per_day=0,
        )

    ratio = round(projected_monthly / monthly_quota_limit, 4)
    fits = projected_monthly <= monthly_quota_limit
    if searches_per_scan == 0:
        rec_daily = None
    else:
        safe_monthly_budget = math.floor(monthly_quota_limit * safe_quota_buffer)
        rec_daily = max(0, safe_monthly_budget // (searches_per_scan * days_per_month))

    return CostEnvelopeEstimate(
        bounded_searches_per_scan=searches_per_scan,
        scans_per_day=scans_per_day,
        days_per_month=days_per_month,
        projected_monthly_requests=projected_monthly,
        monthly_quota_limit=monthly_quota_limit,
        quota_utilization_ratio=ratio,
        fits_within_quota=fits,
        cost_per_search=float(unit_cost),
        estimated_monthly_cost=estimated_cost,
        recommended_max_scans_per_day=rec_daily,
    )
