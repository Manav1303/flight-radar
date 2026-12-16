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
from app.agents.transit_agent import TransitAgent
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


def test_transit_agent_ranks_smooth_deal_above_risky_deal_and_emits_events():
    bus = EventBus()
    events = []
    bus.subscribe("transit.risk_flagged", events.append)
    bus.subscribe("transit.assessed", events.append)

    smooth = duffel_valid_fixture()
    smooth["deal_score"] = 78.0

    risky = deepcopy(amadeus_valid_fixture())
    risky["deal_score"] = 80.0
    risky["self_transfer"] = True
    risky["outbound_segments"][1]["origin"] = "LGW"
    risky["outbound_segments"][1]["departure_at"] = "2027-02-11T06:40:00Z"  # 25m airport change!

    agent = TransitAgent(event_bus=bus)
    result = agent.run(
        AgentContext(
            scan_id="transit-1",
            data={"transit_request": {"offers": [risky, smooth]}},
        )
    )

    assert result.status == AgentStatus.SUCCESS
    assert result.data["summary"]["assessed_count"] == 2
    assert result.data["summary"]["feasible_count"] == 1
    assert result.data["summary"]["risky_count"] == 1
    assert result.data["summary"]["airport_change_count"] == 1
    assert result.data["assessed_deals"][0]["provider"] == "Duffel"
    assert [e.event_type for e in events] == ["transit.risk_flagged", "transit.assessed"]


def test_transit_agent_fails_on_missing_context_or_invalid_policy():
    agent = TransitAgent()

    assert agent.run(AgentContext(scan_id="missing")).status == AgentStatus.FAILED
    bad_policy = agent.run(
        AgentContext(
            scan_id="bad-pol",
            data={
                "transit_request": {
                    "offers": [],
                    "policy": {"min_feasible_minutes": -5},
                }
            },
        )
    )
    assert bad_policy.status == AgentStatus.FAILED


def test_orchestrator_chains_six_agents_through_transit():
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
        "transit.assessed",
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

    context = AgentContext(
        scan_id="chain-6-scan",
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
        context, ["airport", "route", "fare", "validation", "deal", "transit"]
    )

    assert len(results) == 6
    assert all(r.status == AgentStatus.SUCCESS for r in results)
    assert context.data["transit"]["summary"]["feasible_count"] == 1
    assert context.data["transit"]["assessed_deals"][0]["transit_assessment"]["transit_airports"] == ["LHR"]
    assert emitted == [
        "airport.nearby_discovered",
        "route.expanded",
        "fare.observed",
        "validation.completed",
        "deal.qualified",
        "transit.assessed",
    ]
