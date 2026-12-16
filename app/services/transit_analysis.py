from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class TransitPolicy:
    """Configurable thresholds for evaluating connection practicality."""

    min_feasible_minutes: int = 35
    tight_connection_minutes: int = 75
    airport_change_min_minutes: int = 120
    long_layover_minutes: int = 480
    excessive_layover_minutes: int = 960
    overnight_min_minutes: int = 240
    overnight_start_hour: int = 22
    overnight_end_hour: int = 6
    max_stops_per_direction: int | None = None

    def __post_init__(self) -> None:
        if self.min_feasible_minutes < 0:
            raise ValueError("min_feasible_minutes cannot be negative")
        if self.tight_connection_minutes < self.min_feasible_minutes:
            raise ValueError(
                "tight_connection_minutes must be >= min_feasible_minutes"
            )
        if self.long_layover_minutes <= self.tight_connection_minutes:
            raise ValueError(
                "long_layover_minutes must be > tight_connection_minutes"
            )
        if self.excessive_layover_minutes < self.long_layover_minutes:
            raise ValueError(
                "excessive_layover_minutes must be >= long_layover_minutes"
            )
        if self.max_stops_per_direction is not None and self.max_stops_per_direction < 0:
            raise ValueError("max_stops_per_direction cannot be negative")


def parse_transit_policy(raw: Mapping[str, Any] | None) -> TransitPolicy:
    if raw is None:
        return TransitPolicy()
    if not isinstance(raw, Mapping):
        raise ValueError("policy must be a mapping")
    return TransitPolicy(
        min_feasible_minutes=int(raw.get("min_feasible_minutes", 35)),
        tight_connection_minutes=int(raw.get("tight_connection_minutes", 75)),
        airport_change_min_minutes=int(raw.get("airport_change_min_minutes", 120)),
        long_layover_minutes=int(raw.get("long_layover_minutes", 480)),
        excessive_layover_minutes=int(raw.get("excessive_layover_minutes", 960)),
        overnight_min_minutes=int(raw.get("overnight_min_minutes", 240)),
        overnight_start_hour=int(raw.get("overnight_start_hour", 22)),
        overnight_end_hour=int(raw.get("overnight_end_hour", 6)),
        max_stops_per_direction=raw.get("max_stops_per_direction"),
    )


@dataclass(frozen=True)
class LayoverDetail:
    direction: str
    arrival_airport: str
    departure_airport: str
    arrival_at: str
    departure_at: str
    layover_minutes: int
    airport_change: bool
    carrier_change: bool
    overnight: bool
    risk_flags: tuple[str, ...]


