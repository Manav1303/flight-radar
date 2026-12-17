import httpx

from app.agents.airport_agent import AirportAgent
from app.agents.base import AgentContext, AgentStatus
from app.agents.events import EventBus
from app.agents.fare_agent import FareAgent
from app.agents.orchestrator import Orchestrator
from app.agents.registry import AgentRegistry
from app.agents.route_agent import RouteAgent
from app.database.airport_repository import AirportRepository
from app.database.fare_observations import FareObservationRepository
from app.database.routes import RouteRepository
from app.provider_manager import Provider, ProviderManager, TaskType
from app.providers.amadeus import AmadeusAdapter
from tests.test_airport_repository import FakeSupabaseClient
from tests.test_fare_observations import InsertFakeSupabase
from tests.test_provider_adapter_amadeus import sample_amadeus_payload
from tests.test_route_agent import build_tables


def make_live_amadeus_manager(handler, *, quota_fn=None) -> ProviderManager:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = AmadeusAdapter(
        api_key="test-key",
        api_secret="test-secret",
        env="test",
        live_enabled=True,
        max_retries=0,
        http_client=client,
    )
    manager = ProviderManager(quota_consumer=quota_fn or (lambda **_kw: True))
    manager.register(
        Provider(
            name="Amadeus",
            supported_tasks={TaskType.FARE_SEARCH},
            endpoint_by_task={TaskType.FARE_SEARCH: "flight_offers_search"},
            monthly_limits={TaskType.FARE_SEARCH: 100},
            enabled=True,
        )
    )
    manager.register_adapter(adapter)
    return manager


def sample_route_tasks() -> list[dict]:
    return [
        {
            "origin_code": "YYZ",
            "destination_code": "DEL",
            "priority": 1,
            "is_primary_pair": True,
            "alternate_distance_km": 0.0,
            "trip_type": "ROUND_TRIP",
            "date_start": "2027-02-10",
            "date_end": "2027-02-25",
            "min_trip_days": 14,
            "max_trip_days": 14,
            "passengers": 1,
            "cabin": "ECONOMY",
            "source_route_ids": ["11111111-1111-1111-1111-111111111111"],
        }
    ]


def test_fare_agent_dry_run_default_consumes_zero_quota_and_persists_nothing():
    quota_calls = []
    http_calls = []

    def handler(_req):
        http_calls.append(True)
        return httpx.Response(500)

    manager = make_live_amadeus_manager(
        handler,
        quota_fn=lambda **kw: quota_calls.append(kw) or True,
    )
    obs_db = InsertFakeSupabase()
    bus = EventBus()
    events = []
    for name in ("fare.planned", "fare.searched", "fare.observed"):
        bus.subscribe(name, events.append)

    agent = FareAgent(
        provider_manager=manager,
        observation_repository=FareObservationRepository(supabase=obs_db),
        event_bus=bus,
    )

    result = agent.run(
        AgentContext(
            scan_id="scan-dry",
            data={"fare_request": {"tasks": sample_route_tasks()}},
        )
    )

    assert result.status == AgentStatus.SUCCESS
    assert result.data["dry_run"] is True
    assert result.data["quota_consumed_count"] == 0
    assert result.data["observations_persisted"] == 0
    assert quota_calls == []
    assert http_calls == []
    assert obs_db.tables["fare_observations"] == []
    assert [e.event_type for e in events] == ["fare.planned", "fare.searched", "fare.searched", "fare.observed"]


