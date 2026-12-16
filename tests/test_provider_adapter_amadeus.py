from decimal import Decimal
import json

import httpx
import pytest

from app.providers.amadeus import AmadeusAdapter, parse_iso_duration_minutes
from app.providers.base import (
    ProviderAuthError,
    ProviderDisabledError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from app.providers.schemas import ProviderSearchRequest


def sample_request() -> ProviderSearchRequest:
    return ProviderSearchRequest(
        origin_code="YYZ",
        destination_code="DEL",
        departure_date="2027-02-10",
        return_date="2027-02-24",
        cabin="ECONOMY",
        passengers=1,
        currency="INR",
    )


def sample_amadeus_payload() -> dict:
    return {
        "data": [
            {
                "id": "offer-1",
                "price": {
                    "currency": "INR",
                    "total": "38950.00",
                    "grandTotal": "39450.50",
                },
                "itineraries": [
                    {
                        "duration": "PT17H15M",
                        "segments": [
                            {
                                "id": "1",
                                "departure": {"iataCode": "YYZ", "at": "2027-02-10T18:00:00Z"},
                                "arrival": {"iataCode": "LHR", "at": "2027-02-11T06:15:00Z"},
                                "carrierCode": "AC",
                                "number": "854",
                                "operating": {"carrierCode": "AC"},
                                "duration": "PT7H15M",
                            },
                            {
                                "id": "2",
                                "departure": {"iataCode": "LHR", "at": "2027-02-11T09:00:00Z"},
                                "arrival": {"iataCode": "DEL", "at": "2027-02-11T22:45:00Z"},
                                "carrierCode": "AI",
                                "number": "162",
                                "duration": "PT8H45M",
                            },
                        ],
                    },
                    {
                        "duration": "PT16H00M",
                        "segments": [
                            {
                                "id": "3",
                                "departure": {"iataCode": "DEL", "at": "2027-02-24T02:00:00Z"},
                                "arrival": {"iataCode": "YYZ", "at": "2027-02-24T12:30:00Z"},
                                "carrierCode": "AC",
                                "number": "43",
                                "duration": "PT15H30M",
                            }
                        ],
                    },
                ],
                "travelerPricings": [
                    {
                        "fareDetailsBySegment": [
                            {"segmentId": "1", "cabin": "ECONOMY"},
                            {"segmentId": "2", "cabin": "ECONOMY"},
                            {"segmentId": "3", "cabin": "ECONOMY"},
                        ]
                    }
                ],
            }
        ]
    }


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parse_iso_duration_minutes():
    assert parse_iso_duration_minutes("PT14H35M") == 875
    assert parse_iso_duration_minutes("PT45M") == 45
    assert parse_iso_duration_minutes("P1DT2H") == 1560
    assert parse_iso_duration_minutes("invalid") is None


def test_live_calls_disabled_by_default():
    called = []

    def handler(_request):
        called.append(True)
        return httpx.Response(500)

    adapter = AmadeusAdapter(
        api_key="test-key",
        api_secret="test-secret",
        http_client=make_client(handler),
    )

    with pytest.raises(ProviderDisabledError):
        adapter.search_fares(sample_request())
    assert called == []


def test_missing_credentials_raise_auth_error_without_leaking_secrets():
    adapter = AmadeusAdapter(
        api_key="",
        api_secret="",
        live_enabled=True,
        http_client=make_client(lambda _req: httpx.Response(500)),
    )
    with pytest.raises(ProviderAuthError):
        adapter.search_fares(sample_request())


def test_amadeus_normalizes_round_trip_offer_and_reuses_token():
    auth_calls = 0
    search_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal auth_calls, search_calls
        if request.url.path == "/v1/security/oauth2/token":
            auth_calls += 1
            return httpx.Response(200, json={"access_token": "tok-123", "expires_in": 1799})
        if request.url.path == "/v2/shopping/flight-offers":
            search_calls += 1
            assert request.headers["Authorization"] == "Bearer tok-123"
            return httpx.Response(
                200,
                json=sample_amadeus_payload(),
                headers={"ama-request-id": "req-abc"},
            )
        return httpx.Response(404)

    adapter = AmadeusAdapter(
        api_key="test-key",
        api_secret="super-secret-value",
        env="test",
        live_enabled=True,
        http_client=make_client(handler),
    )

    result1 = adapter.search_fares(sample_request())
    result2 = adapter.search_fares(sample_request())

    assert auth_calls == 1
    assert search_calls == 2
    assert result1.request_id == "req-abc"
    assert len(result1.offers) == 1

    offer = result1.offers[0]
    assert offer.provider == "Amadeus"
    assert offer.provider_offer_id == "offer-1"
    assert offer.total_price == Decimal("39450.50")
    assert offer.currency == "INR"
    assert offer.outbound_stops == 1
    assert offer.inbound_stops == 0
    assert offer.total_stops == 1
    assert offer.outbound_segments[0].duration_minutes == 435
    assert offer.booking_url is None
    assert offer.provider_verified is False
    assert offer.independent_booking_verified is False
    assert "AC854" in offer.itinerary_key
    assert offer.to_observation_record(scan_id="s1")["total_price"] == 39450.50
    assert result2.offers[0].itinerary_key == offer.itinerary_key


def test_amadeus_retries_rate_limit_and_recovers():
    attempts = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 1799})
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1.5"})
        return httpx.Response(200, json={"data": []})

    adapter = AmadeusAdapter(
        api_key="k",
        api_secret="s",
        live_enabled=True,
        max_retries=2,
        http_client=make_client(handler),
        sleep_fn=sleeps.append,
    )

    result = adapter.search_fares(sample_request())
    assert result.offers == ()
    assert attempts == 2
    assert sleeps == [1.5]