def _parse_dt(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Segment timestamp must be a non-empty ISO string")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


def _is_overnight_layover(
    arr_dt: datetime,
    dep_dt: datetime,
    layover_minutes: int,
    policy: TransitPolicy,
) -> bool:
    if layover_minutes < policy.overnight_min_minutes:
        return False
    arr_naive = arr_dt.replace(tzinfo=None)
    dep_naive = dep_dt.replace(tzinfo=None)
    crosses_midnight = dep_naive.date() > arr_naive.date()
    late_or_early = (
        arr_naive.hour >= policy.overnight_start_hour
        or dep_naive.hour <= policy.overnight_end_hour
    )
    return crosses_midnight and late_or_early


def _analyze_slice(
    segments: list[Mapping[str, Any]],
    *,
    direction: str,
    policy: TransitPolicy,
    offer_self_transfer: bool,
) -> tuple[list[LayoverDetail], list[str], list[str], bool]:
    layovers: list[LayoverDetail] = []
    flags: list[str] = []
    warnings: list[str] = []
    feasible = True

    if (
        policy.max_stops_per_direction is not None
        and max(0, len(segments) - 1) > policy.max_stops_per_direction
    ):
        flags.append("exceeds_max_stops")
        warnings.append(
            f"{direction} has {len(segments) - 1} stops (max {policy.max_stops_per_direction})"
        )
        feasible = False

    for idx in range(len(segments) - 1):
        seg_a = segments[idx]
        seg_b = segments[idx + 1]
        arr_dt = _parse_dt(seg_a["arrival_at"])
        dep_dt = _parse_dt(seg_b["departure_at"])

        if (arr_dt.tzinfo is None) != (dep_dt.tzinfo is None):
            delta: timedelta = dep_dt.replace(tzinfo=None) - arr_dt.replace(tzinfo=None)
        else:
            delta = dep_dt - arr_dt
        layover_minutes = int(round(delta.total_seconds() / 60.0))

        arr_airport = str(seg_a["destination"]).strip().upper()
        dep_airport = str(seg_b["origin"]).strip().upper()
        airport_change = arr_airport != dep_airport

        carrier_a = str(seg_a.get("marketing_carrier", "")).strip().upper()
        carrier_b = str(seg_b.get("marketing_carrier", "")).strip().upper()
        carrier_change = bool(carrier_a and carrier_b and carrier_a != carrier_b)

        overnight = _is_overnight_layover(arr_dt, dep_dt, layover_minutes, policy)

        seg_flags: list[str] = []
        if layover_minutes < 0:
            seg_flags.append("negative_layover")
            warnings.append(
                f"{direction} connection at {arr_airport} departs before arrival ({layover_minutes}m)"
            )
            feasible = False
        elif airport_change:
            seg_flags.append("airport_change")
            warnings.append(
                f"{direction} requires airport change {arr_airport} -> {dep_airport} ({layover_minutes}m)"
            )
            if layover_minutes < policy.airport_change_min_minutes:
                seg_flags.append("tight_airport_change")
                warnings.append(
                    f"{direction} airport change {arr_airport}->{dep_airport} has only {layover_minutes}m"
                )
                if layover_minutes < policy.min_feasible_minutes:
                    feasible = False
        elif layover_minutes < policy.min_feasible_minutes:
            seg_flags.append("infeasible_tight_connection")
            warnings.append(
                f"{direction} connection at {arr_airport} is {layover_minutes}m (< {policy.min_feasible_minutes}m minimum)"
            )
            feasible = False
        elif layover_minutes < policy.tight_connection_minutes:
            seg_flags.append("tight_connection")
            warnings.append(
                f"{direction} tight connection at {arr_airport}: {layover_minutes}m"
            )

        if layover_minutes >= policy.excessive_layover_minutes:
            seg_flags.append("excessive_layover")
            warnings.append(
                f"{direction} excessive layover at {arr_airport}: {layover_minutes}m"
            )
        elif layover_minutes >= policy.long_layover_minutes:
            seg_flags.append("long_layover")
            warnings.append(
                f"{direction} long layover at {arr_airport}: {layover_minutes}m"
            )

        if overnight:
            seg_flags.append("overnight_layover")
            warnings.append(
                f"{direction} overnight layover at {arr_airport} ({layover_minutes}m)"
            )

        if offer_self_transfer or bool(seg_b.get("self_transfer", False)):
            seg_flags.append("self_transfer")
            warnings.append(
                f"{direction} self-transfer flagged at {dep_airport}"
            )
        elif carrier_change:
            seg_flags.append("carrier_change")
            warnings.append(
                f"{direction} carrier change {carrier_a}->{carrier_b} at {arr_airport} (verify baggage through-check)"
            )

        flags.extend(seg_flags)
        layovers.append(
            LayoverDetail(
                direction=direction,
                arrival_airport=arr_airport,
                departure_airport=dep_airport,
                arrival_at=str(seg_a["arrival_at"]),
                departure_at=str(seg_b["departure_at"]),
                layover_minutes=layover_minutes,
                airport_change=airport_change,
                carrier_change=carrier_change,
                overnight=overnight,
                risk_flags=tuple(seg_flags),
            )
        )

    return layovers, flags, warnings, feasible


_DEDUCTIONS = {
    "infeasible_tight_connection": 45.0,
    "negative_layover": 60.0,
    "tight_airport_change": 35.0,
    "airport_change": 25.0,
    "tight_connection": 22.0,
    "self_transfer": 25.0,
    "excessive_layover": 20.0,
    "overnight_layover": 12.0,
    "long_layover": 10.0,
    "carrier_change": 5.0,
    "exceeds_max_stops": 30.0,
}


def assess_itinerary_transit(
    offer: Mapping[str, Any],
    *,
    policy: TransitPolicy | None = None,
) -> dict[str, Any]:
    """
    Evaluate connection practicality for a validated offer or deal record.

    Returns a new dict annotated with ``transit_assessment`` and
    ``adjusted_deal_score``.
    """
    active_policy = policy or TransitPolicy()
    outbound = list(offer.get("outbound_segments") or [])
    inbound = list(offer.get("inbound_segments") or [])
    self_transfer = bool(offer.get("self_transfer", False))

    out_layovers, out_flags, out_warn, out_feasible = _analyze_slice(
        outbound,
        direction="outbound",
        policy=active_policy,
        offer_self_transfer=self_transfer,
    )
    in_layovers, in_flags, in_warn, in_feasible = _analyze_slice(
        inbound,
        direction="inbound",
        policy=active_policy,
        offer_self_transfer=self_transfer,
    )

    all_layovers = out_layovers + in_layovers
    all_flags = list(dict.fromkeys(out_flags + in_flags))
    all_warnings = list(dict.fromkeys(out_warn + in_warn))
    feasible = out_feasible and in_feasible

    penalty = sum(_DEDUCTIONS.get(flag, 5.0) for flag in (out_flags + in_flags))
    practicality_score = round(max(0.0, 100.0 - penalty), 2)

    if not feasible or practicality_score < 55.0:
        grade = "risky"
    elif practicality_score < 80.0:
        grade = "acceptable"
    else:
        grade = "smooth"

    transit_airports = list(
        dict.fromkeys(
            code
            for layover in all_layovers
            for code in (layover.arrival_airport, layover.departure_airport)
        )
    )
    total_layover_minutes = sum(
        max(0, layover.layover_minutes) for layover in all_layovers
    )

    base_deal_score = offer.get("deal_score")
    if isinstance(base_deal_score, (int, float)) and not isinstance(base_deal_score, bool):
        blended = float(base_deal_score) * 0.75 + practicality_score * 0.25
        if not feasible:
            blended *= 0.6
        adjusted_deal_score = round(blended, 2)
    else:
        adjusted_deal_score = practicality_score

    annotated = dict(offer)
    annotated["adjusted_deal_score"] = adjusted_deal_score
    annotated["transit_assessment"] = {
        "transit_feasible": feasible,
        "transit_grade": grade,
        "practicality_score": practicality_score,
        "total_layover_minutes": total_layover_minutes,
        "transit_airports": transit_airports,
        "flags": all_flags,
        "warnings": all_warnings,
        "outbound_layovers": [asdict(item) for item in out_layovers],
        "inbound_layovers": [asdict(item) for item in in_layovers],
    }
    return annotated
