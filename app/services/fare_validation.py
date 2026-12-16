from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any
from urllib.parse import urlparse

from app.providers.schemas import (
    CURRENCY_PATTERN,
    IATA_PATTERN,
    VALID_CABINS,
    VALID_TRIP_TYPES,
    utc_now,
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class ValidationIssue:
    """Structured validation failure detail for a single fare offer."""

    field: str
    code: str
    message: str


@dataclass(frozen=True)
class OfferValidationResult:
    """Validation outcome for a single normalized fare offer."""

    valid: bool
    offer: dict[str, Any]
    issues: tuple[ValidationIssue, ...] = ()

    def to_rejected_dict(self) -> dict[str, Any]:
        return {
            "provider": self.offer.get("provider"),
            "provider_offer_id": self.offer.get("provider_offer_id"),
            "origin_code": self.offer.get("origin_code"),
            "destination_code": self.offer.get("destination_code"),
            "issues": [asdict(issue) for issue in self.issues],
            "offer": dict(self.offer),
        }


@dataclass(frozen=True)
class ValidationBatchResult:
    """Aggregated validation results keeping valid and rejected offers separate."""

    valid_offers: list[dict[str, Any]]
    rejected_offers: list[dict[str, Any]]
    total_checked: int
    valid_count: int
    rejected_count: int


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _compare_datetimes(earlier: datetime, later: datetime) -> bool:
    """Return True if ``later >= earlier``, normalizing tz compatibility."""
    if (earlier.tzinfo is None) != (later.tzinfo is None):
        return later.replace(tzinfo=None) >= earlier.replace(tzinfo=None)
    return later >= earlier


def _is_valid_iata(value: Any) -> bool:
    return isinstance(value, str) and bool(IATA_PATTERN.fullmatch(value.strip().upper()))


def _validate_segment_slice(
    segments: Any,
    *,
    slice_name: str,
    expected_origin: str,
    expected_destination: str,
    expected_departure_date: date | None,
    issues: list[ValidationIssue],
) -> tuple[datetime | None, datetime | None]:
    if not isinstance(segments, list) or not segments:
        issues.append(
            ValidationIssue(
                field=slice_name,
                code="missing_segments",
                message=f"{slice_name} must be a non-empty list of segments",
            )
        )
        return None, None

    first_dep: datetime | None = None
    prev_arr: datetime | None = None
    prev_dest: str | None = None

    for idx, seg in enumerate(segments):
        prefix = f"{slice_name}[{idx}]"
        if not isinstance(seg, Mapping):
            issues.append(
                ValidationIssue(
                    field=prefix,
                    code="invalid_segment",
                    message="Segment entry must be a mapping",
                )
            )
            continue

        seg_origin = seg.get("origin")
        seg_dest = seg.get("destination")
        if not _is_valid_iata(seg_origin):
            issues.append(
                ValidationIssue(
                    field=f"{prefix}.origin",
                    code="invalid_airport_code",
                    message=f"Invalid segment origin IATA: {seg_origin!r}",
                )
            )
        if not _is_valid_iata(seg_dest):
            issues.append(
                ValidationIssue(
                    field=f"{prefix}.destination",
                    code="invalid_airport_code",
                    message=f"Invalid segment destination IATA: {seg_dest!r}",
                )
            )
        if (
            _is_valid_iata(seg_origin)
            and _is_valid_iata(seg_dest)
            and str(seg_origin).strip().upper() == str(seg_dest).strip().upper()
        ):
            issues.append(
                ValidationIssue(
                    field=prefix,
                    code="identical_segment_airports",
                    message="Segment origin and destination cannot match",
                )
            )

        dep_dt = _parse_iso_datetime(seg.get("departure_at"))
        arr_dt = _parse_iso_datetime(seg.get("arrival_at"))
        if dep_dt is None:
            issues.append(
                ValidationIssue(
                    field=f"{prefix}.departure_at",
                    code="invalid_timestamp",
                    message="Invalid or missing segment departure_at",
                )
            )
        if arr_dt is None:
            issues.append(
                ValidationIssue(
                    field=f"{prefix}.arrival_at",
                    code="invalid_timestamp",
                    message="Invalid or missing segment arrival_at",
                )
            )
        if dep_dt is not None and arr_dt is not None:
            if (dep_dt.tzinfo is None) == (arr_dt.tzinfo is None):
                if arr_dt <= dep_dt:
                    issues.append(
                        ValidationIssue(
                            field=prefix,
                            code="arrival_before_departure",
                            message="Segment arrival_at must be after departure_at",
                        )
                    )
            elif arr_dt.replace(tzinfo=None) <= dep_dt.replace(tzinfo=None):
                issues.append(
                    ValidationIssue(
                        field=prefix,
                        code="arrival_before_departure",
                        message="Segment arrival_at must be after departure_at",
                    )
                )

        carrier = seg.get("marketing_carrier")
        if not isinstance(carrier, str) or not carrier.strip():
            issues.append(
                ValidationIssue(
                    field=f"{prefix}.marketing_carrier",
                    code="missing_carrier",
                    message="Segment marketing_carrier is required",
                )
            )

        dur = seg.get("duration_minutes")
        if dur is not None and (
            isinstance(dur, bool) or not isinstance(dur, int) or dur < 0
        ):
            issues.append(
                ValidationIssue(
                    field=f"{prefix}.duration_minutes",
                    code="invalid_duration",
                    message="Segment duration_minutes must be a non-negative integer",
                )
            )

        if idx == 0:
            first_dep = dep_dt
            if _is_valid_iata(seg_origin) and _is_valid_iata(expected_origin):
                if str(seg_origin).strip().upper() != expected_origin:
                    issues.append(
                        ValidationIssue(
                            field=f"{prefix}.origin",
                            code="slice_origin_mismatch",
                            message=f"First segment origin {seg_origin} != {expected_origin}",
                        )
                    )
            if expected_departure_date is not None and dep_dt is not None:
                if dep_dt.date() != expected_departure_date:
                    issues.append(
                        ValidationIssue(
                            field=f"{prefix}.departure_at",
                            code="departure_date_mismatch",
                            message=(
                                f"First segment departure date {dep_dt.date().isoformat()} "
                                f"!= {expected_departure_date.isoformat()}"
                            ),
                        )
                    )
        else:
            if (
                prev_dest is not None
                and _is_valid_iata(seg_origin)
                and str(seg_origin).strip().upper() != prev_dest
            ):
                issues.append(
                    ValidationIssue(
                        field=f"{prefix}.origin",
                        code="disconnected_segment",
                        message=f"Segment origin {seg_origin} != previous arrival {prev_dest}",
                    )
                )
            if prev_arr is not None and dep_dt is not None:
                if not _compare_datetimes(prev_arr, dep_dt):
                    issues.append(
                        ValidationIssue(
                            field=f"{prefix}.departure_at",
                            code="negative_layover",
                            message="Connection departs before previous segment arrives",
                        )
                    )

        prev_dest = (
            str(seg_dest).strip().upper() if _is_valid_iata(seg_dest) else None
        )
        prev_arr = arr_dt

    if (
        prev_dest is not None
        and _is_valid_iata(expected_destination)
        and prev_dest != expected_destination
    ):
        issues.append(
            ValidationIssue(
                field=f"{slice_name}[-1].destination",
                code="slice_destination_mismatch",
                message=f"Final segment destination {prev_dest} != {expected_destination}",
            )
        )

    return first_dep, prev_arr


def _validate_booking_url(value: Any, issues: list[ValidationIssue]) -> bool:
    if value is None:
        return False
    if not isinstance(value, str) or not value.strip():
        issues.append(
            ValidationIssue(
                field="booking_url",
                code="invalid_booking_url",
                message="Empty booking_url must remain None rather than blank string",
            )
        )
        return False

    parsed = urlparse(value.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        issues.append(
            ValidationIssue(
                field="booking_url",
                code="invalid_booking_url",
                message=f"booking_url must be a valid http/https URL: {value!r}",
            )
        )
        return False
    return True


def validate_fare_offer(raw_offer: Mapping[str, Any]) -> OfferValidationResult:
    """Validate structure, pricing, currency, dates, segments, stops, and links."""
    if not isinstance(raw_offer, Mapping):
        return OfferValidationResult(
            valid=False,
            offer={},
            issues=(
                ValidationIssue(
                    field="offer",
                    code="invalid_type",
                    message="Offer must be a mapping",
                ),
            ),
        )

    offer = dict(raw_offer)
    issues: list[ValidationIssue] = []

    provider = offer.get("provider")
    if not isinstance(provider, str) or not provider.strip():
        issues.append(
            ValidationIssue(
                field="provider",
                code="missing_provider",
                message="provider is required",
            )
        )

    offer_id = offer.get("provider_offer_id")
    if not isinstance(offer_id, str) or not offer_id.strip():
        issues.append(
            ValidationIssue(
                field="provider_offer_id",
                code="missing_offer_id",
                message="provider_offer_id is required",
            )
        )

    observed_dt = _parse_iso_datetime(offer.get("observed_at"))
    if observed_dt is None or observed_dt.tzinfo is None:
        issues.append(
            ValidationIssue(
                field="observed_at",
                code="invalid_observed_at",
                message="observed_at must be a timezone-aware ISO timestamp",
            )
        )

    raw_price = offer.get("total_price_str", offer.get("total_price"))
    if isinstance(raw_price, bool) or raw_price is None:
        issues.append(
            ValidationIssue(
                field="total_price",
                code="invalid_price",
                message="total_price must be a positive finite number",
            )
        )
    else:
        try:
            price = Decimal(str(raw_price))
            if not price.is_finite() or price <= 0:
                issues.append(
                    ValidationIssue(
                        field="total_price",
                        code="invalid_price",
                        message="total_price must be greater than zero",
                    )
                )
        except InvalidOperation:
            issues.append(
                ValidationIssue(
                    field="total_price",
                    code="invalid_price",
                    message=f"Unparseable total_price: {raw_price!r}",
                )
            )

    currency = offer.get("currency")
    if not isinstance(currency, str) or not CURRENCY_PATTERN.fullmatch(
        currency.strip().upper()
    ):
        issues.append(
            ValidationIssue(
                field="currency",
                code="invalid_currency",
                message=f"currency must be a 3-letter ISO code: {currency!r}",
            )
        )

    trip_type = str(offer.get("trip_type", "")).strip().upper()
    if trip_type not in VALID_TRIP_TYPES:
        issues.append(
            ValidationIssue(
                field="trip_type",
                code="invalid_trip_type",
                message=f"Unsupported trip_type: {offer.get('trip_type')!r}",
            )
        )

    cabin = str(offer.get("cabin", "")).strip().upper()
    if cabin not in VALID_CABINS:
        issues.append(
            ValidationIssue(
                field="cabin",
                code="invalid_cabin",
                message=f"Unsupported cabin: {offer.get('cabin')!r}",
            )
        )

    passengers = offer.get("passengers")
    if isinstance(passengers, bool) or not isinstance(passengers, int) or passengers < 1:
        issues.append(
            ValidationIssue(
                field="passengers",
                code="invalid_passengers",
                message="passengers must be a positive integer",
            )
        )

    origin = offer.get("origin_code")
    dest = offer.get("destination_code")
    origin_valid = _is_valid_iata(origin)
    dest_valid = _is_valid_iata(dest)
    if not origin_valid:
        issues.append(
            ValidationIssue(
                field="origin_code",
                code="invalid_airport_code",
                message=f"Invalid origin_code: {origin!r}",
            )
        )
    if not dest_valid:
        issues.append(
            ValidationIssue(
                field="destination_code",
                code="invalid_airport_code",
                message=f"Invalid destination_code: {dest!r}",
            )
        )
    if origin_valid and dest_valid and str(origin).upper() == str(dest).upper():
        issues.append(
            ValidationIssue(
                field="destination_code",
                code="identical_route_airports",
                message="origin_code and destination_code must differ",
            )
        )

    dep_date: date | None = None
    raw_dep_date = offer.get("departure_date")
    if isinstance(raw_dep_date, str) and _ISO_DATE_RE.fullmatch(raw_dep_date):
        try:
            dep_date = date.fromisoformat(raw_dep_date)
        except ValueError:
            dep_date = None
    if dep_date is None:
        issues.append(
            ValidationIssue(
                field="departure_date",
                code="invalid_date",
                message=f"Invalid departure_date: {raw_dep_date!r}",
            )
        )

    ret_date: date | None = None
    raw_ret_date = offer.get("return_date")
    if trip_type == "ROUND_TRIP":
        if isinstance(raw_ret_date, str) and _ISO_DATE_RE.fullmatch(raw_ret_date):
            try:
                ret_date = date.fromisoformat(raw_ret_date)
            except ValueError:
                ret_date = None
        if ret_date is None:
            issues.append(
                ValidationIssue(
                    field="return_date",
                    code="missing_or_invalid_return_date",
                    message="ROUND_TRIP offers require a valid ISO return_date",
                )
            )
        elif dep_date is not None and ret_date < dep_date:
            issues.append(
                ValidationIssue(
                    field="return_date",
                    code="return_before_departure",
                    message="return_date cannot precede departure_date",
                )
            )
    elif trip_type == "ONE_WAY" and raw_ret_date is not None:
        issues.append(
            ValidationIssue(
                field="return_date",
                code="unexpected_return_date",
                message="ONE_WAY offers must have return_date=None",
            )
        )

    norm_origin = str(origin).strip().upper() if origin_valid else ""
    norm_dest = str(dest).strip().upper() if dest_valid else ""

    _, out_last_arr = _validate_segment_slice(
        offer.get("outbound_segments"),
        slice_name="outbound_segments",
        expected_origin=norm_origin,
        expected_destination=norm_dest,
        expected_departure_date=dep_date,
        issues=issues,
    )

    inbound_segs = offer.get("inbound_segments", [])
    if trip_type == "ROUND_TRIP":
        in_first_dep, _ = _validate_segment_slice(
            inbound_segs,
            slice_name="inbound_segments",
            expected_origin=norm_dest,
            expected_destination=norm_origin,
            expected_departure_date=ret_date,
            issues=issues,
        )
        if out_last_arr is not None and in_first_dep is not None:
            if not _compare_datetimes(out_last_arr, in_first_dep):
                issues.append(
                    ValidationIssue(
                        field="inbound_segments",
                        code="inbound_before_outbound_arrival",
                        message="Inbound departure precedes outbound arrival",
                    )
                )
    elif trip_type == "ONE_WAY" and inbound_segs:
        issues.append(
            ValidationIssue(
                field="inbound_segments",
                code="unexpected_inbound_segments",
                message="ONE_WAY offers must not contain inbound_segments",
            )
        )

    out_segs = offer.get("outbound_segments")
    if isinstance(out_segs, list) and out_segs and isinstance(inbound_segs, list):
        expected_out_stops = len(out_segs) - 1
        expected_in_stops = max(0, len(inbound_segs) - 1)
        expected_total_stops = expected_out_stops + expected_in_stops

        if "outbound_stops" in offer and offer["outbound_stops"] != expected_out_stops:
            issues.append(
                ValidationIssue(
                    field="outbound_stops",
                    code="stop_count_mismatch",
                    message="outbound_stops does not match outbound_segments count",
                )
            )
        if "inbound_stops" in offer and offer["inbound_stops"] != expected_in_stops:
            issues.append(
                ValidationIssue(
                    field="inbound_stops",
                    code="stop_count_mismatch",
                    message="inbound_stops does not match inbound_segments count",
                )
            )
        if "total_stops" in offer and offer["total_stops"] != expected_total_stops:
            issues.append(
                ValidationIssue(
                    field="total_stops",
                    code="stop_count_mismatch",
                    message="total_stops does not match segment stop totals",
                )
            )

    has_booking_url = _validate_booking_url(offer.get("booking_url"), issues)
    provider_verified = offer.get("provider_verified", False)
    independent_verified = offer.get("independent_booking_verified", False)
    if not isinstance(provider_verified, bool) or not isinstance(
        independent_verified, bool
    ):
        issues.append(
            ValidationIssue(
                field="independent_booking_verified",
                code="invalid_verification_flag",
                message="Verification flags must be booleans",
            )
        )
    elif independent_verified and not has_booking_url:
        issues.append(
            ValidationIssue(
                field="independent_booking_verified",
                code="ungrounded_booking_verification",
                message="independent_booking_verified cannot be True without a valid booking_url",
            )
        )

    return OfferValidationResult(
        valid=not issues,
        offer=offer,
        issues=tuple(issues),
    )


def validate_fare_offers(
    offers: list[Mapping[str, Any]],
) -> ValidationBatchResult:
    """Validate a batch of offers, segregating valid offers from rejected ones."""
    valid_offers: list[dict[str, Any]] = []
    rejected_offers: list[dict[str, Any]] = []
    validated_at = utc_now().isoformat()

    for raw_offer in offers:
        result = validate_fare_offer(raw_offer)
        if result.valid:
            enriched = dict(result.offer)
            enriched["validation_status"] = "valid"
            enriched["validated_at"] = validated_at
            enriched["booking_link_present"] = enriched.get("booking_url") is not None
            valid_offers.append(enriched)
        else:
            rejected_offers.append(result.to_rejected_dict())

    return ValidationBatchResult(
        valid_offers=valid_offers,
        rejected_offers=rejected_offers,
        total_checked=len(offers),
        valid_count=len(valid_offers),
        rejected_count=len(rejected_offers),
    )
