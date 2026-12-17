from collections.abc import Callable
from decimal import Decimal, InvalidOperation
import time
from typing import Any
from uuid import uuid4

import httpx

from app.config import settings
from app.providers.base import (
    BaseProviderAdapter,
    ProviderAuthError,
    ProviderDisabledError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from app.providers.schemas import (
    ItinerarySegment,
    NormalizedFareOffer,
    ProviderSearchRequest,
    ProviderSearchResult,
    utc_now,
)

IGNAV_DEFAULT_BASE_URL = "https://ignav.com"
_CABIN_TO_IGNAV = {
    "ECONOMY": "economy",
    "PREMIUM_ECONOMY": "premium_economy",
    "BUSINESS": "business",
    "FIRST": "first",
}


class IgnAvAdapter(BaseProviderAdapter):
    """
    Isolated IgnAv Flight Fares API adapter.

    Live HTTP calls remain disabled by default (``live_enabled=False``) and
    API keys are never exposed in exception messages or logs.
    """

    name = "IgnAv"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        live_enabled: bool = False,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        max_retry_delay_seconds: float = 5.0,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = (
            settings.ignav_api_key if api_key is None else api_key
        ).strip()
        raw_base = (
            settings.ignav_base_url if base_url is None else base_url
        ).strip()
        self.base_url = (raw_base or IGNAV_DEFAULT_BASE_URL).rstrip("/")
        self.live_enabled = live_enabled
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.max_retry_delay_seconds = max_retry_delay_seconds
        self._sleep = sleep_fn
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout_seconds)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _build_request_body(self, request: ProviderSearchRequest) -> tuple[str, dict[str, Any]]:
        body: dict[str, Any] = {
            "origin": request.origin_code,
            "destination": request.destination_code,
            "departure_date": request.departure_date,
            "adults": request.passengers,
            "cabin_class": _CABIN_TO_IGNAV[request.cabin],
        }
        if request.non_stop:
            body["max_stops"] = 0
        if request.currency:
            body["currency"] = request.currency

        if request.return_date is not None:
            body["return_date"] = request.return_date
            return f"{self.base_url}/api/fares/round-trip", body

        return f"{self.base_url}/api/fares/one-way", body

    def _normalize_segment(
        self,
        raw_seg: dict[str, Any],
        *,
        fallback_cabin: str,
    ) -> ItinerarySegment:
        try:
            dep_at = (
                raw_seg.get("departure_time_local")
                or raw_seg.get("departure_at")
                or raw_seg.get("departure_time")
            )
            arr_at = (
                raw_seg.get("arrival_time_local")
                or raw_seg.get("arrival_at")
                or raw_seg.get("arrival_time")
            )
            carrier = str(
                raw_seg.get("marketing_carrier_code")
                or raw_seg.get("carrier_code")
                or ""
            ).strip().upper()
            operating = raw_seg.get("operating_carrier_code")
            flight_num = raw_seg.get("flight_number")
            dur = raw_seg.get("duration_minutes")
            return ItinerarySegment(
                origin=str(raw_seg["departure_airport"]),
                destination=str(raw_seg["arrival_airport"]),
                departure_at=str(dep_at or ""),
                arrival_at=str(arr_at or ""),
                marketing_carrier=carrier,
                operating_carrier=(
                    str(operating).strip().upper() if operating else None
                ),
                flight_number=str(flight_num).strip() if flight_num is not None else None,
                duration_minutes=int(dur) if dur is not None else None,
                cabin=fallback_cabin,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderResponseError(
                f"Malformed IgnAv segment: {exc}",
                provider=self.name,
            ) from None

    def _normalize_offer(
        self,
        raw_item: dict[str, Any],
        request: ProviderSearchRequest,
        observed_at: Any,
    ) -> NormalizedFareOffer:
        try:
            offer_id = str(raw_item.get("ignav_id") or raw_item.get("id") or "")
            price_block = raw_item["price"]
            total_price = Decimal(str(price_block["amount"]))
            currency = str(price_block["currency"])
            outbound_block = raw_item["outbound"]
        except (KeyError, TypeError, InvalidOperation) as exc:
            raise ProviderResponseError(
                f"Malformed IgnAv itinerary pricing/structure: {exc}",
                provider=self.name,
            ) from None

        if not offer_id:
            offer_id = uuid4().hex

        outbound_raw = (
            outbound_block.get("segments")
            if isinstance(outbound_block, dict)
            else None
        )
        if not isinstance(outbound_raw, list) or not outbound_raw:
            raise ProviderResponseError(
                "IgnAv itinerary missing outbound segments",
                provider=self.name,
            )
        outbound_segments = tuple(
            self._normalize_segment(seg, fallback_cabin=request.cabin)
            for seg in outbound_raw
        )

        inbound_segments: tuple[ItinerarySegment, ...] = ()
        trip_type = "ROUND_TRIP" if request.return_date is not None else "ONE_WAY"
        if trip_type == "ROUND_TRIP":
            return_block = raw_item.get("return") or raw_item.get("inbound")
            inbound_raw = (
                return_block.get("segments")
                if isinstance(return_block, dict)
                else None
            )
            if not isinstance(inbound_raw, list) or not inbound_raw:
                raise ProviderResponseError(
                    "Round-trip IgnAv itinerary missing return segments",
                    provider=self.name,
                )
            inbound_segments = tuple(
                self._normalize_segment(seg, fallback_cabin=request.cabin)
                for seg in inbound_raw
            )

        provider_verified = (
            str(price_block.get("status", "")).strip().lower() == "verified"
        )
        booking_url = raw_item.get("booking_url")
        cleaned_url = (
            str(booking_url).strip()
            if isinstance(booking_url, str) and booking_url.strip()
            else None
        )

        try:
            return NormalizedFareOffer(
                provider=self.name,
                provider_offer_id=offer_id,
                origin_code=request.origin_code,
                destination_code=request.destination_code,
                departure_date=request.departure_date,
                return_date=request.return_date,
                trip_type=trip_type,
                cabin=request.cabin,
                passengers=request.passengers,
                total_price=total_price,
                currency=currency,
                outbound_segments=outbound_segments,
                inbound_segments=inbound_segments,
                booking_url=cleaned_url,
                provider_verified=provider_verified,
                independent_booking_verified=False,
                observed_at=observed_at,
                raw_payload=dict(raw_item),
            )
        except ValueError as exc:
            raise ProviderResponseError(
                f"IgnAv itinerary failed normalization validation: {exc}",
                provider=self.name,
            ) from None

    def search_fares(self, request: ProviderSearchRequest) -> ProviderSearchResult:
        if not self.live_enabled:
            raise ProviderDisabledError(
                "IgnAvAdapter live_enabled is False; live provider calls are disabled",
                provider=self.name,
            )
        if not self.api_key:
            raise ProviderAuthError(
                "IgnAv API key is not configured",
                provider=self.name,
            )

        url, body = self._build_request_body(request)
        headers = {
            "X-Api-Key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        attempt = 0
        while True:
            try:
                response = self._client.post(
                    url,
                    headers=headers,
                    json=body,
                    timeout=self.timeout_seconds,
                )
            except httpx.TimeoutException:
                if attempt < self.max_retries:
                    delay = min(
                        self.backoff_seconds * (2**attempt),
                        self.max_retry_delay_seconds,
                    )
                    attempt += 1
                    self._sleep(delay)
                    continue
                raise ProviderTimeoutError(
                    "IgnAv fare search timed out after retries",
                    provider=self.name,
                ) from None
            except httpx.HTTPError as exc:
                if attempt < self.max_retries:
                    delay = min(
                        self.backoff_seconds * (2**attempt),
                        self.max_retry_delay_seconds,
                    )
                    attempt += 1
                    self._sleep(delay)
                    continue
                raise ProviderResponseError(
                    f"IgnAv HTTP transport failure: {type(exc).__name__}",
                    provider=self.name,
                    retryable=True,
                ) from None

            if response.status_code in (401, 403):
                raise ProviderAuthError(
                    f"IgnAv authorization failed (HTTP {response.status_code})",
                    provider=self.name,
                )
            if response.status_code == 429:
                if attempt < self.max_retries:
                    delay = min(
                        self.backoff_seconds * (2**attempt),
                        self.max_retry_delay_seconds,
                    )
                    attempt += 1
                    self._sleep(delay)
                    continue
                raise ProviderRateLimitError(
                    "IgnAv rate limit exceeded (HTTP 429)",
                    provider=self.name,
                )
            if response.status_code in (500, 502, 503, 504):
                if attempt < self.max_retries:
                    delay = min(
                        self.backoff_seconds * (2**attempt),
                        self.max_retry_delay_seconds,
                    )
                    attempt += 1
                    self._sleep(delay)
                    continue
                raise ProviderResponseError(
                    f"IgnAv server error (HTTP {response.status_code})",
                    provider=self.name,
                    retryable=True,
                )
            if response.status_code != 200:
                raise ProviderResponseError(
                    f"IgnAv returned unexpected HTTP {response.status_code}",
                    provider=self.name,
                )
            break

        try:
            payload = response.json()
        except ValueError:
            raise ProviderResponseError(
                "Invalid JSON in IgnAv fare search response",
                provider=self.name,
            ) from None

        raw_itineraries = payload.get("itineraries")
        if not isinstance(raw_itineraries, list):
            raise ProviderResponseError(
                "IgnAv fare search response missing 'itineraries' list",
                provider=self.name,
            )

        observed_at = utc_now()
        offers = tuple(
            self._normalize_offer(item, request, observed_at)
            for item in raw_itineraries[: request.max_results]
        )
        request_id = (
            response.headers.get("x-request-id")
            or uuid4().hex
        )

        return ProviderSearchResult(
            provider=self.name,
            request_id=request_id,
            observed_at=observed_at,
            offers=offers,
            dry_run=False,
            quota_consumed=False,
        )
