from datetime import datetime, timezone
from decimal import Decimal
from http.server import ThreadingHTTPServer
import threading

import httpx

from app.alerts.telegram import TelegramClient
from app.dashboard_server import (
    execute_dashboard_scan,
    load_dashboard_state,
    make_handler,
)
from app.provider_manager import Provider, ProviderManager, TaskType
from app.providers.ignav import IgnAvAdapter
from app.services.currency import ExchangeRateQuote
from tests.test_provider_adapter_ignav import sample_ignav_round_trip_payload
from tests.test_route_agent import build_tables
from tests.test_scan_engine_phase12 import FullFakeSupabase


def test_load_dashboard_state_reads_routes_and_observations():
    db = FullFakeSupabase(build_tables())
    state = load_dashboard_state(supabase=db)

    assert len(state["active_routes"]) == 1
    assert state["active_routes"][0]["origin_code"] == "YYZ"
    assert "recent_scans" in state
    assert "quota_usage" in state


def test_execute_dashboard_scan_dry_and_live_with_custom_budget(monkeypatch):
    from dataclasses import replace
    from app import dashboard_server

    monkeypatch.setattr(
        dashboard_server,
        "settings",
        replace(
            dashboard_server.settings,
            enable_live_providers=True,
            enable_live_alerts=True,
        ),
    )

    db = FullFakeSupabase(build_tables())

    dry_res = execute_dashboard_scan(
        {
            "origin": "YYZ",
            "destination": "DEL",
            "departure_date": "2027-02-10",
            "return_date": "2027-02-24",
            "max_price_inr": 45000,
            "mode": "dry",
            "send_telegram": False,
        },
        supabase=db,
    )
    assert dry_res["status"] == "completed"
    assert dry_res["mode"] == "dry_run"
    assert any(ev["source"] == "quality" for ev in dry_res["events"])

    # Live mocked IgnAv + FX + Telegram alert below custom ceiling
    def ig_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=sample_ignav_round_trip_payload())

    pm = ProviderManager(quota_consumer=lambda **_kw: True)
    pm.register(
        Provider(
            name="IgnAv",
            supported_tasks={TaskType.FARE_SEARCH},
            endpoint_by_task={TaskType.FARE_SEARCH: "flight_search"},
            enabled=True,
        )
    )
    pm.register_adapter(
        IgnAvAdapter(
            api_key="test-key",
            live_enabled=True,
            http_client=httpx.Client(transport=httpx.MockTransport(ig_handler)),
        )
    )

    tg_sent = []
    tg = TelegramClient(
        bot_token="tok",
        chat_id="123",
        live_enabled=True,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: tg_sent.append(r.content)
                or httpx.Response(200, json={"ok": True, "result": {"message_id": 99}})
            )
        ),
    )
    fx_quote = ExchangeRateQuote(
        "USD", "INR", Decimal("90.0"), "TEST", datetime.now(timezone.utc)
    )

    live_res = execute_dashboard_scan(
        {
            "origin": "YYZ",
            "destination": "DEL",
            "departure_date": "2027-02-10",
            "return_date": "2027-02-24",
            "max_price_inr": 42000,
            "mode": "live",
            "send_telegram": True,
        },
        supabase=db,
        provider_manager=pm,
        telegram_client=tg,
        rate_lookup=lambda _b, _t: fx_quote,
    )
    assert live_res["status"] == "completed"
    assert live_res["mode"] == "live"
    assert live_res["deal_summary"]["qualified_count"] == 1
    assert live_res["alert_summary"]["sent_count"] == 1
    assert len(tg_sent) == 1


def test_dashboard_http_endpoints():
    db = FullFakeSupabase(build_tables())
    handler = make_handler(supabase_factory=lambda: db)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        r_html = httpx.get(f"{base}/")
        assert r_html.status_code == 200
        assert "FLIGHT RADAR // AGENTIC SYSTEM" in r_html.text

        r_state = httpx.get(f"{base}/api/state")
        assert r_state.status_code == 200
        assert r_state.json()["active_routes"][0]["origin_code"] == "YYZ"

        r_airports = httpx.get(f"{base}/api/airports?q=tor")
        assert r_airports.status_code == 200
        iatas = [a["iata_code"] for a in r_airports.json()["airports"]]
        assert "YYZ" in iatas

        r_scan = httpx.post(
            f"{base}/api/scan",
            json={
                "origin": "YYZ",
                "destination": "DEL",
                "departure_date": "2027-02-10",
                "return_date": "2027-02-24",
                "max_price_inr": 45000,
                "mode": "dry",
            },
        )
        assert r_scan.status_code == 200
        assert r_scan.json()["status"] == "completed"

        r_bad = httpx.post(f"{base}/api/scan", json={"max_price_inr": -10})
        assert r_bad.status_code == 400

        r_bad_dates = httpx.post(
            f"{base}/api/scan",
            json={
                "origin": "YYZ",
                "destination": "DEL",
                "departure_date": "2027-03-10",
                "return_date": "2027-03-01",
                "max_price_inr": 45000,
            },
        )
        assert r_bad_dates.status_code == 400
    finally:
        server.shutdown()
        server.server_close()
