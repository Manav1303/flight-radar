from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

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
from app.config import settings
from app.database.airport_repository import AirportRepository
from app.database.alerts import AlertRepository
from app.database.client import get_supabase_client
from app.database.fare_observations import FareObservationRepository
from app.database.quota import get_quota_usage
from app.database.routes import RouteRepository
from app.database.scan_runs import ScanRunRepository
from app.provider_manager import ProviderManager, create_provider_manager
from app.services.fx_feed import HttpExchangeRateProvider
from app.services.scan_engine import _build_default_live_provider_manager


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def load_dashboard_state(supabase: Any | None = None) -> dict[str, Any]:
    """Load recent scans, observations, and quota telemetry for the HUD."""
    client = supabase or get_supabase_client()
    scans_res = (
        client.table("scan_runs")
        .select("id,started_at,finished_at,status,routes_checked,searches_performed,fares_found,metadata")
        .order("started_at", desc=True)
        .limit(8)
        .execute()
    )
    obs_res = (
        client.table("fare_observations")
        .select("origin_code,destination_code,departure_date,return_date,total_price,currency,provider,observed_at")
        .order("observed_at", desc=True)
        .limit(30)
        .execute()
    )
    usage_rows = get_quota_usage(supabase=client)
    routes_rows = RouteRepository(supabase=client).get_active_routes()

    return {
        "server_time_utc": datetime.now(timezone.utc).isoformat(),
        "live_providers_enabled": settings.enable_live_providers,
        "live_alerts_enabled": settings.enable_live_alerts,
        "active_routes": [
            {
                "origin_code": r.get("origin_code"),
                "destination_code": r.get("destination_code"),
                "date_start": r.get("date_start"),
                "date_end": r.get("date_end"),
            }
            for r in routes_rows
        ],
        "recent_scans": scans_res.data or [],
        "recent_observations": obs_res.data or [],
        "quota_usage": usage_rows,
    }


