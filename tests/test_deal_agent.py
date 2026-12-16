from copy import deepcopy
import httpx

from app.agents.airport_agent import AirportAgent
from app.agents.base import AgentContext, AgentStatus
from app.agents.deal_agent import DealAgent
from app.agents.events import EventBus
from app.agents.fare_agent import FareAgent
from app.agents.orchestrator import Orchestrator
from app.agents.registry import AgentRegistry
from app.agents.route_agent import RouteAgent
from app.agents.validation_agent import ValidationAgent
from app.database.airport_repository import AirportRepository
from app.database.fare_observations import FareObservationRepository
from app.database.routes import RouteRepository
from app.services.fare_validation import validate_fare_offers
from tests.test_airport_repository import FakeSupabaseClient
from tests.test_fare_agent import make_live_amadeus_manager
from tests.test_fare_observations import InsertFakeSupabase
from tests.test_fare_validation import amadeus_valid_fixture, duffel_valid_fixture
from tests.test_provider_adapter_amadeus import sample_amadeus_payload
from tests.test_route_agent import build_tables


def test_deal_agent_refuses_unvalidated_offers():
    agent = DealAgent()
    unvalidated = amadeus_valid_fixture()  # missing validation_status="valid"

    result = agent.run(
        AgentContext(
            scan_id="deal-unval",
            data={"deal_request": {"offers": [unvalidated]}},
        )
    )
    assert result.status == AgentStatus.FAILED
    assert "ValidationAgent" in (result.error or "")


def test_deal_agent_evaluates_qualified_deals_with_history_and_events():
    bus = EventBus()
    events = []
    bus.subscribe("deal.evaluated", events.append)
    bus.subscribe("deal.qualified", events.append)

    obs_db = InsertFakeSupabase()
    obs_db.tables["fare_observations"].append(
        {
            "origin_code": "YYZ",
            "destination_code": "DEL",
            "cabin": "ECONOMY",
            "passengers": 1,
            "total_price": 55000.0,
            "currency": "INR",
            "observed_at": "2026-12-01T00:00:00+00:00",
        }
    )

    valid_batch = validate_fare_offers([amadeus_valid_fixture(), duffel_valid_fixture()])
    agent = DealAgent(
        observation_repository=FareObservationRepository(supabase=obs_db),
        event_bus=bus,
    )

    result = agent.run(
        AgentContext(
            scan_id="deal-1",
            data={
                "validation": {
                    "dry_run": False,
                    "valid_offers": valid_batch.valid_offers,
                }
            },
        )
    )

    assert result.status == AgentStatus.SUCCESS
    assert result.data["summary"]["evaluated_count"] == 2
    assert result.data["summary"]["qualified_count"] == 2
    assert result.data["summary"]["strong_count"] == 1
    assert result.data["summary"]["opportunity_count"] == 1
    assert result.data["qualified_deals"][0]["deal_tier"] == "strong"
    assert [e.event_type for e in events] == ["deal.evaluated", "deal.qualified"]


def test_deal_agent_fails_when_fx_missing_for_all_offers():
    cad_offer = deepcopy(amadeus_valid_fixture())
    cad_offer["currency"] = "CAD"
    valid_batch = validate_fare_offers([cad_offer])

    agent = DealAgent()
    result = agent.run(
        AgentContext(
            scan_id="deal-no-fx",
            data={"deal_request": {"offers": valid_batch.valid_offers}},
        )
    )
    assert result.status == AgentStatus.FAILED
    assert "exchange rate" in (result.error or "").lower()


def test_deal_agent_handles_dry_run_validation_output():
    agent = DealAgent()
    result = agent.run(
        AgentContext(
            scan_id="deal-dry",
            data={"validation": {"dry_run": True, "valid_offers": []}},
        )
    )
    assert result.status == AgentStatus.SUCCESS
    assert result.data["dry_run"] is True
    assert result.data["qualified_deals"] == []


def test_orchestrator_chains_five_agents_end_to_end():
    fake_db = FakeSupabaseClient(build_tables())
    obs_db = InsertFakeSupabase()
    bus = EventBus()
    emitted = []
    for ev_name in (
        "airport.nearby_discovered",
        "route.expanded",
        "fare.observed",
        "validation.completed",
        "deal.qualified",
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

    context = AgentContext(
        scan_id="chain-5-scan",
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
        },
    )

    orchestrator = Orchestrator(registry=registry, event_bus=bus)
    results = orchestrator.run(
        context, ["airport", "route", "fare", "validation", "deal"]
    )

    assert len(results) == 5
    assert all(r.status == AgentStatus.SUCCESS for r in results)
    assert context.data["deal"]["summary"]["strong_count"] == 1
    assert emitted == [
        "airport.nearby_discovered",
        "route.expanded",
        "fare.observed",
        "validation.completed",
        "deal.qualified",
    ]
