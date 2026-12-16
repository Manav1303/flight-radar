from app.agents.airport_agent import AirportAgent
from app.agents.base import AgentContext, AgentStatus
from app.agents.events import EventBus
from app.agents.orchestrator import Orchestrator
from app.agents.registry import AgentRegistry
from app.database.airport_repository import AirportRepository
from tests.test_airport_repository import FakeSupabaseClient, sample_airports


def build_test_dataset():
    airports = sample_airports() + [
        # Inside 150 km bounding box near corner, but > 110 km Haversine distance
        {
            "source_record_id": 1960,
            "ident": "CYXU",
            "airport_type": "medium_airport",
            "name": "London International Airport",
            "latitude": 43.0356,
            "longitude": -81.1539,
            "scheduled_service": True,
            "iata_code": "YXU",
            "icao_code": "CYXU",
            "country_code": "CA",
        },
        # Scheduled service but missing IATA code (ineligible for fare search)
        {
            "source_record_id": 1961,
            "ident": "CA-0001",
            "airport_type": "small_airport",
            "name": "No-IATA Scheduled Strip",
            "latitude": 43.6500,
            "longitude": -79.5500,
            "scheduled_service": True,
            "iata_code": None,
            "icao_code": None,
            "country_code": "CA",
        },
        # Heliport inside radius with IATA (ineligible airport_type)
        {
            "source_record_id": 1962,
            "ident": "CA-HELI",
            "airport_type": "heliport",
            "name": "Downtown Heliport",
            "latitude": 43.6400,
            "longitude": -79.4000,
            "scheduled_service": True,
            "iata_code": "HLP",
            "icao_code": None,
            "country_code": "CA",
        },
    ]
    alternates = [
        {
            "id": "alt-1",
            "primary_airport_id": 1934,
            "alternate_airport_id": 1941,
            "distance_km": 19.2,
            "status": "approved",
        }
    ]
    return {"airports": airports, "airport_alternates": alternates}


def test_airport_agent_lookup_success_and_events():
    bus = EventBus()
    events = []
    bus.subscribe("airport.resolved", events.append)

    repo = AirportRepository(supabase=FakeSupabaseClient(build_test_dataset()))
    agent = AirportAgent(repository=repo, event_bus=bus)

    context = AgentContext(
        scan_id="scan-1",
        data={"airport_request": {"mode": "lookup", "identifier": "YYZ"}},
    )
    result = agent.run(context)

    assert result.status == AgentStatus.SUCCESS
    assert result.agent_name == "airport"
    assert result.data["airport"]["iata_code"] == "YYZ"
    assert result.data["airport"]["search_eligible"] is True
    assert len(result.data["approved_alternates"]) == 1
    assert len(events) == 1
    assert events[0].payload["iata_code"] == "YYZ"


def test_airport_agent_batch_lookup_and_nearby_limit():
    repo = AirportRepository(supabase=FakeSupabaseClient(build_test_dataset()))
    agent = AirportAgent(repository=repo)

    batch_result = agent.run(
        AgentContext(
            scan_id="scan-batch",
            data={"airport_request": {"mode": "lookup", "identifiers": ["YYZ", "BUF"]}},
        )
    )
    assert batch_result.status == AgentStatus.SUCCESS
    assert [a["iata_code"] for a in batch_result.data["airports"]] == ["YYZ", "BUF"]

    limited_result = agent.run(
        AgentContext(
            scan_id="scan-limit",
            data={
                "airport_request": {
                    "mode": "nearby",
                    "identifier": "YYZ",
                    "radius_km": 115.0,
                    "limit": 2,
                }
            },
        )
    )
    assert limited_result.status == AgentStatus.SUCCESS
    assert [c["iata_code"] for c in limited_result.data["candidates"]] == ["YTZ", "YHM"]
    assert limited_result.data["summary"]["eligible_count"] == 2


