from decimal import Decimal

import httpx
import pytest

from app.database.subscriptions import (
    SubscriptionRepository,
    filter_deals_for_subscription,
)
from app.provider_manager import Provider, ProviderManager, TaskType
from app.providers.base import ProviderDisabledError, ProviderResponseError
from app.providers.duffel import DuffelAdapter
from app.providers.schemas import ProviderSearchRequest
from app.services.fx_feed import ExchangeRateFeedError, HttpExchangeRateProvider
from app.services.price_analytics import analyze_route_price_history
from app.services.regions import build_regional_constraints, get_region_preset
from app.services.reporting import (
    render_scan_html_dashboard,
    render_scan_markdown_report,
)
from tests.test_scan_engine_phase12 import FullFakeSupabase


def sample_duffel_response() -> dict:
    return {
        "data": {
            "id": "orq_123",
            "offers": [
                {
                    "id": "off_123",
                    "total_amount": "41200.00",
                    "total_currency": "INR",
                    "slices": [
                        {
                            "segments": [
                                {
                                    "origin": {"iata_code": "YYZ"},
                                    "destination": {"iata_code": "DXB"},
                                    "departing_at": "2027-03-01T21:00:00Z",
                                    "arriving_at": "2027-03-02T19:00:00Z",
                                    "marketing_carrier": {"iata_code": "EK"},
                                    "operating_carrier": {"iata_code": "EK"},
                                    "marketing_carrier_flight_number": "242",
                                    "duration": "PT13H00M",
                                },
                                {
                                    "origin": {"iata_code": "DXB"},
                                    "destination": {"iata_code": "BOM"},
                                    "departing_at": "2027-03-02T22:00:00Z",
                                    "arriving_at": "2027-03-03T02:30:00Z",
                                    "marketing_carrier": {"iata_code": "EK"},
                                    "marketing_carrier_flight_number": "500",
                                    "duration": "PT3H00M",
                                },
                            ]
                        },
                        {
                            "segments": [
                                {
                                    "origin": {"iata_code": "BOM"},
                                    "destination": {"iata_code": "YYZ"},
                                    "departing_at": "2027-03-16T03:00:00Z",
                                    "arriving_at": "2027-03-16T13:30:00Z",
                                    "marketing_carrier": {"iata_code": "AC"},
                                    "marketing_carrier_flight_number": "47",
                                    "duration": "PT15H00M",
                                }
                            ]
                        },
                    ],
                }
            ],
        }
    }


def test_duffel_adapter_disabled_by_default_and_normalizes_round_trip():
    req = ProviderSearchRequest(
        origin_code="YYZ",
        destination_code="BOM",
        departure_date="2027-03-01",
        return_date="2027-03-16",
    )

    disabled = DuffelAdapter(api_token="secret-duffel-tok")
    with pytest.raises(ProviderDisabledError):
        disabled.search_fares(req)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Duffel-Version"] == "v2"
        return httpx.Response(201, json=sample_duffel_response(), headers={"x-request-id": "duf-req-1"})

    live = DuffelAdapter(
        api_token="secret-duffel-tok",
        live_enabled=True,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    res = live.search_fares(req)
    assert res.provider == "Duffel"
    assert res.request_id == "duf-req-1"
    assert len(res.offers) == 1
    offer = res.offers[0]
    assert offer.total_price == Decimal("41200.00")
    assert offer.outbound_stops == 1
    assert offer.inbound_stops == 0
    assert offer.booking_url is None


def test_duffel_failover_when_amadeus_quota_exhausted():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json=sample_duffel_response())

    manager = ProviderManager(
        quota_consumer=lambda provider, **_kw: provider == "Duffel"
    )
    manager.register(
        Provider(
            name="Amadeus",
            supported_tasks={TaskType.FARE_SEARCH},
            endpoint_by_task={TaskType.FARE_SEARCH: "flight_offers_search"},
            enabled=True,
        )
    )
    manager.register(
        Provider(
            name="Duffel",
            supported_tasks={TaskType.FARE_SEARCH},
            endpoint_by_task={TaskType.FARE_SEARCH: "offer_requests"},
            enabled=True,
        )
    )
    manager.register_adapter(
        DuffelAdapter(
            api_token="tok",
            live_enabled=True,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    )
    # Register dummy Amadeus adapter key so both are eligible
    from tests.test_provider_manager import FakeAdapter

    manager.register_adapter(FakeAdapter([]))

    req = ProviderSearchRequest("YYZ", "BOM", "2027-03-01", "2027-03-16")
    res = manager.execute_fare_search(req, dry_run=False)
    assert res.provider == "Duffel"
    assert res.quota_consumed is True


def test_duffel_bad_json_raises_provider_response_error_without_secret_leak():
    token = "duffel_super_secret_token"
    adapter = DuffelAdapter(
        api_token=token,
        live_enabled=True,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="bad-json"))
        ),
    )
    with pytest.raises(ProviderResponseError) as exc_info:
        adapter.search_fares(ProviderSearchRequest("YYZ", "BOM", "2027-03-01", "2027-03-16"))
    assert token not in str(exc_info.value)


