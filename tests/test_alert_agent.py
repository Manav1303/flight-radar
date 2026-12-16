from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from app.agents.airport_agent import AirportAgent
from app.agents.alert_agent import AlertAgent
from app.agents.base import AgentContext, AgentStatus
from app.agents.deal_agent import DealAgent
from app.agents.events import EventBus
from app.agents.fare_agent import FareAgent
from app.agents.orchestrator import Orchestrator
from app.agents.registry import AgentRegistry
from app.agents.route_agent import RouteAgent
from app.agents.transit_agent import TransitAgent
from app.agents.validation_agent import ValidationAgent
from app.alerts.telegram import (
    TelegramClient,
    TelegramDeliveryError,
    TelegramDisabledError,
    build_alert_dedup_key,
    format_telegram_deal_message,
)
from app.database.airport_repository import AirportRepository
from app.database.alerts import AlertRepository
from app.database.fare_observations import FareObservationRepository
from app.database.routes import RouteRepository
from app.services.deal_scoring import DealThresholds, evaluate_offer_deal
from app.services.fare_validation import validate_fare_offers
from app.services.transit_analysis import assess_itinerary_transit
from tests.test_airport_repository import FakeSupabaseClient
from tests.test_fare_agent import make_live_amadeus_manager
from tests.test_fare_observations import InsertFakeSupabase
from tests.test_fare_validation import amadeus_valid_fixture, duffel_valid_fixture
from tests.test_provider_adapter_amadeus import sample_amadeus_payload
from tests.test_route_agent import build_tables


@dataclass
class AlertFakeResponse:
    data: list[dict[str, Any]]


class AlertFakeTable:
    def __init__(self, store: list[dict[str, Any]]) -> None:
        self._store = store
        self._op = "select"
        self._payload: dict[str, Any] = {}
        self._eq: list[tuple[str, Any]] = []
        self._in: list[tuple[str, set[Any]]] = []
        self._gte: list[tuple[str, Any]] = []
        self._limit: int | None = None

    def insert(self, row: dict[str, Any]) -> "AlertFakeTable":
        self._op = "insert"
        self._payload = dict(row)
        return self

    def select(self, *_args: Any) -> "AlertFakeTable":
        self._op = "select"
        return self

    def eq(self, col: str, val: Any) -> "AlertFakeTable":
        self._eq.append((col, val))
        return self

    def in_(self, col: str, vals: list[Any]) -> "AlertFakeTable":
        self._in.append((col, set(vals)))
        return self

    def gte(self, col: str, val: Any) -> "AlertFakeTable":
        self._gte.append((col, val))
        return self

    def limit(self, count: int) -> "AlertFakeTable":
        self._limit = count
        return self

    def execute(self) -> AlertFakeResponse:
        if self._op == "insert":
            row = dict(self._payload)
            row.setdefault("id", f"alert-{len(self._store) + 1}")
            self._store.append(row)
            return AlertFakeResponse(data=[row])

        matched = []
        for row in self._store:
            if any(row.get(c) != v for c, v in self._eq):
                continue
            if any(row.get(c) not in vs for c, vs in self._in):
                continue
            if any(str(row.get(c, "")) < str(v) for c, v in self._gte):
                continue
            matched.append(dict(row))
        if self._limit is not None:
            matched = matched[: self._limit]
        return AlertFakeResponse(data=matched)


class AlertFakeSupabase:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def table(self, name: str) -> AlertFakeTable:
        assert name == "alert_notifications"
        return AlertFakeTable(self.rows)


def ready_deal(fixture_fn=amadeus_valid_fixture) -> dict[str, Any]:
    batch = validate_fare_offers([fixture_fn()])
    evaluated = evaluate_offer_deal(
        batch.valid_offers[0],
        thresholds=DealThresholds(),
    )
    return assess_itinerary_transit(evaluated)


