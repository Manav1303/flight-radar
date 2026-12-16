from copy import deepcopy
import httpx

from app.agents.airport_agent import AirportAgent
from app.agents.base import AgentContext, AgentStatus
from app.agents.events import EventBus
from app.agents.fare_agent import FareAgent
from app.agents.orchestrator import Orchestrator
from app.agents.registry import AgentRegistry
from app.agents.route_agent import RouteAgent
from app.agents.validation_agent import ValidationAgent
from app.database.airport_repository import AirportRepository
from app.database.fare_observations import FareObservationRepository
from app.database.routes import RouteRepository
from tests.test_airport_repository import FakeSupabaseClient
from tests.test_fare_agent import make_live_amadeus_manager
from tests.test_fare_observations import InsertFakeSupabase
from tests.test_fare_validation import amadeus_valid_fixture, duffel_valid_fixture
from tests.test_provider_adapter_amadeus import sample_amadeus_payload
from tests.test_route_agent import build_tables


def test_validation_agent_segregates_valid_and_rejected_offers():
    bus = EventBus()
    events = []
    bus.subscribe("validation.rejected", events.append)
    bus.subscribe("validation.completed", events.append)

    bad_offer = deepcopy(duffel_valid_fixture())
    bad_offer["total_price_str"] = "0"

    agent = ValidationAgent(event_bus=bus)
    result = agent.run(
        AgentContext(
            scan_id="val-1",
            data={
                "validation_request": {
                    "offers": [amadeus_valid_fixture(), bad_offer],
                }
            },
        )
    )

    assert result.status == AgentStatus.SUCCESS
    assert result.data["summary"] == {
        "total_checked": 2,
        "valid_count": 1,
        "rejected_count": 1,
    }
    assert len(result.data["valid_offers"]) == 1
    assert result.data["valid_offers"][0]["validation_status"] == "valid"
    assert len(result.data["rejected_offers"]) == 1
    assert [e.event_type for e in events] == [
        "validation.rejected",
        "validation.completed",
    ]


def test_validation_agent_fails_on_missing_context_and_strict_all_rejected():
    agent = ValidationAgent()

    missing = agent.run(AgentContext(scan_id="missing"))
    assert missing.status == AgentStatus.FAILED

    bad_offer = deepcopy(amadeus_valid_fixture())
    bad_offer["currency"] = "12"
    strict_res = agent.run(
        AgentContext(
            scan_id="strict",
            data={
                "validation_request": {
                    "offers": [bad_offer],
                    "fail_on_all_rejected": True,
                }
            },
        )
    )
    assert strict_res.status == AgentStatus.FAILED


def test_validation_agent_handles_dry_run_fare_output_cleanly():
    agent = ValidationAgent()
    result = agent.run(
        AgentContext(
            scan_id="dry-val",
            data={"fare": {"dry_run": True, "offers": []}},
        )
    )
    assert result.status == AgentStatus.SUCCESS
    assert result.data["dry_run"] is True
    assert result.data["valid_offers"] == []


def test_orchestrator_chains_airport_route_fare_and_validation_agents():
    fake_db = FakeSupabaseClient(build_tables())
    obs_db = InsertFakeSupabase()
    bus = EventBus()
    emitted = []
    for ev_name in (
        "airport.nearby_discovered",
        "route.expanded",
        "fare.observed",
        "validation.completed",
    ):
        bus.subscribe(ev_name, lambda ev: emitted.append(ev.event_type))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1799})
        return httpx.Response(200, json=sample_amadeus_payload())

    airport_repo = AirportRepository(supabase=fake_db)
    route_repo = RouteRepository(supabase=fake_db)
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
            observation_repository=FareObservationRepository(supabase=obs_db),
            event_bus=bus,
        )
    )
    registry.register(ValidationAgent(event_bus=bus))

    context = AgentContext(
        scan_id="chain-4-scan",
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
    results = orchestrator.run(context, ["airport", "route", "fare", "validation"])

    assert len(results) == 4
    assert all(r.status == AgentStatus.SUCCESS for r in results)
    assert context.data["validation"]["summary"] == {
        "total_checked": 1,
        "valid_count": 1,
        "rejected_count": 0,
    }
    assert emitted == [
        "airport.nearby_discovered",
        "route.expanded",
        "fare.observed",
        "validation.completed",
    ]
