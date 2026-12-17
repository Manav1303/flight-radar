from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
import re
from typing import Any
from uuid import UUID

IATA_PATTERN = re.compile(r"^[A-Z]{3}$")
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
VALID_CABINS = frozenset({"ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"})
VALID_TRIP_TYPES = frozenset({"ROUND_TRIP", "ONE_WAY"})


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def _validate_code(value: str, pattern: re.Pattern[str], field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    cleaned = value.strip().upper()
    if not pattern.fullmatch(cleaned):
        raise ValueError(f"Invalid {field_name}: {value!r}")
    return cleaned


@dataclass(frozen=True)
class ItinerarySegment:
    """Single flight leg within an outbound or inbound itinerary slice."""

    origin: str
    destination: str
    departure_at: str
    arrival_at: str
    marketing_carrier: str
    operating_carrier: str | None = None
    flight_number: str | None = None
    duration_minutes: int | None = None
    cabin: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "origin", _validate_code(self.origin, IATA_PATTERN, "origin")
        )
        object.__setattr__(
            self,
            "destination",
            _validate_code(self.destination, IATA_PATTERN, "destination"),
        )
        if not self.departure_at.strip() or not self.arrival_at.strip():
            raise ValueError("Segment departure_at and arrival_at are required")
        if not self.marketing_carrier.strip():
            raise ValueError("Segment marketing_carrier is required")
        if self.duration_minutes is not None and self.duration_minutes < 0:
            raise ValueError("Segment duration_minutes cannot be negative")


@dataclass(frozen=True)
class NormalizedFareOffer:
    """Provider-agnostic normalized fare observation."""

    provider: str
    provider_offer_id: str
    origin_code: str
    destination_code: str
    departure_date: str
    return_date: str | None
    trip_type: str
    cabin: str
    passengers: int
    total_price: Decimal
    currency: str
    outbound_segments: tuple[ItinerarySegment, ...]
    inbound_segments: tuple[ItinerarySegment, ...] = ()
    booking_url: str | None = None
    provider_verified: bool = False
    independent_booking_verified: bool = False
    observed_at: datetime = field(default_factory=utc_now)
    raw_payload: dict[str, Any] = field(default_factory=dict)
    converted_amount: Decimal | None = None
    converted_currency: str | None = None
    exchange_rate: Decimal | None = None
    exchange_rate_source: str | None = None
    exchange_rate_observed_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.provider.strip():
            raise ValueError("provider is required")
        if not self.provider_offer_id.strip():
            raise ValueError("provider_offer_id is required")
        object.__setattr__(
            self,
            "origin_code",
            _validate_code(self.origin_code, IATA_PATTERN, "origin_code"),
        )
        object.__setattr__(
            self,
            "destination_code",
            _validate_code(self.destination_code, IATA_PATTERN, "destination_code"),
        )
        object.__setattr__(
            self,
            "currency",
            _validate_code(self.currency, CURRENCY_PATTERN, "currency"),
        )
        trip_type = self.trip_type.strip().upper()
        if trip_type not in VALID_TRIP_TYPES:
            raise ValueError(f"Unsupported trip_type: {self.trip_type!r}")
        object.__setattr__(self, "trip_type", trip_type)

        cabin = self.cabin.strip().upper()
        if cabin not in VALID_CABINS:
            raise ValueError(f"Unsupported cabin: {self.cabin!r}")
        object.__setattr__(self, "cabin", cabin)

        if self.passengers < 1:
            raise ValueError("passengers must be at least 1")

        price = Decimal(str(self.total_price))
        if not price.is_finite() or price <= 0:
            raise ValueError("total_price must be finite and positive")
        object.__setattr__(self, "total_price", price)

        if not self.outbound_segments:
            raise ValueError("outbound_segments cannot be empty")
        if trip_type == "ROUND_TRIP" and not self.inbound_segments:
            raise ValueError("ROUND_TRIP offers must include inbound_segments")

        if self.observed_at.tzinfo is None:
            raise ValueError("observed_at must be timezone-aware UTC")

        if self.converted_amount is not None:
            if not self.exchange_rate_source or self.exchange_rate_observed_at is None:
                raise ValueError(
                    "Converted amounts require exchange_rate_source and exchange_rate_observed_at"
                )

    @property
    def outbound_stops(self) -> int:
        return max(0, len(self.outbound_segments) - 1)

    @property
    def inbound_stops(self) -> int:
        return max(0, len(self.inbound_segments) - 1)

    @property
    def total_stops(self) -> int:
        return self.outbound_stops + self.inbound_stops

    @property
    def itinerary_key(self) -> str:
        """Normalized itinerary identity including both outbound and inbound legs."""
        def _slice_key(segments: tuple[ItinerarySegment, ...]) -> str:
            return "|".join(
                f"{seg.origin}-{seg.destination}:{seg.marketing_carrier}{seg.flight_number or ''}"
                f"@{seg.departure_at}->{seg.arrival_at}"
                for seg in segments
            )

        return (
            f"{self.origin_code}>{self.destination_code}:{self.cabin}:"
            f"OUT[{_slice_key(self.outbound_segments)}]"
            f":IN[{_slice_key(self.inbound_segments)}]"
        )

    def to_observation_record(
        self,
        *,
        scan_id: str | None = None,
        route_id: str | None = None,
    ) -> dict[str, Any]:
        """Map offer to the ``fare_observations`` table schema."""
        valid_route_id: str | None = None
        if route_id is not None:
            try:
                valid_route_id = str(UUID(str(route_id)))
            except ValueError:
                valid_route_id = None

        return {
            "scan_id": scan_id,
            "route_id": valid_route_id,
            "provider": self.provider,
            "provider_offer_id": self.provider_offer_id,
            "origin_code": self.origin_code,
            "destination_code": self.destination_code,
            "departure_date": self.departure_date,
            "return_date": self.return_date,
            "cabin": self.cabin,
            "passengers": self.passengers,
            "total_price": float(self.total_price),
            "currency": self.currency,
            "booking_url": self.booking_url,
            "observed_at": self.observed_at.astimezone(timezone.utc).isoformat(),
            "raw_payload": self.raw_payload,
        }