def test_amadeus_raises_rate_limit_when_retries_exhausted():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 1799})
        return httpx.Response(429, headers={"Retry-After": "2"})

    adapter = AmadeusAdapter(
        api_key="k",
        api_secret="s",
        live_enabled=True,
        max_retries=1,
        http_client=make_client(handler),
        sleep_fn=lambda _s: None,
    )

    with pytest.raises(ProviderRateLimitError) as exc_info:
        adapter.search_fares(sample_request())
    assert exc_info.value.retryable is True
    assert exc_info.value.retry_after_seconds == 2.0


def test_amadeus_retries_timeout_then_raises_provider_timeout_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 1799})
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = AmadeusAdapter(
        api_key="k",
        api_secret="s",
        live_enabled=True,
        max_retries=1,
        http_client=make_client(handler),
        sleep_fn=lambda _s: None,
    )

    with pytest.raises(ProviderTimeoutError):
        adapter.search_fares(sample_request())


def test_amadeus_refreshes_expired_token_on_401_and_fails_without_secret_leak():
    secret = "very-sensitive-secret-123"
    search_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal search_attempts
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok-new", "expires_in": 1799})
        search_attempts += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    adapter = AmadeusAdapter(
        api_key="my-key",
        api_secret=secret,
        live_enabled=True,
        http_client=make_client(handler),
    )

    with pytest.raises(ProviderAuthError) as exc_info:
        adapter.search_fares(sample_request())
    assert search_attempts == 2
    assert secret not in str(exc_info.value)


def test_amadeus_rejects_malformed_offer_payloads():
    bad_payload = {"data": [{"id": "bad-1", "price": {"currency": "INR", "grandTotal": "100"}, "itineraries": [{"segments": []}]}]}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1799})
        return httpx.Response(200, content=json.dumps(bad_payload))

    adapter = AmadeusAdapter(
        api_key="k",
        api_secret="s",
        live_enabled=True,
        http_client=make_client(handler),
    )

    with pytest.raises(ProviderResponseError):
        adapter.search_fares(sample_request())
