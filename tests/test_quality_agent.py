from datetime import datetime, timedelta, timezone
import httpx

from app.agents.airport_agent import AirportAgent
from app.agents.alert_agent import AlertAgent
from app.agents.base import AgentContext, AgentStatus
from app.agents.deal_agent import DealAgent
from app.agents.events import AgentEvent, EventBus
from app.agents.fare_agent import FareAgent
from app.agents.orchestrator import Orchestrator
from app.agents.quality_agent import QualityAgent
from app.agents.registry import AgentRegistry
from app.agents.route_agent import RouteAgent
from app.agents.transit_agent import TransitAgent
from app.agents.validation_agent import ValidationAgent
from app.alerts.telegram import TelegramClient
from app.database.airport_repository import AirportRepository
from app.database.alerts import AlertRepository
from app.database.fare_observations import FareObservationRepository
from app.database.routes import RouteRepository
from app.services.quality_monitor import (
    QualityThresholds,
    ScanEventTracker,
    evaluate_scan_quality,
)
from tests.test_airport_repository import FakeSupabaseClient
from tests.test_alert_agent import AlertFakeSupabase
from tests.test_fare_agent import make_live_amadeus_manager
from tests.test_fare_observations import InsertFakeSupabase
from tests.test_provider_adapter_amadeus import sample_amadeus_payload
from tests.test_route_agent import build_tables


def test_scan_event_tracker_records_deterministic_timings():
    ticks = iter([10.0, 10.25])
    tracker = ScanEventTracker(clock=lambda: next(ticks))
    bus = EventBus()
    tracker.attach(bus)

    bus.publish(AgentEvent("agent.started", "airport", {"scan_id": "s1"}))
    bus.publish(AgentEvent("agent.completed", "airport", {"scan_id": "s1"}))

    assert tracker.agent_outcomes["s1"]["airport"]["status"] == "completed"
    assert tracker.agent_outcomes["s1"]["airport"]["duration_ms"] == 250.0


def test_evaluate_scan_quality_detects_degraded_and_failed_signals():
    now = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
    stale_time = (now - timedelta(hours=4)).isoformat()

    report = evaluate_scan_quality(
        scan_id="diag-1",
        context_data={
            "fare": {
                "searches_attempted": 4,
                "searches_succeeded": 2,
                "quota_consumed_count": 4,
                "errors": [{"error": "timeout"}, {"error": "429"}],
                "offers": [{"observed_at": stale_time, "booking_url": None}],
            },
            "validation": {
                "summary": {"total_checked": 4, "valid_count": 1, "rejected_count": 3},
                "valid_offers": [{"observed_at": stale_time, "booking_url": None}],
            },
            "alert": {"summary": {"failed_count": 1}},
        },
        agent_outcomes={"route": {"status": "failed", "error": "No active routes"}},
        provider_usage_rows=[
            {
                "provider": "Amadeus",
                "endpoint": "flight_offers_search",
                "request_count": 85,
                "request_limit": 100,
            }
        ],
        thresholds=QualityThresholds(max_observation_age_minutes=60),
        now_utc=now,
    )

    codes = {f["code"] for f in report["findings"]}
    assert report["overall_status"] == "failed"
    assert {
        "agent_failed",
        "high_provider_error_rate",
        "high_validation_rejection_rate",
        "stale_observations",
        "alert_delivery_failures",
        "quota_threshold_warning",
    } <= codes


def test_quality_agent_diagnoses_mid_pipeline_orchestrator_failure():
    fake_db = FakeSupabaseClient({"airports": build_tables()["airports"], "airport_alternates": [], "flight_routes": []})
    bus = EventBus()
    warning_events = []
    bus.subscribe("quality.warning", warning_events.append)

    airport_repo = AirportRepository(supabase=fake_db)
    route_repo = RouteRepository(supabase=fake_db)
    quality_agent = QualityAgent(event_bus=bus)

    registry = AgentRegistry()
    registry.register(AirportAgent(repository=airport_repo, event_bus=bus))
    registry.register(
        RouteAgent(
            route_repository=route_repo,
            airport_repository=airport_repo,
            event_bus=bus,
        )
    )
    registry.register(quality_agent)

    context = AgentContext(
        scan_id="fail-scan-1",
        data={"airport_request": {"mode": "lookup", "identifier": "YYZ"}},
    )
    orchestrator = Orchestrator(registry=registry, event_bus=bus)
    pipeline_results = orchestrator.run(context, ["airport", "route"])

    assert pipeline_results[-1].status == AgentStatus.FAILED
    diag = quality_agent.run(context)
    assert diag.status == AgentStatus.SUCCESS
    assert diag.data["overall_status"] == "failed"
    assert diag.data["agent_outcomes"]["airport"]["status"] == "completed"
    assert diag.data["agent_outcomes"]["route"]["status"] == "failed"
    assert any(f["component"] == "route" for f in diag.data["findings"])
    assert len(warning_events) == 1


def test_orchestrator_runs_complete_nine_component_runtime_team():
    fake_db = FakeSupabaseClient(build_tables())
    obs_db = InsertFakeSupabase()
    alert_db = AlertFakeSupabase()
    bus = EventBus()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1799})
        return httpx.Response(200, json=sample_amadeus_payload())

    airport_repo = AirportRepository(supabase=fake_db)
    route_repo = RouteRepository(supabase=fake_db)
    obs_repo = FareObservationRepository(supabase=obs_db)
    alert_repo = AlertRepository(supabase=alert_db)
    manager = make_live_amadeus_manager(handler)

    # Register QualityAgent first with shared EventBus so it observes all stages
    quality_agent = QualityAgent(
        event_bus=bus,
        usage_loader=lambda: [
            {
                "provider": "Amadeus",
                "endpoint": "flight_offers_search",
                "request_count": 1,
                "request_limit": 100,
            }
        ],
    )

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
            alert_repository=alert_repo,
            event_bus=bus,
        )
    )
    registry.register(quality_agent)

    context = AgentContext(
        scan_id="full-team-scan",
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
        [
            "airport",
            "route",
            "fare",
            "validation",
            "deal",
            "transit",
            "alert",
            "quality",
        ],
    )

    assert len(results) == 8
    assert all(r.status == AgentStatus.SUCCESS for r in results)
    report = context.data["quality"]
    assert report["overall_status"] == "healthy"
    assert report["provider_health"]["searches_succeeded"] == 1
    assert report["data_quality"]["valid_count"] == 1
    assert report["quota_status"][0]["utilization_ratio"] == 0.01
    assert all(
        report["agent_outcomes"][name]["status"] == "completed"
        for name in ("airport", "route", "fare", "validation", "deal", "transit", "alert")
    )