@dataclass(frozen=True)
class ProviderSearchRequest:
    """Common provider-agnostic fare search request."""

    origin_code: str
    destination_code: str
    departure_date: str
    return_date: str | None = None
    cabin: str = "ECONOMY"
    passengers: int = 1
    currency: str | None = None
    max_results: int = 20
    non_stop: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "origin_code",
            _validate_code(self.origin_code, IATA_PATTERN, "origin_code"),
        )
        object.__setattr__(
            self,
            "destination_code",
            _validate_code(self.destination_code, IATA_PATTERN, "destination_code"),
        )
        if self.origin_code == self.destination_code:
            raise ValueError("origin_code and destination_code must differ")

        dep = date.fromisoformat(self.departure_date)
        if self.return_date is not None:
            ret = date.fromisoformat(self.return_date)
            if ret < dep:
                raise ValueError("return_date cannot be earlier than departure_date")

        cabin = self.cabin.strip().upper()
        if cabin not in VALID_CABINS:
            raise ValueError(f"Unsupported cabin: {self.cabin!r}")
        object.__setattr__(self, "cabin", cabin)

        if isinstance(self.passengers, bool) or self.passengers < 1:
            raise ValueError("passengers must be at least 1")
        if isinstance(self.max_results, bool) or self.max_results < 1:
            raise ValueError("max_results must be at least 1")
        if self.currency is not None:
            object.__setattr__(
                self,
                "currency",
                _validate_code(self.currency, CURRENCY_PATTERN, "currency"),
            )


@dataclass(frozen=True)
class ProviderSearchResult:
    """Normalized search output returned by a provider adapter or dry-run guard."""

    provider: str
    request_id: str
    observed_at: datetime
    offers: tuple[NormalizedFareOffer, ...] = ()
    warnings: tuple[str, ...] = ()
    dry_run: bool = False
    quota_consumed: bool = False
