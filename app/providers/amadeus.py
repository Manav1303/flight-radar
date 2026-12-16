from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import re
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

AMADEUS_BASE_URLS = {
    "test": "https://test.api.amadeus.com",
    "production": "https://api.amadeus.com",
}

_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?)?$"
)


def parse_iso_duration_minutes(duration: str | None) -> int | None:
    """Parse an ISO-8601 duration such as ``PT14H35M`` into total minutes."""
    if not duration:
        return None
    match = _ISO_DURATION_RE.fullmatch(duration.strip().upper())
    if not match:
        return None
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    return days * 1440 + hours * 60 + minutes


def _parse_retry_after(header_value: str | None, max_delay: float) -> float | None:
    if not header_value:
        return None
    try:
        parsed = float(header_value.strip())
    except ValueError:
        return None
    if parsed < 0:
        return 0.0
    return min(parsed, max_delay)


class AmadeusAdapter(BaseProviderAdapter):
    """
    Isolated Amadeus Flight Offers Search adapter.

    Live HTTP calls remain disabled by default (``live_enabled=False``) unless
    explicitly enabled by configuration or harness. Never logs or exposes API
    secrets or bearer tokens in exceptions.
    """

    name = "Amadeus"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        env: str | None = None,
        live_enabled: bool = False,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        max_retry_delay_seconds: float = 5.0,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = (
            settings.amadeus_api_key if api_key is None else api_key
        ).strip()
        self.api_secret = (
            settings.amadeus_api_secret if api_secret is None else api_secret
        ).strip()
        resolved_env = (settings.amadeus_env if env is None else env).strip().lower()
        if resolved_env not in AMADEUS_BASE_URLS:
            raise ValueError(f"Unsupported Amadeus environment: {resolved_env!r}")

        self.env = resolved_env
        self.base_url = AMADEUS_BASE_URLS[resolved_env]
        self.live_enabled = live_enabled
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.max_retry_delay_seconds = max_retry_delay_seconds
        self._sleep = sleep_fn
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout_seconds)
        self._access_token: str | None = None
        self._token_expires_at = utc_now()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _ensure_credentials(self) -> None:
        if not self.api_key or not self.api_secret:
            raise ProviderAuthError(
                "Amadeus API credentials are not configured",
                provider=self.name,
            )

    def _authenticate(self) -> str:
        now = utc_now()
        if self._access_token and now < self._token_expires_at:
            return self._access_token

        self._ensure_credentials()
        token_url = f"{self.base_url}/v1/security/oauth2/token"
        try:
            response = self._client.post(
                token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.api_key,
                    "client_secret": self.api_secret,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self.timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                "Amadeus authentication timed out", provider=self.name
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderAuthError(
                f"Amadeus authentication request failed: {type(exc).__name__}",
                provider=self.name,
            ) from exc

        if response.status_code in (401, 403):
            raise ProviderAuthError(
                f"Amadeus authentication rejected (HTTP {response.status_code})",
                provider=self.name,
            )
        if response.status_code != 200:
            raise ProviderResponseError(
                f"Amadeus auth returned HTTP {response.status_code}",
                provider=self.name,
            )

        try:
            payload = response.json()
            token = str(payload["access_token"])
            expires_in = int(payload.get("expires_in", 1799))
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderResponseError(
                "Malformed Amadeus authentication response",
                provider=self.name,
            ) from exc

        if not token:
            raise ProviderResponseError(
                "Empty access_token in Amadeus authentication response",
                provider=self.name,
            )

        self._access_token = token
        # Refresh 30s before expiry to prevent edge-of-window failures
        ttl_seconds = max(1, expires_in - 30)
        self._token_expires_at = utc_now() + timedelta(seconds=ttl_seconds)
        return token

    def _build_query_params(self, request: ProviderSearchRequest) -> dict[str, Any]:
        params: dict[str, Any] = {
            "originLocationCode": request.origin_code,
            "destinationLocationCode": request.destination_code,
            "departureDate": request.departure_date,
            "adults": request.passengers,
            "travelClass": request.cabin,
            "max": request.max_results,
        }
        if request.return_date is not None:
            params["returnDate"] = request.return_date
        if request.currency is not None:
            params["currencyCode"] = request.currency
        if request.non_stop:
            params["nonStop"] = "true"
        return params

    def _normalize_segment(
        self,
        raw_seg: dict[str, Any],
        *,
        fallback_cabin: str,
        segment_cabins: dict[str, str],
    ) -> ItinerarySegment:
        try:
            dep = raw_seg["departure"]
            arr = raw_seg["arrival"]
            carrier = str(raw_seg["carrierCode"]).strip().upper()
            number = raw_seg.get("number")
            operating = raw_seg.get("operating", {}) or {}
            operating_code = operating.get("carrierCode")
            seg_id = str(raw_seg.get("id", ""))
            return ItinerarySegment(
                origin=str(dep["iataCode"]),
                destination=str(arr["iataCode"]),
                departure_at=str(dep["at"]),
                arrival_at=str(arr["at"]),
                marketing_carrier=carrier,
                operating_carrier=(
                    str(operating_code).strip().upper() if operating_code else None
                ),
                flight_number=str(number).strip() if number is not None else None,
                duration_minutes=parse_iso_duration_minutes(raw_seg.get("duration")),
                cabin=segment_cabins.get(seg_id, fallback_cabin),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderResponseError(
                f"Malformed Amadeus segment: {exc}",
                provider=self.name,
            ) from exc

    def _normalize_offer(
        self,
        raw_offer: dict[str, Any],
        request: ProviderSearchRequest,
        observed_at: Any,
    ) -> NormalizedFareOffer:
        try:
            offer_id = str(raw_offer["id"])
            price_block = raw_offer["price"]
            raw_total = price_block.get("grandTotal", price_block.get("total"))
            total_price = Decimal(str(raw_total))
            currency = str(price_block["currency"])
            itineraries = raw_offer["itineraries"]
        except (KeyError, TypeError, InvalidOperation) as exc:
            raise ProviderResponseError(
                f"Malformed Amadeus offer pricing/itinerary structure: {exc}",
                provider=self.name,
            ) from exc

        if not isinstance(itineraries, list) or not itineraries:
            raise ProviderResponseError(
                "Amadeus offer missing itineraries",
                provider=self.name,
            )

        segment_cabins: dict[str, str] = {}
        for tp in raw_offer.get("travelerPricings", []) or []:
            for detail in tp.get("fareDetailsBySegment", []) or []:
                seg_id = str(detail.get("segmentId", ""))
                cabin_val = detail.get("cabin")
                if seg_id and cabin_val:
                    segment_cabins[seg_id] = str(cabin_val).strip().upper()

        outbound_raw = itineraries[0].get("segments") if isinstance(itineraries[0], dict) else None
        if not isinstance(outbound_raw, list) or not outbound_raw:
            raise ProviderResponseError(
                "Amadeus offer missing outbound segments",
                provider=self.name,
            )
        outbound_segments = tuple(
            self._normalize_segment(
                seg, fallback_cabin=request.cabin, segment_cabins=segment_cabins
            )
            for seg in outbound_raw
        )

        inbound_segments: tuple[ItinerarySegment, ...] = ()
        trip_type = "ROUND_TRIP" if request.return_date is not None else "ONE_WAY"
        if trip_type == "ROUND_TRIP":
            if len(itineraries) < 2 or not isinstance(itineraries[1], dict):
                raise ProviderResponseError(
                    "Round-trip Amadeus offer missing inbound itinerary",
                    provider=self.name,
                )
            inbound_raw = itineraries[1].get("segments")
            if not isinstance(inbound_raw, list) or not inbound_raw:
                raise ProviderResponseError(
                    "Round-trip Amadeus offer missing inbound segments",
                    provider=self.name,
                )
            inbound_segments = tuple(
                self._normalize_segment(
                    seg, fallback_cabin=request.cabin, segment_cabins=segment_cabins
                )
                for seg in inbound_raw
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
                booking_url=None,  # Search API does not provide a consumer booking URL
                provider_verified=False,
                independent_booking_verified=False,
                observed_at=observed_at,
                raw_payload=dict(raw_offer),
            )
        except ValueError as exc:
            raise ProviderResponseError(
                f"Amadeus offer failed normalization validation: {exc}",
                provider=self.name,
            ) from exc

    def search_fares(self, request: ProviderSearchRequest) -> ProviderSearchResult:
        if not self.live_enabled:
            raise ProviderDisabledError(
                "AmadeusAdapter live_enabled is False; live provider calls are disabled",
                provider=self.name,
            )

        url = f"{self.base_url}/v2/shopping/flight-offers"
        params = self._build_query_params(request)

        auth_retried = False
        attempt = 0

        while True:
            token = self._authenticate()
            try:
                response = self._client.get(
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=self.timeout_seconds,
                )
            except httpx.TimeoutException as exc:
                if attempt < self.max_retries:
                    delay = min(
                        self.backoff_seconds * (2**attempt),
                        self.max_retry_delay_seconds,
                    )
                    attempt += 1
                    self._sleep(delay)
                    continue
                raise ProviderTimeoutError(
                    "Amadeus fare search timed out after retries",
                    provider=self.name,
                ) from exc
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
                    f"Amadeus HTTP transport failure: {type(exc).__name__}",
                    provider=self.name,
                    retryable=True,
                ) from exc

            if response.status_code == 401 and not auth_retried:
                self._access_token = None
                auth_retried = True
                continue

            if response.status_code in (401, 403):
                raise ProviderAuthError(
                    f"Amadeus authorization failed (HTTP {response.status_code})",
                    provider=self.name,
                )

            if response.status_code == 429:
                retry_after = _parse_retry_after(
                    response.headers.get("Retry-After"),
                    self.max_retry_delay_seconds,
                )
                if attempt < self.max_retries:
                    delay = (
                        retry_after
                        if retry_after is not None
                        else min(
                            self.backoff_seconds * (2**attempt),
                            self.max_retry_delay_seconds,
                        )
                    )
                    attempt += 1
                    self._sleep(delay)
                    continue
                raise ProviderRateLimitError(
                    "Amadeus rate limit exceeded (HTTP 429)",
                    provider=self.name,
                    retry_after_seconds=retry_after,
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
                    f"Amadeus server error (HTTP {response.status_code})",
                    provider=self.name,
                    retryable=True,
                )

            if response.status_code != 200:
                raise ProviderResponseError(
                    f"Amadeus returned unexpected HTTP {response.status_code}",
                    provider=self.name,
                )

            break

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderResponseError(
                "Invalid JSON in Amadeus fare search response",
                provider=self.name,
            ) from exc

        raw_offers = payload.get("data")
        if not isinstance(raw_offers, list):
            raise ProviderResponseError(
                "Amadeus fare search response missing 'data' list",
                provider=self.name,
            )

        observed_at = utc_now()
        normalized_offers = tuple(
            self._normalize_offer(offer, request, observed_at)
            for offer in raw_offers
        )
        request_id = (
            response.headers.get("ama-request-id")
            or response.headers.get("x-request-id")
            or uuid4().hex
        )

        return ProviderSearchResult(
            provider=self.name,
            request_id=request_id,
            observed_at=observed_at,
            offers=normalized_offers,
            dry_run=False,
            quota_consumed=False,
        )
