from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.agents.airport_agent import AirportAgent
from app.agents.alert_agent import AlertAgent
from app.agents.base import AgentContext, AgentStatus
from app.agents.deal_agent import DealAgent
from app.agents.events import EventBus
from app.agents.fare_agent import FareAgent
from app.agents.orchestrator import Orchestrator
from app.agents.quality_agent import QualityAgent
from app.agents.registry import AgentRegistry
from app.agents.route_agent import RouteAgent
from app.agents.transit_agent import TransitAgent
from app.agents.validation_agent import ValidationAgent
from app.alerts.telegram import TelegramClient
from app.config import settings
from app.database.airport_repository import AirportRepository
from app.database.alerts import AlertRepository
from app.database.client import get_supabase_client
from app.database.fare_observations import FareObservationRepository
from app.database.quota import get_quota_usage
from app.database.routes import RouteRepository, get_active_routes
from app.database.scan_runs import ScanRunRepository
from app.provider_manager import (
    Provider,
    ProviderManager,
    TaskType,
    create_provider_manager,
)
from app.providers.ignav import IgnAvAdapter
from app.services.cost_estimator import estimate_scan_cost
from app.services.currency import ExchangeRateQuote
from app.services.fx_feed import HttpExchangeRateProvider


def run_dry_scan() -> dict:
    """
    Run a planning-only scan.

    Reads active routes and records the scan in Supabase.
    Does not contact flight providers or consume API quota.
    """
    supabase = get_supabase_client()
    started_at = datetime.now(timezone.utc).isoformat()

    scan = supabase.table("scan_runs").insert({
        "started_at": started_at,
        "status": "running",
        "routes_checked": 0,
        "searches_performed": 0,
        "fares_found": 0,
        "metadata": {"mode": "dry_run"},
    }).execute()

    if not scan.data:
        raise RuntimeError("Could not create scan record in Supabase")

    scan_id = scan.data[0]["id"]

    try:
        routes = get_active_routes()

        route_summary = [
            {
                "origin": route["origin_code"],
                "destination": route["destination_code"],
                "cabin": route["cabin"],
                "trip_type": route["trip_type"],
                "departure_window": {
                    "start": route["date_start"],
                    "end": route["date_end"],
                },
            }
            for route in routes
        ]

        finished_at = datetime.now(timezone.utc).isoformat()

        supabase.table("scan_runs").update({
            "finished_at": finished_at,
            "status": "completed",
            "routes_checked": len(routes),
            "searches_performed": 0,
            "fares_found": 0,
            "metadata": {
                "mode": "dry_run",
                "provider_calls_made": 0,
                "quota_consumed": 0,
                "routes": route_summary,
            },
        }).eq("id", scan_id).execute()

        return {
            "scan_id": scan_id,
            "status": "completed",
            "routes_checked": len(routes),
            "searches_performed": 0,
            "fares_found": 0,
            "routes": route_summary,
        }

    except Exception as error:
        supabase.table("scan_runs").update({
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "status": "failed",
            "error_message": str(error),
        }).eq("id", scan_id).execute()
        raise


def _build_default_live_provider_manager() -> ProviderManager:
    manager = ProviderManager()
    manager.register(
        Provider(
            name="IgnAv",
            supported_tasks={TaskType.FARE_SEARCH},
            endpoint_by_task={
                TaskType.FARE_SEARCH: "flight_search",
            },
            monthly_limits={TaskType.FARE_SEARCH: settings.ignav_monthly_limit},
            enabled=True,
        )
    )
    manager.register_adapter(IgnAvAdapter(live_enabled=True))
    return manager