def execute_dashboard_scan(
    payload: dict[str, Any],
    *,
    supabase: Any | None = None,
    provider_manager: ProviderManager | None = None,
    telegram_client: TelegramClient | None = None,
    rate_lookup: Callable[[str, str], Any] | None = None,
) -> dict[str, Any]:
    """
    Execute the full 9-component agent team for a user-submitted
    From -> To -> Max Price search and return live EventBus + deal telemetry.
    """
    origin = str(payload.get("origin", "YYZ")).strip().upper()
    destination = str(payload.get("destination", "DEL")).strip().upper()
    dep_default = (date(2027, 2, 10)).isoformat()
    ret_default = (date(2027, 2, 24)).isoformat()
    departure_date = str(payload.get("departure_date") or dep_default).strip()
    return_date = str(payload.get("return_date") or ret_default).strip()

    max_price_inr = _safe_float(payload.get("max_price_inr"), 45000.0)
    if max_price_inr <= 0:
        raise ValueError("max_price_inr must be positive")
    strong_threshold = round(max_price_inr * 0.88, 2)

    radius_km = _safe_float(payload.get("radius_km"), 50.0)
    use_alternates = bool(payload.get("include_alternates", False))
    requested_live = str(payload.get("mode", "dry")).strip().lower() == "live"
    requested_alert = bool(payload.get("send_telegram", False))

    effective_live_providers = requested_live and settings.enable_live_providers
    effective_live_alerts = requested_alert and settings.enable_live_alerts

    dep_dt = date.fromisoformat(departure_date)
    ret_dt = date.fromisoformat(return_date)
    if ret_dt < dep_dt:
        raise ValueError("return_date cannot be earlier than departure_date")
    trip_days = max(1, (ret_dt - dep_dt).days)

    client = supabase or get_supabase_client()
    scan_repo = ScanRunRepository(supabase=client)
    scan_id = scan_repo.create_scan(
        metadata={
            "source": "dashboard",
            "mode": "live" if effective_live_providers else "dry_run",
            "origin": origin,
            "destination": destination,
            "max_price_inr": max_price_inr,
        }
    )

    bus = EventBus()
    event_stream: list[dict[str, Any]] = []

    def _capture(ev: AgentEvent) -> None:
        event_stream.append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "event_type": ev.event_type,
                "source": ev.source,
                "payload": dict(ev.payload),
            }
        )

    for ev_name in (
        "agent.started",
        "agent.completed",
        "agent.failed",
        "airport.resolved",
        "airport.nearby_discovered",
        "airport.failed",
        "route.loaded",
        "route.expanded",
        "route.budget_trimmed",
        "route.failed",
        "fare.planned",
        "fare.searched",
        "fare.observed",
        "fare.partial_failure",
        "fare.failed",
        "validation.completed",
        "validation.rejected",
        "validation.failed",
        "deal.evaluated",
        "deal.qualified",
        "deal.failed",
        "transit.assessed",
        "transit.risk_flagged",
        "transit.failed",
        "alert.formatted",
        "alert.dry_run",
        "alert.sent",
        "alert.skipped",
        "alert.failed",
        "quality.reported",
        "quality.warning",
    ):
        bus.subscribe(ev_name, _capture)

    airport_repo = AirportRepository(supabase=client)
    route_repo = RouteRepository(supabase=client)
    obs_repo = FareObservationRepository(supabase=client)
    alert_repo = AlertRepository(supabase=client)

    matched_route_id: str | None = None
    for row in route_repo.get_active_routes():
        if (
            str(row.get("origin_code", "")).upper() == origin
            and str(row.get("destination_code", "")).upper() == destination
        ):
            matched_route_id = str(row["id"]) if row.get("id") else None
            break

    active_pm = provider_manager or (
        _build_default_live_provider_manager()
        if effective_live_providers
        else create_provider_manager()
    )
    active_tg = telegram_client or TelegramClient(live_enabled=effective_live_alerts)
    active_fx = rate_lookup or (
        HttpExchangeRateProvider(live_enabled=True).get_rate
        if effective_live_providers
        else None
    )

    quality_agent = QualityAgent(
        event_bus=bus,
        usage_loader=lambda: get_quota_usage(supabase=client),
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
            provider_manager=active_pm,
            observation_repository=obs_repo,
            event_bus=bus,
        )
    )
    registry.register(ValidationAgent(event_bus=bus))
    registry.register(
        DealAgent(
            observation_repository=obs_repo,
            rate_lookup=active_fx,
            event_bus=bus,
        )
    )
    registry.register(TransitAgent(event_bus=bus))
    registry.register(
        AlertAgent(
            telegram_client=active_tg,
            alert_repository=alert_repo,
            event_bus=bus,
        )
    )
    registry.register(quality_agent)

    context = AgentContext(
        scan_id=scan_id,
        data={
            "airport_request": {
                "mode": "nearby",
                "identifier": origin,
                "radius_km": radius_km,
            },
            "route_request": {
                "routes": [
                    {
                        **({"id": matched_route_id} if matched_route_id else {}),
                        "origin_code": origin,
                        "destination_code": destination,
                        "active": True,
                        "cabin": "ECONOMY",
                        "trip_type": "ROUND_TRIP",
                        "date_start": departure_date,
                        "date_end": return_date,
                        "min_trip_days": trip_days,
                        "max_trip_days": trip_days,
                        "passengers": 1,
                    }
                ],
                "constraints": {
                    "alternate_source": "approved_and_nearby" if use_alternates else "none",
                    "origin_radius_km": radius_km,
                    "max_total_queries": 3,
                },
            },
            "fare_request": {
                "dry_run": not effective_live_providers,
                "max_total_searches": 3 if use_alternates else 1,
                "persist_observations": effective_live_providers,
            },
            "deal_request": {
                "thresholds": {
                    "target_currency": "INR",
                    "strong_threshold": strong_threshold,
                    "opportunity_threshold": max_price_inr,
                }
            },
            "transit_request": {"include_unqualified": True},
            "alert_request": {
                "dry_run": not effective_live_alerts,
                "persist_records": True,
            },
        },
    )

    orchestrator = Orchestrator(registry=registry, event_bus=bus)
    results = orchestrator.run(
        context,
        ["airport", "route", "fare", "validation", "deal", "transit", "alert", "quality"],
    )

    failed = next((r for r in results if r.status != AgentStatus.SUCCESS), None)
    if failed is not None:
        diag = quality_agent.run(context)
        err_msg = f"Agent '{failed.agent_name}' failed: {failed.error}"
        scan_repo.fail_scan(scan_id, err_msg, metadata={"quality": diag.data})
        return {
            "scan_id": scan_id,
            "status": "failed",
            "mode": "live" if effective_live_providers else "dry_run",
            "failed_agent": failed.agent_name,
            "error": err_msg,
            "events": event_stream,
            "quality": diag.data,
            "context_summary": context.data,
        }

    fare_data = context.data.get("fare", {})
    deal_data = context.data.get("deal", {})
    transit_data = context.data.get("transit", {})
    alert_data = context.data.get("alert", {})
    quality_data = context.data.get("quality", {})
    airport_data = context.data.get("airport", {})

    scan_repo.complete_scan(
        scan_id,
        routes_checked=1,
        searches_performed=int(fare_data.get("searches_succeeded", 0) or 0)
        if effective_live_providers
        else 0,
        fares_found=len(fare_data.get("offers") or []),
        metadata={
            "source": "dashboard",
            "mode": "live" if effective_live_providers else "dry_run",
            "alerts_summary": alert_data.get("summary", {}),
            "quality_status": quality_data.get("overall_status"),
        },
    )

    # Return trimmed offers (without bulky raw_payload) for snappy UI rendering
    assessed = [
        {k: v for k, v in item.items() if k != "raw_payload"}
        for item in (transit_data.get("assessed_deals") or deal_data.get("evaluated_offers") or [])
    ]

    return {
        "scan_id": scan_id,
        "status": "completed",
        "mode": "live" if effective_live_providers else "dry_run",
        "live_alerts": effective_live_alerts,
        "origin": origin,
        "destination": destination,
        "max_price_inr": max_price_inr,
        "nearby_airports": [
            {
                "iata_code": c.get("iata_code"),
                "name": c.get("name"),
                "distance_km": c.get("distance_km"),
            }
            for c in (airport_data.get("candidates") or [])[:8]
        ],
        "offers": assessed[:25],
        "deal_summary": deal_data.get("summary", {}),
        "alert_summary": alert_data.get("summary", {}),
        "alerts": alert_data.get("alerts", []),
        "quality": quality_data,
        "events": event_stream,
    }


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>FLIGHT RADAR // AGENTIC TERMINAL</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>
    body {
      background: #06090f;
      color: #e2e8f0;
      font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
    .panel {
      background: linear-gradient(180deg, rgba(14, 21, 34, 0.96), rgba(9, 14, 24, 0.98));
      border: 1px solid rgba(56, 189, 248, 0.16);
      box-shadow: inset 0 1px 0 rgba(255,255,255,0.03), 0 10px 30px rgba(0,0,0,0.45);
    }
    .glow-green { color: #22c55e; text-shadow: 0 0 18px rgba(34,197,94,0.35); }
    .glow-cyan { color: #38bdf8; text-shadow: 0 0 14px rgba(56,189,248,0.35); }
    @keyframes ticker {
      0% { transform: translateX(0); }
      100% { transform: translateX(-50%); }
    }
    .ticker-track { display: flex; width: max-content; animation: ticker 28s linear infinite; }
    .ticker-track:hover { animation-play-state: paused; }
  </style>
</head>
<body class="min-h-screen p-2.5 sm:p-4">
  <div class="max-w-[1440px] mx-auto space-y-3">

    <!-- TOP QUANT HEADER -->
    <header class="panel rounded-lg px-4 py-2.5 flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <div class="w-8 h-8 rounded bg-sky-500/20 border border-sky-400/40 flex items-center justify-center text-sky-400 font-bold mono">FR</div>
        <div>
          <div class="flex items-center gap-2">
            <span class="font-bold tracking-wider text-sm sm:text-base">FLIGHT RADAR // AGENTIC SYSTEM</span>
            <span class="px-2 py-0.5 rounded text-[10px] font-bold mono bg-sky-500/20 text-sky-300 border border-sky-400/30">9-AGENT SWARM • LIVE</span>
          </div>
          <div class="text-[11px] text-slate-400 mono">IGNAV FARE ENGINE • FRANKFURTER ECB FX • SUPABASE RLS • TELEGRAM ALERTS</div>
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-5 mono text-xs">
        <div><div class="text-[10px] text-slate-500">BEST OFFER</div><div id="hdrBest" class="font-bold text-emerald-400">-- INR</div></div>
        <div><div class="text-[10px] text-slate-500">OBS STORED</div><div id="hdrObs" class="font-bold text-slate-200">--</div></div>
        <div><div class="text-[10px] text-slate-500">IGNAV QUOTA</div><div id="hdrQuota" class="font-bold text-amber-300">-- / 1000</div></div>
        <div><div class="text-[10px] text-slate-500">UTC CLOCK</div><div id="hdrClock" class="font-bold text-sky-300">--:--:--</div></div>
      </div>
    </header>

    <!-- LIVE TICKER -->
    <div class="panel rounded px-3 py-1.5 overflow-hidden flex items-center gap-3 text-xs mono">
      <span id="liveBadge" class="shrink-0 px-2 py-0.5 rounded bg-rose-500/20 text-rose-400 border border-rose-500/40 font-bold text-[10px]">● LIVE FEED</span>
      <div class="overflow-hidden flex-1">
        <div id="tickerText" class="ticker-track gap-8 text-slate-300">
          <span>YYZ → DEL • MONITORING 2027</span>
          <span>YYZ → BOM • MONITORING 2027</span>
          <span>YYZ → AMD • MONITORING 2027</span>
          <span>STRONG DEAL ≤ ₹40,000 • OPPORTUNITY ≤ ₹45,000</span>
          <span>YYZ → DEL • MONITORING 2027</span>
          <span>YYZ → BOM • MONITORING 2027</span>
          <span>YYZ → AMD • MONITORING 2027</span>
        </div>
      </div>
    </div>

    <!-- AIRPORT SEARCH + PRICE THRESHOLD + ALERT CONTROL FORM -->
    <section class="panel rounded-lg p-3.5">
      <form id="scanForm" class="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-2.5 items-end">
        <div>
          <label class="block text-[10px] mono text-slate-400 mb-1">FROM AIRPORT (WORLDWIDE)</label>
          <div class="relative">
            <input id="fOrigin" type="text" autocomplete="off" value="YYZ" placeholder="IATA, city, or airport..." class="w-full px-2.5 py-1.5 rounded bg-[#070c16] border border-slate-700 text-sm mono uppercase focus:outline-none focus:border-sky-400" required />
            <div id="originDropdown" class="hidden absolute z-50 left-0 right-0 mt-1 max-h-60 overflow-y-auto rounded-lg bg-[#0b1220] border border-sky-400/40 shadow-2xl text-xs mono"></div>
          </div>
        </div>
        <div>
          <label class="block text-[10px] mono text-slate-400 mb-1">TO AIRPORT (WORLDWIDE)</label>
          <div class="relative">
            <input id="fDest" type="text" autocomplete="off" value="DEL" placeholder="IATA, city, or airport..." class="w-full px-2.5 py-1.5 rounded bg-[#070c16] border border-slate-700 text-sm mono uppercase focus:outline-none focus:border-sky-400" required />
            <div id="destDropdown" class="hidden absolute z-50 left-0 right-0 mt-1 max-h-60 overflow-y-auto rounded-lg bg-[#0b1220] border border-sky-400/40 shadow-2xl text-xs mono"></div>
          </div>
        </div>
        <div>
          <label class="block text-[10px] mono text-slate-400 mb-1">DEPARTURE</label>
          <input id="fDep" type="date" value="2027-02-10" class="w-full px-2 py-1.5 rounded bg-[#070c16] border border-slate-700 text-xs mono focus:outline-none focus:border-sky-400" required />
        </div>
        <div>
          <label class="block text-[10px] mono text-slate-400 mb-1">RETURN</label>
          <input id="fRet" type="date" value="2027-02-24" class="w-full px-2 py-1.5 rounded bg-[#070c16] border border-slate-700 text-xs mono focus:outline-none focus:border-sky-400" required />
        </div>
        <div>
          <label class="block text-[10px] mono text-emerald-400 mb-1">ALERT BELOW (INR)</label>
          <input id="fPrice" type="number" min="1000" step="500" value="45000" class="w-full px-2.5 py-1.5 rounded bg-[#070c16] border border-emerald-500/40 text-sm mono text-emerald-300 focus:outline-none focus:border-emerald-400" required />
        </div>
        <div>
          <label class="block text-[10px] mono text-slate-400 mb-1">EXECUTION MODE</label>
          <select id="fMode" class="w-full px-2 py-1.5 rounded bg-[#070c16] border border-slate-700 text-xs mono focus:outline-none focus:border-sky-400">
            <option value="live" selected>LIVE (IgnAv API)</option>
            <option value="dry">DRY RUN (Zero Quota)</option>
          </select>
        </div>
        <label class="flex items-center gap-2 px-2.5 py-2 rounded bg-[#070c16] border border-slate-700 cursor-pointer text-xs mono">
          <input id="fAlert" type="checkbox" checked class="accent-emerald-400" />
          <span>Telegram Alert</span>
        </label>
        <button id="submitBtn" type="submit" class="w-full py-2 px-3 rounded bg-sky-500 hover:bg-sky-400 text-slate-950 font-bold text-xs mono tracking-wide transition cursor-pointer">
          LAUNCH AGENTS ▶
        </button>
      </form>
    </section>

    <!-- ROW 1: DEAL SUMMARY + ENTANGLEMENT NETWORK + PRICE TAPE -->
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-3">
      <!-- Left: Best Price & Route Matrix -->
      <div class="lg:col-span-4 panel rounded-lg p-3.5 space-y-3">
        <div class="flex items-center justify-between text-[11px] mono text-slate-400">
          <span>DEAL MONITOR • BUDGET</span>
          <span id="scanStatusPill" class="text-emerald-400">READY</span>
        </div>
        <div>
          <div id="bigPrice" class="text-3xl font-bold mono glow-green">₹45,000.00</div>
          <div id="bigSub" class="text-xs text-slate-400 mono mt-0.5">TARGET ALERT CEILING • STRONG ≤ 88%</div>
        </div>
        <div class="grid grid-cols-3 gap-2 pt-2 border-t border-slate-800 text-xs mono">
          <div><div class="text-[10px] text-slate-500">QUALIFIED</div><div id="statQual" class="font-bold text-emerald-400">0</div></div>
          <div><div class="text-[10px] text-slate-500">STRONG</div><div id="statStrong" class="font-bold text-sky-400">0</div></div>
          <div><div class="text-[10px] text-slate-500">ALERTS</div><div id="statAlerts" class="font-bold text-amber-300">0</div></div>
        </div>
        <div class="pt-2 border-t border-slate-800">
          <div class="text-[10px] mono text-slate-400 mb-1.5">NEARBY ORIGIN CANDIDATES (AIRPORT AGENT)</div>
          <div id="nearbyChips" class="flex flex-wrap gap-1.5 text-[11px] mono">
            <span class="px-2 py-0.5 rounded bg-slate-800 text-slate-300">YYZ (0 km)</span>
          </div>
        </div>
      </div>

      <!-- Center: Live Working Agent Network Canvas -->
      <div class="lg:col-span-4 panel rounded-lg p-3.5 flex flex-col">
        <div class="flex items-center justify-between text-[11px] mono text-slate-400 mb-1">
          <span>AGENT ENTANGLEMENT MAP</span>
          <span id="activeAgentLabel" class="text-sky-400">9 NODES SYNCED</span>
        </div>
        <canvas id="swarmCanvas" class="w-full h-52 rounded bg-[#05080e] border border-slate-800/80"></canvas>
      </div>

      <!-- Right: Fare Distribution & Threshold Trajectory -->
      <div class="lg:col-span-4 panel rounded-lg p-3.5 flex flex-col">
        <div class="flex items-center justify-between text-[11px] mono text-slate-400 mb-1">
          <span>FARE TRAJECTORY VS TARGET BUDGET</span>
          <span class="text-emerald-400">INR CURVE</span>
        </div>
        <canvas id="chartCanvas" class="w-full h-52 rounded bg-[#05080e] border border-slate-800/80"></canvas>
      </div>
    </div>

    <!-- ROW 2: SCORE LADDER (ITINERARY DECISIONS) + LIVE AGENT COMMS LOG -->
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-3">
      <!-- Score Ladder -->
      <div class="lg:col-span-7 panel rounded-lg p-3.5 space-y-2.5">
        <div class="flex items-center justify-between text-[11px] mono text-slate-400">
          <span>SCORE LADDER • WHERE EACH ITINERARY LANDS</span>
          <span id="ladderCount" class="text-sky-300">0 OFFERS</span>
        </div>
        <div id="scoreLadder" class="space-y-2 max-h-80 overflow-y-auto pr-1">
          <div class="p-4 rounded bg-[#070c16] border border-slate-800 text-xs mono text-slate-400">
            Submit the From → To → Alert Below form above to run live agents and populate ranked deals.
          </div>
        </div>
      </div>

      <!-- Live Agent Log Tail -->
      <div class="lg:col-span-5 panel rounded-lg p-3.5 flex flex-col">
        <div class="flex items-center justify-between text-[11px] mono text-slate-400 mb-2">
          <span>AGENT LOG • TAIL -F • EVENTBUS STREAM</span>
          <span id="logCount" class="text-emerald-400">0 EVENTS</span>
        </div>
        <div id="agentLog" class="flex-1 bg-[#05080e] border border-slate-800 rounded p-2.5 mono text-[11px] space-y-1 max-h-80 overflow-y-auto">
          <div class="text-slate-500">$ flight-radar --agents 9 --provider ignav --fx frankfurter</div>
        </div>
      </div>
    </div>
  </div>

  <script>
    // Live UTC clock
    setInterval(() => {
      document.getElementById("hdrClock").textContent = new Date().toISOString().slice(11, 19);
    }, 1000);

    // Animated 9-Agent Entanglement Canvas
    const AGENT_NODES = [
      { id: "orchestrator", label: "ORCH", x: 0.50, y: 0.50, color: "#38bdf8" },
      { id: "airport",      label: "AIR",  x: 0.50, y: 0.14, color: "#22c55e" },
      { id: "route",        label: "RTE",  x: 0.76, y: 0.24, color: "#22c55e" },
      { id: "fare",         label: "FARE", x: 0.86, y: 0.50, color: "#f59e0b" },
      { id: "validation",   label: "VAL",  x: 0.76, y: 0.76, color: "#38bdf8" },
      { id: "deal",         label: "DEAL", x: 0.50, y: 0.86, color: "#22c55e" },
      { id: "transit",      label: "TRN",  x: 0.24, y: 0.76, color: "#a855f7" },
      { id: "alert",        label: "ALRT", x: 0.14, y: 0.50, color: "#f43f5e" },
      { id: "quality",      label: "QUAL", x: 0.24, y: 0.24, color: "#38bdf8" }
    ];
    let activeNodeId = "orchestrator";
    let pulses = [];
    let isScanning = false;

    const swarmCanvas = document.getElementById("swarmCanvas");
    const sCtx = swarmCanvas.getContext("2d");

    function spawnPulse(fromId, toId, color = "#38bdf8") {
      pulses.push({ fromId, toId, t: 0, color });
    }

    function drawSwarm() {
      const rect = swarmCanvas.getBoundingClientRect();
      if (swarmCanvas.width !== Math.floor(rect.width) || swarmCanvas.height !== Math.floor(rect.height)) {
        swarmCanvas.width = Math.max(300, Math.floor(rect.width));
        swarmCanvas.height = Math.max(180, Math.floor(rect.height));
      }
      const w = swarmCanvas.width, h = swarmCanvas.height;
      sCtx.clearRect(0, 0, w, h);

      // Draw ring + hub edges
      const ring = AGENT_NODES.slice(1);
      sCtx.lineWidth = 1;
      for (let i = 0; i < ring.length; i++) {
        const a = ring[i], b = ring[(i + 1) % ring.length];
        sCtx.strokeStyle = "rgba(56, 189, 248, 0.16)";
        sCtx.beginPath();
        sCtx.moveTo(a.x * w, a.y * h);
        sCtx.lineTo(b.x * w, b.y * h);
        sCtx.stroke();

        // Spoke to orchestrator
        sCtx.strokeStyle = "rgba(148, 163, 184, 0.12)";
        sCtx.beginPath();
        sCtx.moveTo(AGENT_NODES[0].x * w, AGENT_NODES[0].y * h);
        sCtx.lineTo(a.x * w, a.y * h);
        sCtx.stroke();
      }

      // Background idle pulse while scanning
      if (isScanning && Math.random() < 0.14) {
        const i = Math.floor(Math.random() * ring.length);
        spawnPulse("orchestrator", ring[i].id, "#38bdf8");
      }

      // Update and draw moving data packets
      pulses = pulses.filter(p => p.t <= 1);
      for (const p of pulses) {
        const src = AGENT_NODES.find(n => n.id === p.fromId) || AGENT_NODES[0];
        const dst = AGENT_NODES.find(n => n.id === p.toId) || AGENT_NODES[1];
        const px = (src.x + (dst.x - src.x) * p.t) * w;
        const py = (src.y + (dst.y - src.y) * p.t) * h;
        sCtx.fillStyle = p.color;
        sCtx.beginPath();
        sCtx.arc(px, py, 3.5, 0, Math.PI * 2);
        sCtx.fill();
        p.t += 0.04;
      }

      // Draw nodes
      for (const n of AGENT_NODES) {
        const nx = n.x * w, ny = n.y * h;
        const isActive = n.id === activeNodeId;
        sCtx.fillStyle = isActive ? n.color : "#0f172a";
        sCtx.strokeStyle = n.color;
        sCtx.lineWidth = isActive ? 2.5 : 1.5;
        sCtx.beginPath();
        sCtx.arc(nx, ny, isActive ? 16 : 13, 0, Math.PI * 2);
        sCtx.fill();
        sCtx.stroke();

        sCtx.fillStyle = isActive ? "#020617" : "#e2e8f0";
        sCtx.font = "bold 9px monospace";
        sCtx.textAlign = "center";
        sCtx.textBaseline = "middle";
        sCtx.fillText(n.label, nx, ny);
      }

      requestAnimationFrame(drawSwarm);
    }
    requestAnimationFrame(drawSwarm);

    // Price Trajectory Canvas
    const chartCanvas = document.getElementById("chartCanvas");
    const cCtx = chartCanvas.getContext("2d");
    let lastOffers = [];
    let lastCeiling = 45000;

    function drawChart() {
      const rect = chartCanvas.getBoundingClientRect();
      chartCanvas.width = Math.max(300, Math.floor(rect.width));
      chartCanvas.height = Math.max(180, Math.floor(rect.height));
      const w = chartCanvas.width, h = chartCanvas.height;
      cCtx.clearRect(0, 0, w, h);

      const prices = lastOffers.map(o => Number(o.converted_amount || o.total_price || 0)).filter(v => v > 0);
      if (!prices.length) {
        cCtx.fillStyle = "#64748b";
        cCtx.font = "11px monospace";
        cCtx.fillText("Run scan to plot live INR fare curve vs threshold", 16, h / 2);
        return;
      }

      const maxP = Math.max(...prices, lastCeiling * 1.1);
      const minP = Math.min(...prices, lastCeiling * 0.7);
      const span = Math.max(1, maxP - minP);
      const pad = 22;
      const yFor = val => h - pad - ((val - minP) / span) * (h - pad * 2);

      // Threshold dashed line
      const yThresh = yFor(lastCeiling);
      cCtx.strokeStyle = "#22c55e";
      cCtx.setLineDash([5, 5]);
      cCtx.beginPath();
      cCtx.moveTo(pad, yThresh);
      cCtx.lineTo(w - pad, yThresh);
      cCtx.stroke();
      cCtx.setLineDash([]);
      cCtx.fillStyle = "#22c55e";
      cCtx.font = "10px monospace";
      cCtx.fillText(`ALERT ≤ ₹${Math.round(lastCeiling).toLocaleString()}`, pad + 4, Math.max(12, yThresh - 5));

      // Price curve
      cCtx.strokeStyle = "#38bdf8";
      cCtx.lineWidth = 2;
      cCtx.beginPath();
      prices.forEach((p, idx) => {
        const x = pad + (prices.length === 1 ? (w - pad * 2) / 2 : (idx / (prices.length - 1)) * (w - pad * 2));
        const y = yFor(p);
        if (idx === 0) cCtx.moveTo(x, y);
        else cCtx.lineTo(x, y);
      });
      cCtx.stroke();

      prices.forEach((p, idx) => {
        const x = pad + (prices.length === 1 ? (w - pad * 2) / 2 : (idx / (prices.length - 1)) * (w - pad * 2));
        const y = yFor(p);
        cCtx.fillStyle = p <= lastCeiling ? "#22c55e" : "#f59e0b";
        cCtx.beginPath();
        cCtx.arc(x, y, 3.5, 0, Math.PI * 2);
        cCtx.fill();
      });
    }

    function appendLog(tag, msg, tone = "info") {
      const box = document.getElementById("agentLog");
      const row = document.createElement("div");
      const color = tone === "err" ? "text-rose-400" : tone === "ok" ? "text-emerald-400" : "text-sky-300";
      row.innerHTML = `<span class="${color} font-bold">[${tag}]</span> <span class="text-slate-300">${msg}</span>`;
      box.appendChild(row);
      box.scrollTop = box.scrollHeight;
    }

    function renderLadder(offers, ceiling) {
      const el = document.getElementById("scoreLadder");
      document.getElementById("ladderCount").textContent = `${offers.length} OFFERS`;
      if (!offers.length) {
        el.innerHTML = `<div class="p-3 rounded bg-[#070c16] border border-slate-800 text-xs mono text-slate-400">No offers returned (Dry Run or empty provider result).</div>`;
        return;
      }
      el.innerHTML = offers.slice(0, 12).map(o => {
        const score = Math.round(o.adjusted_deal_score ?? o.deal_score ?? 50);
        const inr = Number(o.converted_amount ?? o.total_price ?? 0);
        const orig = `${o.original_amount ?? o.total_price} ${o.original_currency ?? o.currency}`;
        const qual = Boolean(o.qualified);
        const badgeBg = score >= 75 ? "bg-emerald-500 text-slate-950" : score >= 50 ? "bg-amber-400 text-slate-950" : "bg-rose-500 text-white";
        const action = qual ? "ALERT" : "HOLD";
        const pct = Math.min(100, Math.max(8, Math.round((ceiling / Math.max(1, inr)) * 65)));
        const ta = o.transit_assessment || {};
        return `
          <div class="p-2.5 rounded bg-[#070c16] border border-slate-800 flex items-center gap-3 mono text-xs">
            <div class="w-10 h-9 rounded flex items-center justify-center font-bold text-sm ${badgeBg}">${score}</div>
            <div class="flex-1 min-w-0">
              <div class="flex items-center justify-between gap-2">
                <span class="font-bold text-slate-100">${action} ${o.origin_code}→${o.destination_code} • ${o.total_stops ?? 0} STOP(S)</span>
                <span class="${qual ? "text-emerald-400" : "text-slate-300"} font-bold">₹${Math.round(inr).toLocaleString()}</span>
              </div>
              <div class="flex items-center gap-2 mt-1">
                <div class="flex-1 h-1.5 rounded bg-slate-800 overflow-hidden">
                  <div class="h-full ${qual ? "bg-emerald-400" : "bg-amber-400"}" style="width:${pct}%"></div>
                </div>
                <span class="text-[10px] text-slate-400">${orig} • ${ta.transit_grade || "ok"} • ${o.provider}</span>
              </div>
            </div>
          </div>
        `;
      }).join("");
    }

    async function loadInitialState() {
      try {
        const res = await fetch("/api/state");
        const data = await res.json();
        document.getElementById("hdrObs").textContent = String((data.recent_observations || []).length + "+");
        const ignav = (data.quota_usage || []).find(q => q.provider === "IgnAv");
        if (ignav) {
          document.getElementById("hdrQuota").textContent = `${ignav.request_count} / ${ignav.request_limit ?? 1000}`;
        }
        if ((data.recent_observations || []).length) {
          lastOffers = data.recent_observations.map(r => ({
            ...r,
            converted_amount: r.currency === "INR" ? r.total_price : Number(r.total_price) * 92.1,
            converted_currency: "INR",
            deal_score: 52,
            qualified: false
          }));
          drawChart();
        }
      } catch (e) {
        appendLog("SYSTEM", `State load warning: ${e.message}`, "err");
      }
    }

    document.getElementById("scanForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("submitBtn");
      btn.disabled = true;
      btn.textContent = "AGENTS RUNNING...";
      isScanning = true;
      document.getElementById("scanStatusPill").textContent = "SCANNING";
      document.getElementById("agentLog").innerHTML = "";

      const ceiling = Number(document.getElementById("fPrice").value || 45000);
      lastCeiling = ceiling;
      document.getElementById("bigPrice").textContent = `₹${ceiling.toLocaleString()}`;

      const body = {
        origin: document.getElementById("fOrigin").value.trim().slice(0, 3).toUpperCase(),
        destination: document.getElementById("fDest").value.trim().slice(0, 3).toUpperCase(),
        departure_date: document.getElementById("fDep").value,
        return_date: document.getElementById("fRet").value,
        max_price_inr: ceiling,
        mode: document.getElementById("fMode").value,
        send_telegram: document.getElementById("fAlert").checked
      };

      appendLog("ORCHESTRATOR", `Launching 9-agent scan ${body.origin}->${body.destination} (alert <= ₹${ceiling.toLocaleString()})`);

      try {
        const res = await fetch("/api/scan", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body)
        });
        const data = await res.json();
        if (!res.ok || data.status === "failed") {
          document.getElementById("scanStatusPill").textContent = "FAILED";
          appendLog("ERROR", data.error || "Scan failed", "err");
        } else {
          document.getElementById("scanStatusPill").textContent = `COMPLETED (${data.mode.toUpperCase()})`;
          const nearby = data.nearby_airports || [];
          if (nearby.length) {
            document.getElementById("nearbyChips").innerHTML = nearby.map(a =>
              `<span class="px-2 py-0.5 rounded bg-slate-800 text-sky-300 border border-slate-700">${a.iata_code} (${a.distance_km} km)</span>`
            ).join("");
          }

          lastOffers = data.offers || [];
          renderLadder(lastOffers, ceiling);
          drawChart();

          const ds = data.deal_summary || {};
          const as = data.alert_summary || {};
          document.getElementById("statQual").textContent = String(ds.qualified_count || 0);
          document.getElementById("statStrong").textContent = String(ds.strong_count || 0);
          document.getElementById("statAlerts").textContent = String((as.sent_count || 0) + (as.dry_run_count || 0));

          if (lastOffers.length) {
            const bestInr = Math.min(...lastOffers.map(o => Number(o.converted_amount || o.total_price || 999999)));
            document.getElementById("hdrBest").textContent = `₹${Math.round(bestInr).toLocaleString()}`;
          }

          // Replay real EventBus messages & animate swarm connections
          const events = data.events || [];
          document.getElementById("logCount").textContent = `${events.length} EVENTS`;
          events.forEach((ev, idx) => {
            setTimeout(() => {
              activeNodeId = ev.source;
              document.getElementById("activeAgentLabel").textContent = `${ev.source.toUpperCase()} • ${ev.event_type}`;
              spawnPulse("orchestrator", ev.source, ev.event_type.includes("failed") ? "#f43f5e" : "#22c55e");
              appendLog(ev.source.toUpperCase(), `${ev.event_type} ${JSON.stringify(ev.payload).slice(0, 90)}`, ev.event_type.includes("failed") ? "err" : "ok");
            }, idx * 70);
          });
        }
      } catch (err) {
        appendLog("ERROR", err.message, "err");
      } finally {
        isScanning = false;
        btn.disabled = false;
        btn.textContent = "LAUNCH AGENTS ▶";
      }
    });

    function setupAirportAutocomplete(inputId, dropdownId) {
      const input = document.getElementById(inputId);
      const dropdown = document.getElementById(dropdownId);
      let debounceTimer = null;

      async function fetchSuggestions(query) {
        try {
          const res = await fetch(`/api/airports?q=${encodeURIComponent(query)}&limit=15`);
          const data = await res.json();
          const items = data.airports || [];
          if (!items.length) {
            dropdown.innerHTML = `<div class="px-3 py-2 text-slate-400">No matching airports found</div>`;
            dropdown.classList.remove("hidden");
            return;
          }
          dropdown.innerHTML = items.map(a => {
            const city = a.municipality ? `${a.municipality}, ` : "";
            const country = a.country_code || "";
            return `
              <button type="button" data-iata="${a.iata_code}" class="w-full text-left px-3 py-2 hover:bg-sky-500/20 border-b border-slate-800/80 last:border-0 flex items-center justify-between gap-2 cursor-pointer">
                <div class="min-w-0">
                  <span class="font-bold text-sky-300">${a.iata_code}</span>
                  <span class="text-slate-200"> — ${a.name}</span>
                  <div class="text-[10px] text-slate-400 truncate">${city}${country}</div>
                </div>
                <span class="text-[10px] text-slate-500 shrink-0">${(a.airport_type || "").replace("_airport", "")}</span>
              </button>
            `;
          }).join("");
          dropdown.classList.remove("hidden");
          dropdown.querySelectorAll("button[data-iata]").forEach(btn => {
            btn.addEventListener("mousedown", (e) => {
              e.preventDefault();
              input.value = btn.dataset.iata;
              dropdown.classList.add("hidden");
            });
          });
        } catch (_err) {
          dropdown.classList.add("hidden");
        }
      }

      input.addEventListener("focus", () => fetchSuggestions(input.value.trim()));
      input.addEventListener("input", () => {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => fetchSuggestions(input.value.trim()), 150);
      });
      input.addEventListener("blur", () => {
        setTimeout(() => dropdown.classList.add("hidden"), 150);
      });
    }

    setupAirportAutocomplete("fOrigin", "originDropdown");
    setupAirportAutocomplete("fDest", "destDropdown");
    loadInitialState();
  </script>