def test_fare_agent_live_mode_normalizes_deduplicates_and_persists_observations():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1799})
        return httpx.Response(
            200,
            json=sample_amadeus_payload(),
            headers={"ama-request-id": "ama-req-1"},
        )

    quota_calls = []
    manager = make_live_amadeus_manager(
        handler,
        quota_fn=lambda **kw: quota_calls.append(kw) or True,
    )
    obs_db = InsertFakeSupabase()
    agent = FareAgent(
        provider_manager=manager,
        observation_repository=FareObservationRepository(supabase=obs_db),
    )

    result = agent.run(
        AgentContext(
            scan_id="scan-live-1",
            data={
                "fare_request": {
                    "tasks": sample_route_tasks(),
                    "dry_run": False,
                    "max_total_searches": 2,
                }
            },
        )
    )

    assert result.status == AgentStatus.SUCCESS
    assert result.data["dry_run"] is False
    assert result.data["searches_succeeded"] == 2
    assert result.data["quota_consumed_count"] == 2
    assert len(quota_calls) == 2
    # Both searches return identical itinerary -> deduplicated to 1 offer in scan
    assert len(result.data["offers"]) == 1
    assert result.data["deduplicated_offers_removed"] == 1
    assert result.data["observations_persisted"] == 1

    persisted = obs_db.tables["fare_observations"]
    assert len(persisted) == 1
    assert persisted[0]["scan_id"] == "scan-live-1"
    assert persisted[0]["route_id"] == "11111111-1111-1111-1111-111111111111"
    assert persisted[0]["booking_url"] is None
    assert persisted[0]["total_price"] == 39450.50


def test_fare_agent_records_partial_provider_outage_explicitly():
    call_num = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_num
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1799})
        call_num += 1
        if call_num == 1:
            return httpx.Response(200, json=sample_amadeus_payload())
        raise httpx.ReadTimeout("timeout", request=request)

    manager = make_live_amadeus_manager(handler)
    obs_db = InsertFakeSupabase()
    bus = EventBus()
    partial_events = []
    bus.subscribe("fare.partial_failure", partial_events.append)

    agent = FareAgent(
        provider_manager=manager,
        observation_repository=FareObservationRepository(supabase=obs_db),
        event_bus=bus,
    )

    result = agent.run(
        AgentContext(
            scan_id="scan-partial",
            data={
                "fare_request": {
                    "tasks": sample_route_tasks(),
                    "dry_run": False,
                    "max_total_searches": 2,
                }
            },
        )
    )

    assert result.status == AgentStatus.SUCCESS
    assert result.data["searches_succeeded"] == 1
    assert result.data["partial_failure"] is True
    assert len(result.data["errors"]) == 1
    assert result.data["errors"][0]["error_type"] == "ProviderTimeoutError"
    assert result.data["observations_persisted"] == 1
    assert len(partial_events) == 1


def test_fare_agent_fails_when_all_live_searches_fail_or_no_tasks():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1799})
        return httpx.Response(503)

    manager = make_live_amadeus_manager(handler)
    agent = FareAgent(
        provider_manager=manager,
        observation_repository=FareObservationRepository(supabase=InsertFakeSupabase()),
    )

    missing_res = agent.run(AgentContext(scan_id="missing"))
    assert missing_res.status == AgentStatus.FAILED

    failed_live = agent.run(
        AgentContext(
            scan_id="all-fail",
            data={
                "fare_request": {
                    "tasks": sample_route_tasks(),
                    "dry_run": False,
                    "max_total_searches": 1,
                }
            },
        )
    )
    assert failed_live.status == AgentStatus.FAILED


def test_orchestrator_chains_airport_route_and_fare_agents():
    fake_db = FakeSupabaseClient(build_tables())
    obs_db = InsertFakeSupabase()
    bus = EventBus()
    emitted = []
    for ev_name in ("airport.nearby_discovered", "route.expanded", "fare.observed"):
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

    context = AgentContext(
        scan_id="chain-3-scan",
        data={
            "airport_request": {"mode": "nearby", "identifier": "YYZ", "radius_km": 30.0},
            "route_request": {"constraints": {"alternate_source": "approved_only"}},
            "fare_request": {"dry_run": False, "max_total_searches": 2},
        },
    )

    orchestrator = Orchestrator(registry=registry, event_bus=bus)
    results = orchestrator.run(context, ["airport", "route", "fare"])

    assert len(results) == 3
    assert all(r.status == AgentStatus.SUCCESS for r in results)
    assert context.data["fare"]["observations_persisted"] == 1
    assert emitted == ["airport.nearby_discovered", "route.expanded", "fare.observed"]