def test_format_telegram_deal_message_never_invents_booking_link():
    no_link_msg = format_telegram_deal_message(ready_deal(amadeus_valid_fixture))
    assert "[STRONG DEAL] YYZ -> DEL" in no_link_msg
    assert "39,450.50 INR" in no_link_msg
    assert "Amadeus" in no_link_msg
    assert "Booking link: Not supplied by provider" in no_link_msg

    with_link_msg = format_telegram_deal_message(ready_deal(duffel_valid_fixture))
    assert "https://example-booking.invalid/offers/off_0000999" in with_link_msg


def test_telegram_client_dry_run_disabled_guard_and_token_safety():
    called = []
    token = "secret-bot-token-999"

    def fail_handler(request: httpx.Request) -> httpx.Response:
        called.append(True)
        raise httpx.ReadTimeout("timeout", request=request)

    dry_client = TelegramClient(
        bot_token=token,
        chat_id="12345",
        http_client=httpx.Client(transport=httpx.MockTransport(fail_handler)),
    )
    res = dry_client.send_message("hello")
    assert res.status == "dry_run"
    assert res.dry_run is True
    assert called == []

    with pytest.raises(TelegramDisabledError):
        dry_client.send_message("hello", dry_run=False)

    live_timeout_client = TelegramClient(
        bot_token=token,
        chat_id="12345",
        live_enabled=True,
        http_client=httpx.Client(transport=httpx.MockTransport(fail_handler)),
    )
    with pytest.raises(TelegramDeliveryError) as exc_info:
        live_timeout_client.send_message("hello", dry_run=False)
    assert token not in str(exc_info.value)


def test_alert_agent_refuses_unvalidated_unqualified_and_infeasible_deals():
    agent = AlertAgent()

    unvalidated = ready_deal()
    unvalidated["validation_status"] = "rejected"
    assert (
        agent.run(
            AgentContext(scan_id="a1", data={"alert_request": {"deals": [unvalidated]}})
        ).status
        == AgentStatus.FAILED
    )

    unqualified = ready_deal()
    unqualified["qualified"] = False
    assert (
        agent.run(
            AgentContext(scan_id="a2", data={"alert_request": {"deals": [unqualified]}})
        ).status
        == AgentStatus.FAILED
    )

    infeasible = ready_deal()
    infeasible["transit_assessment"]["transit_feasible"] = False
    assert (
        agent.run(
            AgentContext(scan_id="a3", data={"alert_request": {"deals": [infeasible]}})
        ).status
        == AgentStatus.FAILED
    )