def test_airport_agent_nearby_applies_exact_radius_and_eligibility():
    bus = EventBus()
    discovered_events = []
    bus.subscribe("airport.nearby_discovered", discovered_events.append)

    repo = AirportRepository(supabase=FakeSupabaseClient(build_test_dataset()))
    agent = AirportAgent(repository=repo, event_bus=bus)

    # YYZ -> YTZ (~19 km), YHM (~61 km), YKF (~65 km), BUF (~109 km), YXU (~143 km)
    # Using radius_km=115.0 excludes YXU (>115 km) even if inside bounding box,
    # excludes YYZ itself, and places CA-0001 & CA-HELI in excluded_candidates.
    context = AgentContext(
        scan_id="scan-2",
        data={
            "airport_request": {
                "mode": "nearby",
                "identifier": "YYZ",
                "radius_km": 115.0,
            }
        },
    )
    result = agent.run(context)

    assert result.status == AgentStatus.SUCCESS
    assert result.data["primary_airport"]["iata_code"] == "YYZ"

    candidate_iatas = [item["iata_code"] for item in result.data["candidates"]]
    assert candidate_iatas == ["YTZ", "YHM", "YKF", "BUF"]
    assert all(item["candidate_status"] == "discovered_candidate" for item in result.data["candidates"])

    # Verify distances are sorted ascending and within radius
    distances = [item["distance_km"] for item in result.data["candidates"]]
    assert distances == sorted(distances)
    assert all(d <= 115.0 for d in distances)

    # Ineligible in-radius airports are tracked separately with explicit reasons
    excluded_idents = {item["ident"]: item["ineligibility_reason"] for item in result.data["excluded_candidates"]}
    assert excluded_idents == {
        "CA-HELI": "unsupported airport_type: heliport",
        "CA-0001": "missing valid IATA code",
    }

    # Approved alternates remain distinct from discovered geographic candidates
    assert len(result.data["approved_alternates"]) == 1
    assert result.data["approved_alternates"][0]["alternate_airport_id"] == 1941
    assert len(discovered_events) == 1
    assert discovered_events[0].payload["eligible_count"] == 4


def test_airport_agent_fails_on_missing_context_unknown_airport_and_invalid_input():
    repo = AirportRepository(supabase=FakeSupabaseClient(build_test_dataset()))
    agent = AirportAgent(repository=repo)

    missing = agent.run(AgentContext(scan_id="s1"))
    assert missing.status == AgentStatus.FAILED

    unknown = agent.run(
        AgentContext(
            scan_id="s2",
            data={"airport_request": {"mode": "lookup", "identifier": "NOPE"}},
        )
    )
    assert unknown.status == AgentStatus.FAILED

    bad_radius = agent.run(
        AgentContext(
            scan_id="s3",
            data={"airport_request": {"mode": "nearby", "identifier": "YYZ", "radius_km": -10}},
        )
    )
    assert bad_radius.status == AgentStatus.FAILED

    bad_mode = agent.run(
        AgentContext(
            scan_id="s4",
            data={"airport_request": {"mode": "invalid", "identifier": "YYZ"}},
        )
    )
    assert bad_mode.status == AgentStatus.FAILED


def test_airport_agent_integrates_with_orchestrator_and_event_bus():
    bus = EventBus()
    received_types = []
    for event_type in ("agent.started", "airport.resolved", "airport.nearby_discovered", "agent.completed"):
        bus.subscribe(event_type, lambda event: received_types.append(event.event_type))

    repo = AirportRepository(supabase=FakeSupabaseClient(build_test_dataset()))
    registry = AgentRegistry()
    registry.register(AirportAgent(repository=repo, event_bus=bus))

    context = AgentContext(
        scan_id="orch-scan-1",
        data={
            "airport_request": {
                "mode": "nearby",
                "identifier": "YYZ",
                "radius_km": 80.0,
            }
        },
    )
    orchestrator = Orchestrator(registry=registry, event_bus=bus)
    results = orchestrator.run(context, ["airport"])

    assert len(results) == 1
    assert results[0].status == AgentStatus.SUCCESS
    assert [c["iata_code"] for c in context.data["airport"]["candidates"]] == ["YTZ", "YHM", "YKF"]
    assert received_types == [
        "agent.started",
        "airport.resolved",
        "airport.nearby_discovered",
        "agent.completed",
    ]