def run_agent_scan(
    *,
    live_providers: bool = False,
    live_alerts: bool = False,
    enforce_config_kill_switches: bool = True,
    max_searches_per_scan: int | None = None,
    scans_per_day: int = 1,
    allow_overlap: bool = False,
    stale_after_minutes: int | None = None,
    airport_request: Mapping[str, Any] | None = None,
    route_request: Mapping[str, Any] | None = None,
    deal_request: Mapping[str, Any] | None = None,
    transit_request: Mapping[str, Any] | None = None,
    supabase: Any | None = None,
    provider_manager: ProviderManager | None = None,
    telegram_client: TelegramClient | None = None,
    rate_lookup: Callable[[str, str], ExchangeRateQuote | None] | None = None,
    usage_loader: Callable[[], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """
    Execute the full multi-agent Flight Radar pipeline safely.

    Keeps live provider calls and live Telegram alerts disabled by default and
    prevents overlapping active scans via ``ScanRunRepository``.
    """
    effective_live_providers = live_providers and (
        settings.enable_live_providers if enforce_config_kill_switches else True
    )
    effective_live_alerts = live_alerts and (
        settings.enable_live_alerts if enforce_config_kill_switches else True
    )
    search_cap = (
        settings.max_searches_per_scan
        if max_searches_per_scan is None
        else max_searches_per_scan
    )
    stale_minutes = (
        settings.stale_scan_timeout_minutes
        if stale_after_minutes is None
        else stale_after_minutes
    )

    cost_envelope = estimate_scan_cost(
        searches_per_scan=search_cap if effective_live_providers else 0,
        scans_per_day=scans_per_day,
        monthly_quota_limit=settings.ignav_monthly_limit,
        cost_per_search=Decimal(settings.estimated_cost_per_search),
    ).to_dict()

    client = supabase or get_supabase_client()
    scan_repo = ScanRunRepository(supabase=client)

    stale_closed = scan_repo.mark_stale_scans_failed(
        stale_after_minutes=stale_minutes
    )
    if not allow_overlap:
        active = scan_repo.has_active_scan(stale_after_minutes=stale_minutes)
        if active is not None:
            return {
                "status": "skipped_overlap",
                "active_scan_id": active.get("id"),
                "stale_closed": stale_closed,
                "cost_envelope": cost_envelope,
            }

    scan_id = scan_repo.create_scan(
        metadata={
            "mode": "live" if effective_live_providers else "dry_run",
            "live_providers": effective_live_providers,
            "live_alerts": effective_live_alerts,
            "max_searches_per_scan": search_cap,
            "cost_envelope": cost_envelope,
        }
    )

    bus = EventBus()
    airport_repo = AirportRepository(supabase=client)
    route_repo = RouteRepository(supabase=client)
    obs_repo = FareObservationRepository(supabase=client)
    alert_repo = AlertRepository(supabase=client)

    active_provider_manager = provider_manager or (
        _build_default_live_provider_manager()
        if effective_live_providers
        else create_provider_manager()
    )
    active_telegram = telegram_client or TelegramClient(
        live_enabled=effective_live_alerts
    )
    active_usage_loader = usage_loader or (lambda: get_quota_usage(supabase=client))
    active_rate_lookup = rate_lookup or (
        HttpExchangeRateProvider(live_enabled=True).get_rate
        if effective_live_providers
        else None
    )

    quality_agent = QualityAgent(
        event_bus=bus,
        usage_loader=active_usage_loader,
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
            provider_manager=active_provider_manager,
            observation_repository=obs_repo,
            event_bus=bus,
        )
    )
    registry.register(ValidationAgent(event_bus=bus))
    registry.register(
        DealAgent(
            observation_repository=obs_repo,
            rate_lookup=active_rate_lookup,
            event_bus=bus,
        )
    )
    registry.register(TransitAgent(event_bus=bus))
    registry.register(
        AlertAgent(
            telegram_client=active_telegram,
            alert_repository=alert_repo,
            event_bus=bus,
        )
    )
    registry.register(quality_agent)

    context_data: dict[str, Any] = {
        "route_request": dict(route_request or {}),
        "fare_request": {
            "dry_run": not effective_live_providers,
            "max_total_searches": search_cap,
            "persist_observations": effective_live_providers,
        },
        "deal_request": dict(deal_request or {}),
        "transit_request": dict(transit_request or {}),
        "alert_request": {
            "dry_run": not effective_live_alerts,
            "persist_records": True,
        },
    }
    if airport_request is not None:
        context_data["airport_request"] = dict(airport_request)

    agent_sequence = [
        *(["airport"] if airport_request is not None else []),
        "route",
        "fare",
        "validation",
        "deal",
        "transit",
        "alert",
        "quality",
    ]

    context = AgentContext(scan_id=scan_id, data=context_data)
    orchestrator = Orchestrator(registry=registry, event_bus=bus)
    results = orchestrator.run(context, agent_sequence)

    failed_result = next(
        (res for res in results if res.status != AgentStatus.SUCCESS), None
    )
    if failed_result is not None:
        diag = quality_agent.run(context)
        error_msg = (
            f"Agent '{failed_result.agent_name}' failed: {failed_result.error}"
        )
        scan_repo.fail_scan(
            scan_id,
            error_msg,
            metadata={
                "mode": "live" if effective_live_providers else "dry_run",
                "failed_agent": failed_result.agent_name,
                "cost_envelope": cost_envelope,
                "quality": diag.data,
            },
        )
        return {
            "scan_id": scan_id,
            "status": "failed",
            "failed_agent": failed_result.agent_name,
            "error": error_msg,
            "cost_envelope": cost_envelope,
            "quality": diag.data,
        }

    route_summary = context.data.get("route", {}).get("summary", {})
    fare_data = context.data.get("fare", {})
    alert_data = context.data.get("alert", {})
    quality_data = context.data.get("quality", {})

    routes_checked = int(route_summary.get("total_routes_input", 0) or 0)
    searches_performed = (
        int(fare_data.get("searches_succeeded", 0) or 0)
        if effective_live_providers
        else 0
    )
    fares_found = len(fare_data.get("offers") or [])

    scan_repo.complete_scan(
        scan_id,
        routes_checked=routes_checked,
        searches_performed=searches_performed,
        fares_found=fares_found,
        metadata={
            "mode": "live" if effective_live_providers else "dry_run",
            "live_providers": effective_live_providers,
            "live_alerts": effective_live_alerts,
            "quota_consumed_count": fare_data.get("quota_consumed_count", 0),
            "request_ids": fare_data.get("request_ids", []),
            "alerts_summary": alert_data.get("summary", {}),
            "cost_envelope": cost_envelope,
            "quality_status": quality_data.get("overall_status"),
            "quality_findings": quality_data.get("findings", []),
        },
    )

    return {
        "scan_id": scan_id,
        "status": "completed",
        "mode": "live" if effective_live_providers else "dry_run",
        "routes_checked": routes_checked,
        "searches_performed": searches_performed,
        "fares_found": fares_found,
        "alerts_summary": alert_data.get("summary", {}),
        "cost_envelope": cost_envelope,
        "quality": quality_data,
    }


if __name__ == "__main__":
    result = run_dry_scan()

    print("\nFLIGHT RADAR — DRY SCAN")
    print("=" * 40)
    print(f"Status: {result['status']}")
    print(f"Routes checked: {result['routes_checked']}")
    print(f"Searches performed: {result['searches_performed']}")
    print(f"Fares found: {result['fares_found']}")

    for route in result["routes"]:
        print(
            f"{route['origin']} -> {route['destination']} | "
            f"{route['departure_window']['start']} to "
            f"{route['departure_window']['end']}"
        )

    print("\nNo flight-provider API calls were made.")