def test_alert_agent_live_sends_and_deduplicates_across_scans():
    sent_payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(request.content.decode("utf-8"))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 777}})

    tg = TelegramClient(
        bot_token="test-tok",
        chat_id="-100123",
        live_enabled=True,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    alert_db = AlertFakeSupabase()
    bus = EventBus()
    events = []
    for name in ("alert.formatted", "alert.sent", "alert.skipped"):
        bus.subscribe(name, events.append)

    agent = AlertAgent(
        telegram_client=tg,
        alert_repository=AlertRepository(supabase=alert_db),
        event_bus=bus,
    )

    deal = ready_deal()
    res1 = agent.run(
        AgentContext(
            scan_id="scan-1",
            data={"alert_request": {"deals": [deal, deepcopy(deal)], "dry_run": False}},
        )
    )
    assert res1.status == AgentStatus.SUCCESS
    assert res1.data["summary"]["sent_count"] == 1
    assert res1.data["summary"]["skipped_duplicate_count"] == 1
    assert len(sent_payloads) == 1

    # Second scan with same unchanged deal is suppressed by DB cooldown check
    res2 = agent.run(
        AgentContext(
            scan_id="scan-2",
            data={"alert_request": {"deals": [deal], "dry_run": False}},
        )
    )
    assert res2.status == AgentStatus.SUCCESS
    assert res2.data["summary"]["sent_count"] == 0
    assert res2.data["summary"]["skipped_duplicate_count"] == 1
    assert len(sent_payloads) == 1

    # Meaningful price drop produces a new dedup_key and sends a new alert
    cheaper = deepcopy(deal)
    cheaper["total_price"] = 35000.0
    cheaper["total_price_str"] = "35000.00"
    cheaper["original_amount"] = 35000.0
    assert build_alert_dedup_key(cheaper) != build_alert_dedup_key(deal)

    res3 = agent.run(
        AgentContext(
            scan_id="scan-3",
            data={"alert_request": {"deals": [cheaper], "dry_run": False}},
        )
    )
    assert res3.status == AgentStatus.SUCCESS
    assert res3.data["summary"]["sent_count"] == 1
    assert len(sent_payloads) == 2


def test_orchestrator_chains_seven_agents_end_to_end_with_dry_alert():
    fake_db = FakeSupabaseClient(build_tables())
    obs_db = InsertFakeSupabase()
    alert_db = AlertFakeSupabase()
    bus = EventBus()
    emitted = []
    for ev_name in (
        "airport.nearby_discovered",
        "route.expanded",
        "fare.observed",
        "validation.completed",
        "deal.qualified",
        "transit.assessed",
        "alert.dry_run",
    ):
        bus.subscribe(ev_name, lambda ev: emitted.append(ev.event_type))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1799})
        return httpx.Response(200, json=sample_amadeus_payload())

    airport_repo = AirportRepository(supabase=fake_db)
    route_repo = RouteRepository(supabase=fake_db)
    obs_repo = FareObservationRepository(supabase=obs_db)
    manager = make_live_amadeus_manager(handler)

    registry = AgentRegistry()
    registry.register(AirportAgent(repository=airport_repo, event_bus=bus))
    registry.register(
        RouteAgent(
            route_repository=route_repo,
            airport_repository=airport_repo,
            event_bus=bus,
        )
    )
    registry.register(
        FareAgent(
            provider_manager=manager,
            observation_repository=obs_repo,
            event_bus=bus,
        )
    )
    registry.register(ValidationAgent(event_bus=bus))
    registry.register(DealAgent(observation_repository=obs_repo, event_bus=bus))
    registry.register(TransitAgent(event_bus=bus))
    registry.register(
        AlertAgent(
            telegram_client=TelegramClient(live_enabled=False),
            alert_repository=AlertRepository(supabase=alert_db),
            event_bus=bus,
        )
    )

    context = AgentContext(
        scan_id="chain-7-scan",
        data={
            "airport_request": {"mode": "nearby", "identifier": "YYZ", "radius_km": 30.0},
            "route_request": {
                "routes": [
                    {
                        "id": "r-feb",
                        "origin_code": "YYZ",
                        "destination_code": "DEL",
                        "active": True,
                        "cabin": "ECONOMY",
                        "trip_type": "ROUND_TRIP",
                        "date_start": "2027-02-10",
                        "date_end": "2027-02-24",
                        "min_trip_days": 14,
                        "max_trip_days": 14,
                        "passengers": 1,
                    }
                ],
                "constraints": {"alternate_source": "approved_only"},
            },
            "fare_request": {"dry_run": False, "max_total_searches": 1},
            "alert_request": {"dry_run": True},
        },
    )

    orchestrator = Orchestrator(registry=registry, event_bus=bus)
    results = orchestrator.run(
        context,
        ["airport", "route", "fare", "validation", "deal", "transit", "alert"],
    )

    assert len(results) == 7
    assert all(r.status == AgentStatus.SUCCESS for r in results)
    assert context.data["alert"]["summary"]["dry_run_count"] == 1
    assert len(alert_db.rows) == 1
    assert alert_db.rows[0]["status"] == "dry_run"
    assert emitted == [
        "airport.nearby_discovered",
        "route.expanded",
        "fare.observed",
        "validation.completed",
        "deal.qualified",
        "transit.assessed",
        "alert.dry_run",
    ]
