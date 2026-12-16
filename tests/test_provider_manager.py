from decimal import Decimal

import pytest

from app.provider_manager import (
    Provider,
    ProviderManager,
    TaskType,
    create_provider_manager,
)
from app.providers.base import (
    BaseProviderAdapter,
    ProviderDisabledError,
    QuotaExceededError,
)
from app.providers.schemas import (
    ItinerarySegment,
    NormalizedFareOffer,
    ProviderSearchRequest,
    ProviderSearchResult,
    utc_now,
)


class FakeAdapter(BaseProviderAdapter):
    name = "Amadeus"

    def __init__(self, call_log: list[str]) -> None:
        self.call_log = call_log

    def search_fares(self, request: ProviderSearchRequest) -> ProviderSearchResult:
        self.call_log.append("adapter")
        offer = NormalizedFareOffer(
            provider=self.name,
            provider_offer_id="fake-1",
            origin_code=request.origin_code,
            destination_code=request.destination_code,
            departure_date=request.departure_date,
            return_date=request.return_date,
            trip_type="ROUND_TRIP" if request.return_date else "ONE_WAY",
            cabin=request.cabin,
            passengers=request.passengers,
            total_price=Decimal("39000"),
            currency="INR",
            outbound_segments=(
                ItinerarySegment(
                    origin=request.origin_code,
                    destination=request.destination_code,
                    departure_at="2027-02-10T10:00:00Z",
                    arrival_at="2027-02-11T10:00:00Z",
                    marketing_carrier="AC",
                ),
            ),
            inbound_segments=(
                ItinerarySegment(
                    origin=request.destination_code,
                    destination=request.origin_code,
                    departure_at="2027-02-24T10:00:00Z",
                    arrival_at="2027-02-24T20:00:00Z",
                    marketing_carrier="AC",
                ),
            ),
        )
        return ProviderSearchResult(
            provider=self.name,
            request_id="req-1",
            observed_at=utc_now(),
            offers=(offer,),
        )


def sample_request() -> ProviderSearchRequest:
    return ProviderSearchRequest(
        origin_code="YYZ",
        destination_code="DEL",
        departure_date="2027-02-10",
        return_date="2027-02-24",
    )


def test_default_providers_are_disabled():
    manager = create_provider_manager()

    assert manager.eligible_providers(TaskType.FARE_SEARCH) == []
    assert manager.eligible_providers(TaskType.SCHEDULES) == []


def test_execute_fare_search_dry_run_consumes_no_quota_or_adapter():
    calls: list[str] = []

    def fake_quota(**_kwargs) -> bool:
        calls.append("quota")
        return True

    manager = ProviderManager(quota_consumer=fake_quota)
    manager.register(
        Provider(
            name="Amadeus",
            supported_tasks={TaskType.FARE_SEARCH},
            endpoint_by_task={TaskType.FARE_SEARCH: "flight_offers_search"},
            enabled=True,
        )
    )
    manager.register_adapter(FakeAdapter(calls))

    result = manager.execute_fare_search(sample_request())

    assert result.dry_run is True
    assert result.quota_consumed is False
    assert result.offers == ()
    assert calls == []


def test_execute_fare_search_reserves_quota_before_calling_adapter():
    calls: list[str] = []

    def fake_quota(**kwargs) -> bool:
        assert kwargs["provider"] == "Amadeus"
        assert kwargs["endpoint"] == "flight_offers_search"
        calls.append("quota")
        return True

    manager = ProviderManager(quota_consumer=fake_quota)
    manager.register(
        Provider(
            name="Amadeus",
            supported_tasks={TaskType.FARE_SEARCH},
            endpoint_by_task={TaskType.FARE_SEARCH: "flight_offers_search"},
            monthly_limits={TaskType.FARE_SEARCH: 100},
            enabled=True,
        )
    )
    manager.register_adapter(FakeAdapter(calls))

    result = manager.execute_fare_search(sample_request(), dry_run=False)

    assert calls == ["quota", "adapter"]
    assert result.dry_run is False
    assert result.quota_consumed is True
    assert len(result.offers) == 1


def test_execute_fare_search_blocks_adapter_when_quota_exhausted():
    calls: list[str] = []

    def fake_quota(**_kwargs) -> bool:
        calls.append("quota")
        return False

    manager = ProviderManager(quota_consumer=fake_quota)
    manager.register(
        Provider(
            name="Amadeus",
            supported_tasks={TaskType.FARE_SEARCH},
            endpoint_by_task={TaskType.FARE_SEARCH: "flight_offers_search"},
            enabled=True,
        )
    )
    manager.register_adapter(FakeAdapter(calls))

    with pytest.raises(QuotaExceededError):
        manager.execute_fare_search(sample_request(), dry_run=False)
    assert calls == ["quota"]


def test_execute_fare_search_fails_when_no_enabled_adapter():
    manager = create_provider_manager()
    with pytest.raises(ProviderDisabledError):
        manager.execute_fare_search(sample_request(), dry_run=False)