</body>
</html>
"""


def make_handler(
    *,
    supabase_factory: Callable[[], Any] = get_supabase_client,
    scan_executor: Callable[..., dict[str, Any]] = execute_dashboard_scan,
) -> type[BaseHTTPRequestHandler]:
    class DashboardHandler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                html_bytes = DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return

            if parsed.path == "/api/state":
                try:
                    state = load_dashboard_state(supabase=supabase_factory())
                    self._send_json(HTTPStatus.OK, state)
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": str(exc)},
                    )
                return

            if parsed.path == "/api/airports":
                try:
                    qs = parse_qs(parsed.query)
                    query = (qs.get("q") or [""])[0]
                    limit_raw = (qs.get("limit") or ["15"])[0]
                    limit = max(1, min(30, int(limit_raw)))
                    airports = AirportRepository(supabase=supabase_factory()).search_airports(
                        query, limit=limit
                    )
                    self._send_json(HTTPStatus.OK, {"airports": airports})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": str(exc)},
                    )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/api/scan":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw_body.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("Request body must be a JSON object")
                result = scan_executor(payload, supabase=supabase_factory())
                self._send_json(HTTPStatus.OK, result)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": str(exc)},
                )

        def log_message(self, format: str, *args: Any) -> None:
            # Keep server stdout clean
            return

    return DashboardHandler


def _background_scheduler_loop(
    stop_event: threading.Event,
    *,
    interval_minutes: int,
    origin: str | None,
    destination: str | None,
    departure_date: str,
    return_date: str,
    max_price_inr: float,
    max_searches: int,
) -> None:
    """Periodically run the 9-agent scan pipeline inside the cloud service."""
    from app.services.scan_engine import run_agent_scan

    log = logging.getLogger("flight_radar.scheduler")
    interval_seconds = max(60, interval_minutes * 60)

    while not stop_event.is_set():
        try:
            route_req = None
            if origin and destination:
                dep_dt = date.fromisoformat(departure_date)
                ret_dt = date.fromisoformat(return_date)
                trip_days = max(1, (ret_dt - dep_dt).days)
                route_req = {
                    "routes": [
                        {
                            "origin_code": origin.upper(),
                            "destination_code": destination.upper(),
                            "active": True,
                            "cabin": "ECONOMY",
                            "trip_type": "ROUND_TRIP",
                            "date_start": departure_date,
                            "date_end": return_date,
                            "min_trip_days": trip_days,
                            "max_trip_days": trip_days,
                            "passengers": 1,
                        }
                    ]
                }

            res = run_agent_scan(
                live_providers=settings.enable_live_providers,
                live_alerts=settings.enable_live_alerts,
                max_searches_per_scan=max_searches,
                scans_per_day=max(1, round(1440 / interval_minutes)),
                route_request=route_req,
                deal_request={
                    "thresholds": {
                        "target_currency": "INR",
                        "strong_threshold": round(max_price_inr * 0.88, 2),
                        "opportunity_threshold": max_price_inr,
                    }
                },
            )
            log.info(
                "scheduled_scan status=%s scan_id=%s fares=%s",
                res.get("status"),
                res.get("scan_id", res.get("active_scan_id")),
                res.get("fares_found", 0),
            )
        except Exception as exc:
            log.exception("scheduled_scan failed: %s", exc)

        stop_event.wait(interval_seconds)


def run_server(host: str = "127.0.0.1", port: int = 8080) -> None:
    server = ThreadingHTTPServer((host, port), make_handler())
    stop_event = threading.Event()
    scheduler_thread: threading.Thread | None = None

    if os.getenv("ENABLE_HOURLY_SCHEDULER", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        interval_min = int(os.getenv("SCHEDULER_INTERVAL_MINUTES", "60"))
        scheduler_thread = threading.Thread(
            target=_background_scheduler_loop,
            kwargs={
                "stop_event": stop_event,
                "interval_minutes": interval_min,
                "origin": os.getenv("SCHEDULER_ORIGIN") or None,
                "destination": os.getenv("SCHEDULER_DESTINATION") or None,
                "departure_date": os.getenv("SCHEDULER_DEPARTURE_DATE", "2027-02-10"),
                "return_date": os.getenv("SCHEDULER_RETURN_DATE", "2027-02-24"),
                "max_price_inr": float(os.getenv("SCHEDULER_MAX_PRICE_INR", "45000")),
                "max_searches": int(os.getenv("SCHEDULER_MAX_SEARCHES", "1")),
            },
            daemon=True,
        )
        scheduler_thread.start()
        print(f"Background scheduler active (every {interval_min} min)")

    print(f"Flight Radar Dashboard running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()


if __name__ == "__main__":
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    host = os.getenv("DASHBOARD_HOST") or ("0.0.0.0" if os.getenv("PORT") else "127.0.0.1")
    port = int(os.getenv("PORT") or os.getenv("DASHBOARD_PORT", "8080"))
    run_server(host=host, port=port)
