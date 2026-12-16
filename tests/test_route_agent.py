from app.agents.airport_agent import AirportAgent
from app.agents.base import AgentContext, AgentStatus
from app.agents.events import EventBus
from app.agents.orchestrator import Orchestrator
from app.agents.registry import AgentRegistry
from app.agents.route_agent import RouteAgent
from app.database.airport_repository import AirportRepository
from app.database.routes import RouteRepository
from tests.test_airport_repository import FakeSupabaseClient, sample_airports


def build_tables():
    airports = sample_airports() + [
        {
            "source_record_id": 26559,
            "ident": "VIDP",
            "airport_type": "large_airport",
            "name": "Indira Gandhi International Airport",
            "latitude": 28.5665,
            "longitude": 77.1031,
            "scheduled_service": True,
            "iata_code": "DEL",
            "icao_code": "VIDP",
            "country_code": "IN",
            "continent": "AS",
        },
        {
            "source_record_id": 26434,
            "ident": "VABB",
            "airport_type": "large_airport",
            "name": "Chhatrapati Shivaji Maharaj International Airport",
            "latitude": 19.0887,
            "longitude": 72.8679,
            "scheduled_service": True,
            "iata_code": "BOM",
            "icao_code": "VABB",
            "country_code": "IN",
            "continent": "AS",
        },
    ]
    # Add continent="NA" on sample airports for continent filtering tests
    for row in airports:
        row.setdefault("continent", "NA")

    alternates = [
        {
            "id": "alt-1",
            "primary_airport_id": 1934,
            "alternate_airport_id": 1941,  # YTZ
            "distance_km": 19.2,
            "status": "approved",
        },
        {
            "id": "alt-2",
            "primary_airport_id": 1934,
            "alternate_airport_id": 1945,  # YHM (pending -> ignored by approved_only)
            "distance_km": 61.3,
            "status": "pending",
        },
    ]
    routes = [
        {
            "id": "r-yyz-del",
            "origin_code": "YYZ",
            "destination_code": "DEL",
            "active": True,
            "cabin": "ECONOMY",
            "trip_type": "ROUND_TRIP",
            "date_start": "2027-01-01",
            "date_end": "2027-01-15",
            "min_trip_days": 7,
            "max_trip_days": 10,
            "passengers": 1,
        }
    ]
    return {
        "airports": airports,
        "airport_alternates": alternates,
        "flight_routes": routes,
    }


def test_route_agent_loads_active_routes_and_expands_approved_alternates():
    fake_db = FakeSupabaseClient(build_tables())
    bus = EventBus()
    events = []
    bus.subscribe("route.loaded", events.append)
    bus.subscribe("route.expanded", events.append)

    agent = RouteAgent(
        route_repository=RouteRepository(supabase=fake_db),
        airport_repository=AirportRepository(supabase=fake_db),
        event_bus=bus,
    )

    result = agent.run(AgentContext(scan_id="scan-route-1"))

    assert result.status == AgentStatus.SUCCESS
    pairs = [(t["origin_code"], t["destination_code"]) for t in result.data["tasks"]]
    assert pairs == [("YYZ", "DEL"), ("YTZ", "DEL")]
    assert result.data["summary"]["total_estimated_queries"] > 0
    assert [e.event_type for e in events] == ["route.loaded", "route.expanded"]


def test_route_agent_expands_nearby_candidates_with_country_constraint():
    fake_db = FakeSupabaseClient(build_tables())
    agent = RouteAgent(
        route_repository=RouteRepository(supabase=fake_db),
        airport_repository=AirportRepository(supabase=fake_db),
    )

    context = AgentContext(
        scan_id="scan-route-nearby",
        data={
            "route_request": {
                "constraints": {
                    "alternate_source": "nearby_candidates",
                    "origin_radius_km": 120.0,
                    "allowed_origin_countries": ["CA"],
                }
            }
        },
    )
    result = agent.run(context)

    assert result.status == AgentStatus.SUCCESS
    origins = [t["origin_code"] for t in result.data["tasks"]]
    # BUF (~109 km, US) is filtered out by allowed_origin_countries=["CA"]
    assert origins == ["YYZ", "YTZ", "YHM", "YKF"]
    assert "BUF" not in origins


def test_route_agent_fails_when_no_routes_or_budget_exceeded_strict():
    tables = build_tables()
    tables["flight_routes"] = []
    empty_db = FakeSupabaseClient(tables)
    agent = RouteAgent(
        route_repository=RouteRepository(supabase=empty_db),
        airport_repository=AirportRepository(supabase=empty_db),
    )
    assert agent.run(AgentContext(scan_id="empty")).status == AgentStatus.FAILED

    full_db = FakeSupabaseClient(build_tables())
    strict_agent = RouteAgent(
        route_repository=RouteRepository(supabase=full_db),
        airport_repository=AirportRepository(supabase=full_db),
    )
    strict_res = strict_agent.run(
        AgentContext(
            scan_id="strict-budget",
            data={
                "route_request": {
                    "constraints": {
                        "max_total_queries": 1,
                        "fail_on_budget_exceeded": True,
                    }
                }
            },
        )
    )
    assert strict_res.status == AgentStatus.FAILED
    assert "max_total_queries" in (strict_res.error or "")


def test_orchestrator_chains_airport_agent_into_route_agent():
    fake_db = FakeSupabaseClient(build_tables())
    bus = EventBus()
    event_types = []
    for name in (
        "agent.started",
        "airport.resolved",
        "airport.nearby_discovered",
        "route.loaded",
        "route.expanded",
        "agent.completed",
    ):
        bus.subscribe(name, lambda ev: event_types.append(ev.event_type))

    airport_repo = AirportRepository(supabase=fake_db)
    route_repo = RouteRepository(supabase=fake_db)

    registry = AgentRegistry()
    registry.register(AirportAgent(repository=airport_repo, event_bus=bus))
    registry.register(
        RouteAgent(
            route_repository=route_repo,
            airport_repository=airport_repo,
            event_bus=bus,
        )
    )

    context = AgentContext(
        scan_id="orch-chain-1",
        data={
            "airport_request": {
                "mode": "nearby",
                "identifier": "YYZ",
                "radius_km": 80.0,
            },
            "route_request": {
                "constraints": {
                    "alternate_source": "approved_and_nearby",
                    "origin_radius_km": 80.0,
                }
            },
        },
    )
    orchestrator = Orchestrator(registry=registry, event_bus=bus)
    results = orchestrator.run(context, ["airport", "route"])

    assert len(results) == 2
    assert all(r.status == AgentStatus.SUCCESS for r in results)
    origins = [t["origin_code"] for t in context.data["route"]["tasks"]]
    assert origins == ["YYZ", "YTZ", "YHM", "YKF"]
    assert "route.expanded" in event_types
