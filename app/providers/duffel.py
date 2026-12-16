from collections.abc import Callable
from decimal import Decimal, InvalidOperation
import time
from typing import Any
from uuid import uuid4

import httpx

from app.config import settings
from app.providers.amadeus import parse_iso_duration_minutes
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

DUFFEL_BASE_URL = "https://api.duffel.com"
_CABIN_TO_DUFFEL = {
    "ECONOMY": "economy",
    "PREMIUM_ECONOMY": "premium_economy",
    "BUSINESS": "business",
    "FIRST": "first",
}


class DuffelAdapter(BaseProviderAdapter):
    """
    Isolated Duffel Offer Requests adapter.

    Live HTTP calls remain disabled by default (``live_enabled=False``) and
    Bearer tokens are never exposed in exception messages or logs.
    """

    name = "Duffel"

    def __init__(
        self,
        *,
        api_token: str | None = None,
        base_url: str = DUFFEL_BASE_URL,
        live_enabled: bool = False,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        max_retry_delay_seconds: float = 5.0,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        env_token = getattr(settings, "duffel_api_token", "")
        self.api_token = (env_token if api_token is None else api_token).strip()
        self.base_url = base_url.rstrip("/")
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

    def _build_request_body(self, request: ProviderSearchRequest) -> dict[str, Any]:
        slices: list[dict[str, str]] = [
            {
                "origin": request.origin_code,
                "destination": request.destination_code,
                "departure_date": request.departure_date,
            }
        ]
        if request.return_date is not None:
            slices.append(
                {
                    "origin": request.destination_code,
                    "destination": request.origin_code,
                    "departure_date": request.return_date,
                }
            )

        data: dict[str, Any] = {
            "slices": slices,
            "passengers": [{"type": "adult"} for _ in range(request.passengers)],
            "cabin_class": _CABIN_TO_DUFFEL[request.cabin],
        }
        if request.non_stop:
            data["max_connections"] = 0
        return {"data": data}

    def _normalize_segment(
        self,
        raw_seg: dict[str, Any],
        *,
        fallback_cabin: str,
    ) -> ItinerarySegment:
        try:
            origin = str(raw_seg["origin"]["iata_code"])
            destination = str(raw_seg["destination"]["iata_code"])
            marketing = str(raw_seg["marketing_carrier"]["iata_code"]).upper()
            operating_block = raw_seg.get("operating_carrier") or {}
            operating = (
                str(operating_block["iata_code"]).upper()
                if operating_block.get("iata_code")
                else None
            )
            flight_num = raw_seg.get("marketing_carrier_flight_number")
            return ItinerarySegment(
                origin=origin,
                destination=destination,
                departure_at=str(raw_seg["departing_at"]),
                arrival_at=str(raw_seg["arriving_at"]),
                marketing_carrier=marketing,
                operating_carrier=operating,
                flight_number=str(flight_num).strip() if flight_num else None,
                duration_minutes=parse_iso_duration_minutes(raw_seg.get("duration")),
                cabin=fallback_cabin,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderResponseError(
                f"Malformed Duffel segment: {exc}",
                provider=self.name,
            ) from None

    def _normalize_offer(
        self,
        raw_offer: dict[str, Any],
        request: ProviderSearchRequest,
        observed_at: Any,
    ) -> NormalizedFareOffer:
        try:
            offer_id = str(raw_offer["id"])
            total_price = Decimal(str(raw_offer["total_amount"]))
            currency = str(raw_offer["total_currency"])
            slices = raw_offer["slices"]
        except (KeyError, TypeError, InvalidOperation) as exc:
            raise ProviderResponseError(
                f"Malformed Duffel offer structure: {exc}",
                provider=self.name,
            ) from None

        if not isinstance(slices, list) or not slices:
            raise ProviderResponseError(
                "Duffel offer missing slices",
                provider=self.name,
            )

        outbound_raw = slices[0].get("segments") if isinstance(slices[0], dict) else None
        if not isinstance(outbound_raw, list) or not outbound_raw:
            raise ProviderResponseError(
                "Duffel offer missing outbound segments",
                provider=self.name,
            )
        outbound_segments = tuple(
            self._normalize_segment(seg, fallback_cabin=request.cabin)
            for seg in outbound_raw
        )

        inbound_segments: tuple[ItinerarySegment, ...] = ()
        trip_type = "ROUND_TRIP" if request.return_date is not None else "ONE_WAY"
        if trip_type == "ROUND_TRIP":
            if len(slices) < 2 or not isinstance(slices[1], dict):
                raise ProviderResponseError(
                    "Round-trip Duffel offer missing inbound slice",
                    provider=self.name,
                )
            inbound_raw = slices[1].get("segments")
            if not isinstance(inbound_raw, list) or not inbound_raw:
                raise ProviderResponseError(
                    "Round-trip Duffel offer missing inbound segments",
                    provider=self.name,
                )
            inbound_segments = tuple(
                self._normalize_segment(seg, fallback_cabin=request.cabin)
                for seg in inbound_raw
            )

        booking_url = raw_offer.get("booking_url")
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
                provider_verified=False,
                independent_booking_verified=False,
                observed_at=observed_at,
                raw_payload=dict(raw_offer),
            )
        except ValueError as exc:
            raise ProviderResponseError(
                f"Duffel offer failed normalization validation: {exc}",
                provider=self.name,
            ) from None

    def search_fares(self, request: ProviderSearchRequest) -> ProviderSearchResult:
        if not self.live_enabled:
            raise ProviderDisabledError(
                "DuffelAdapter live_enabled is False; live provider calls are disabled",
                provider=self.name,
            )
        if not self.api_token:
            raise ProviderAuthError(
                "Duffel API token is not configured",
                provider=self.name,
            )

        url = f"{self.base_url}/air/offer_requests"
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Duffel-Version": "v2",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        body = self._build_request_body(request)

        attempt = 0
        while True:
            try:
                response = self._client.post(
                    url,
                    params={"return_offers": "true"},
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
                    "Duffel offer request timed out after retries",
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
                    f"Duffel HTTP transport failure: {type(exc).__name__}",
                    provider=self.name,
                    retryable=True,
                ) from None

            if response.status_code in (401, 403):
                raise ProviderAuthError(
                    f"Duffel authorization failed (HTTP {response.status_code})",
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
                    "Duffel rate limit exceeded (HTTP 429)",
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
                    f"Duffel server error (HTTP {response.status_code})",
                    provider=self.name,
                    retryable=True,
                )
            if response.status_code not in (200, 201):
                raise ProviderResponseError(
                    f"Duffel returned unexpected HTTP {response.status_code}",
                    provider=self.name,
                )
            break

        try:
            payload = response.json()
            raw_offers = payload["data"]["offers"]
        except (ValueError, KeyError, TypeError):
            raise ProviderResponseError(
                "Malformed Duffel offer_requests JSON payload",
                provider=self.name,
            ) from None

        if not isinstance(raw_offers, list):
            raise ProviderResponseError(
                "Duffel response 'data.offers' must be a list",
                provider=self.name,
            )

        observed_at = utc_now()
        offers = tuple(
            self._normalize_offer(offer, request, observed_at)
            for offer in raw_offers[: request.max_results]
        )
        request_id = (
            response.headers.get("x-request-id")
            or str(payload.get("data", {}).get("id") or uuid4().hex)
        )

        return ProviderSearchResult(
            provider=self.name,
            request_id=request_id,
            observed_at=observed_at,
            offers=offers,
            dry_run=False,
            quota_consumed=False,
        )
