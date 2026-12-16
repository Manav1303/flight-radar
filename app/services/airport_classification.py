from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
import re
from typing import Any

COMMERCIAL_AIRPORT_TYPES = frozenset(
    {"large_airport", "medium_airport", "small_airport"}
)
NON_COMMERCIAL_AIRPORT_TYPES = frozenset(
    {"heliport", "seaplane_base", "balloonport", "closed"}
)
IATA_PATTERN = re.compile(r"^[A-Z]{3}$")


class AirportCategory(str, Enum):
    MAJOR_COMMERCIAL = "major_commercial"
    REGIONAL_COMMERCIAL = "regional_commercial"
    MINOR_SCHEDULED = "minor_scheduled"
    NON_SCHEDULED = "non_scheduled"
    SPECIALTY_OR_CLOSED = "specialty_or_closed"
    UNKNOWN = "unknown"


_SCHEDULED_CATEGORY_BY_TYPE = {
    "large_airport": AirportCategory.MAJOR_COMMERCIAL,
    "medium_airport": AirportCategory.REGIONAL_COMMERCIAL,
    "small_airport": AirportCategory.MINOR_SCHEDULED,
}


@dataclass(frozen=True)
class AirportClassification:
    """Classification and search-eligibility metadata for an airport record."""

    airport_type: str
    scheduled_service: bool
    has_iata: bool
    iata_code: str | None
    category: AirportCategory
    search_eligible: bool
    ineligibility_reason: str | None = None


def _normalize_iata(value: Any) -> tuple[str | None, bool]:
    if value is None:
        return None, False
    cleaned = str(value).strip().upper()
    if not cleaned:
        return None, False
    return cleaned, bool(IATA_PATTERN.fullmatch(cleaned))


def classify_airport(
    airport: Mapping[str, Any],
    *,
    require_scheduled_service: bool = True,
    require_iata: bool = True,
) -> AirportClassification:
    """Classify an airport record and determine flight-search eligibility."""
    airport_type = str(airport.get("airport_type") or "").strip().lower()
    scheduled_service = bool(airport.get("scheduled_service"))
    iata_code, has_iata = _normalize_iata(airport.get("iata_code"))

    if airport_type in NON_COMMERCIAL_AIRPORT_TYPES:
        category = AirportCategory.SPECIALTY_OR_CLOSED
        reason: str | None = f"unsupported airport_type: {airport_type}"
    elif airport_type not in COMMERCIAL_AIRPORT_TYPES:
        category = AirportCategory.UNKNOWN
        reason = f"unknown airport_type: {airport_type or 'missing'}"
    elif scheduled_service:
        category = _SCHEDULED_CATEGORY_BY_TYPE[airport_type]
        reason = None
    else:
        category = AirportCategory.NON_SCHEDULED
        reason = "no scheduled commercial service" if require_scheduled_service else None

    if reason is None and require_iata and not has_iata:
        reason = "missing valid IATA code"

    return AirportClassification(
        airport_type=airport_type,
        scheduled_service=scheduled_service,
        has_iata=has_iata,
        iata_code=iata_code if has_iata else None,
        category=category,
        search_eligible=reason is None,
        ineligibility_reason=reason,
    )


def is_search_eligible(
    airport: Mapping[str, Any],
    *,
    require_scheduled_service: bool = True,
    require_iata: bool = True,
) -> bool:
    """Return True if an airport is eligible for fare-provider search tasks."""
    return classify_airport(
        airport,
        require_scheduled_service=require_scheduled_service,
        require_iata=require_iata,
    ).search_eligible
