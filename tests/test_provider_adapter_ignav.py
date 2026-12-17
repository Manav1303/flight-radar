from decimal import Decimal

import httpx
import pytest

from app.providers.base import (
    ProviderAuthError,
    ProviderDisabledError,
    ProviderRateLimitError,
    ProviderResponseError,
)
from app.providers.ignav import IgnAvAdapter
from app.providers.schemas import ProviderSearchRequest


def sample_ignav_round_trip_payload() -> dict:
    return {
        "origin": "YYZ",
        "destination": "DEL",
        "departure_date": "2027-02-10",
        "return_date": "2027-02-24",
        "observed_at": "2026-12-17T07:00:00Z",
        "itineraries": [
            {
                "ignav_id": "ignav-offer-1",
                "price": {
                    "amount": 38900,
                    "currency": "INR",
                    "status": "verified",
                },
                "outbound": {
                    "carrier": "Air Canada",
                    "duration_minutes": 900,
                    "segments": [
                        {
                            "marketing_carrier_code": "AC",
                            "flight_number": "42",
                            "departure_airport": "YYZ",
                            "departure_time_local": "2027-02-10T18:00:00",
                            "arrival_airport": "DEL",
                            "arrival_time_local": "2027-02-11T21:00:00",
                            "duration_minutes": 900,
                        }
                    ],
                },
                "return": {
                    "carrier": "Air Canada",
                    "duration_minutes": 930,
                    "segments": [
                        {
                            "marketing_carrier_code": "AC",
                            "flight_number": "43",
                            "departure_airport": "DEL",
                            "departure_time_local": "2027-02-24T02:00:00",
                            "arrival_airport": "YYZ",
                            "arrival_time_local": "2027-02-24T12:30:00",
                            "duration_minutes": 930,
                        }
                    ],
                },
                "cabin_class": "economy",
            }
        ],
    }


def test_ignav_adapter_disabled_by_default():
    adapter = IgnAvAdapter(api_key="test-key")
    req = ProviderSearchRequest("YYZ", "DEL", "2027-02-10", "2027-02-24")
    with pytest.raises(ProviderDisabledError):
        adapter.search_fares(req)


def test_ignav_adapter_normalizes_round_trip_and_protects_key():
    secret_key = "ignav_super_secret_key_999"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/fares/round-trip"
        assert request.headers["X-Api-Key"] == secret_key
        return httpx.Response(200, json=sample_ignav_round_trip_payload())

    adapter = IgnAvAdapter(
        api_key=secret_key,
        live_enabled=True,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    res = adapter.search_fares(
        ProviderSearchRequest("YYZ", "DEL", "2027-02-10", "2027-02-24")
    )

    assert res.provider == "IgnAv"
    assert len(res.offers) == 1
    offer = res.offers[0]
    assert offer.provider_offer_id == "ignav-offer-1"
    assert offer.total_price == Decimal("38900")
    assert offer.currency == "INR"
    assert offer.provider_verified is True
    assert offer.independent_booking_verified is False
    assert offer.booking_url is None
    assert offer.outbound_stops == 0
    assert offer.inbound_stops == 0


def test_ignav_adapter_handles_auth_rate_limit_and_malformed_errors():
    secret_key = "ignav_secret_key_abc"
    req = ProviderSearchRequest("YYZ", "DEL", "2027-02-10", "2027-02-24")

    auth_adapter = IgnAvAdapter(
        api_key=secret_key,
        live_enabled=True,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(401))
        ),
    )
    with pytest.raises(ProviderAuthError) as exc_auth:
        auth_adapter.search_fares(req)
    assert secret_key not in str(exc_auth.value)

    rate_adapter = IgnAvAdapter(
        api_key=secret_key,
        live_enabled=True,
        max_retries=1,
        sleep_fn=lambda _s: None,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(429))
        ),
    )
    with pytest.raises(ProviderRateLimitError):
        rate_adapter.search_fares(req)

    bad_adapter = IgnAvAdapter(
        api_key=secret_key,
        live_enabled=True,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"itineraries": [{"price": {}}]})
            )
        ),
    )
    with pytest.raises(ProviderResponseError):
        bad_adapter.search_fares(req)