def test_http_exchange_rate_provider_caches_and_preserves_provenance():
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"rates": {"INR": 61.25}})

    disabled_fx = HttpExchangeRateProvider(live_enabled=False)
    assert disabled_fx.get_rate("CAD", "INR") is None

    live_fx = HttpExchangeRateProvider(
        live_enabled=True,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    q1 = live_fx.get_rate("CAD", "INR")
    q2 = live_fx.get_rate("CAD", "INR")
    assert q1 is not None and q2 is not None
    assert q1.rate == Decimal("61.25")
    assert q1.source == "frankfurter_ecb"
    assert calls == 1

    err_fx = HttpExchangeRateProvider(
        live_enabled=True,
        http_client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(503))),
    )
    with pytest.raises(ExchangeRateFeedError):
        err_fx.get_rate("CAD", "INR")


def test_price_analytics_computes_trend_percentiles_and_best_provider():
    obs = [
        {"total_price": 52000, "currency": "INR", "provider": "Amadeus", "departure_date": "2027-02-10", "observed_at": "2026-12-01T00:00:00Z"},
        {"total_price": 50000, "currency": "INR", "provider": "Amadeus", "departure_date": "2027-02-15", "observed_at": "2026-12-05T00:00:00Z"},
        {"total_price": 43000, "currency": "INR", "provider": "Duffel", "departure_date": "2027-03-10", "observed_at": "2026-12-10T00:00:00Z"},
        {"total_price": 39500, "currency": "INR", "provider": "Duffel", "departure_date": "2027-03-12", "observed_at": "2026-12-15T00:00:00Z"},
    ]
    summary = analyze_route_price_history("YYZ", "DEL", obs)
    assert summary.sample_count == 4
    assert summary.min_price == 39500.0
    assert summary.max_price == 52000.0
    assert summary.trend_direction == "falling"
    assert summary.best_provider == "Duffel"
    assert summary.best_departure_month == "2027-03"


def test_regions_and_subscriptions_filtering_and_reporting():
    constraints = build_regional_constraints(
        origin_region="CANADA",
        destination_region="GULF_MIDDLE_EAST",
    )
    assert constraints.allowed_origin_countries == frozenset({"CA"})
    assert "AE" in (constraints.allowed_destination_countries or set())
    assert "SA" in get_region_preset("GULF_MIDDLE_EAST").countries

    db = FullFakeSupabase(
        {
            "user_subscriptions": [
                {
                    "id": "sub-1",
                    "subscriber_name": "Toronto Deals",
                    "origin_code": "YYZ",
                    "destination_code": "DEL",
                    "preferred_cabin": "ECONOMY",
                    "max_price_inr": 42000,
                    "max_stops": 1,
                    "active": True,
                }
            ]
        }
    )
    subs = SubscriptionRepository(supabase=db).get_active_subscriptions()
    deals = [
        {"origin_code": "YYZ", "destination_code": "DEL", "departure_date": "2027-02-10", "return_date": "2027-02-24", "cabin": "ECONOMY", "converted_amount": 39500, "converted_currency": "INR", "total_stops": 1, "provider": "Amadeus", "deal_tier": "strong"},
        {"origin_code": "YYZ", "destination_code": "DEL", "departure_date": "2027-02-10", "return_date": "2027-02-24", "cabin": "ECONOMY", "converted_amount": 44000, "converted_currency": "INR", "total_stops": 1, "provider": "Duffel", "deal_tier": "opportunity"},
    ]
    matched = filter_deals_for_subscription(deals, subs[0])
    assert len(matched) == 1
    assert matched[0]["provider"] == "Amadeus"

    scan_summary = {"scan_id": "scan-r1", "status": "completed", "mode": "dry_run", "routes_checked": 1, "searches_performed": 0, "fares_found": 1, "quality": {"overall_status": "healthy"}}
    analytics = [analyze_route_price_history("YYZ", "DEL", [{"total_price": 39500, "currency": "INR", "provider": "Amadeus", "departure_date": "2027-02-10", "observed_at": "2026-12-15T00:00:00Z"}]).to_dict()]
    md = render_scan_markdown_report(scan_summary, deals=matched, analytics=analytics)
    html = render_scan_html_dashboard(scan_summary, deals=matched, analytics=analytics)
    assert "YYZ -> DEL" in md
    assert "39500 INR" in md
    assert "<h1>Flight Radar Dashboard (scan-r1)</h1>" in html
