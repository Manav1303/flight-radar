from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from typing import Any

import httpx
import pytest

from app.database.scan_runs import ScanRunRepository
from app.services.cost_estimator import estimate_scan_cost
from app.services.scan_engine import run_agent_scan
from app.worker import main as worker_main
from tests.test_fare_agent import make_live_amadeus_manager
from tests.test_provider_adapter_amadeus import sample_amadeus_payload
from tests.test_route_agent import build_tables


@dataclass
class FullFakeResponse:
    data: list[dict[str, Any]]


class FullFakeTable:
    def __init__(self, name: str, store: list[dict[str, Any]]) -> None:
        self._name = name
        self._store = store
        self._op = "select"
        self._insert_rows: list[dict[str, Any]] = []
        self._update_fields: dict[str, Any] = {}
        self._filters: list[tuple[str, str, Any]] = []
        self._order_col: str | None = None
        self._order_desc: bool = False
        self._limit: int | None = None
        self._range: tuple[int, int] | None = None
        self._negate_next = False

    @property
    def not_(self) -> "FullFakeTable":
        self._negate_next = True
        return self

    def select(self, *_args: Any) -> "FullFakeTable":
        self._op = "select"
        return self

    def insert(self, payload: dict[str, Any] | list[dict[str, Any]]) -> "FullFakeTable":
        self._op = "insert"
        self._insert_rows = (
            [dict(r) for r in payload] if isinstance(payload, list) else [dict(payload)]
        )
        return self

    def update(self, fields: dict[str, Any]) -> "FullFakeTable":
        self._op = "update"
        self._update_fields = dict(fields)
        return self

    def eq(self, col: str, val: Any) -> "FullFakeTable":
        self._filters.append(("eq", col, val))
        return self

    def gte(self, col: str, val: Any) -> "FullFakeTable":
        self._filters.append(("gte", col, val))
        return self

    def lt(self, col: str, val: Any) -> "FullFakeTable":
        self._filters.append(("lt", col, val))
        return self

    def lte(self, col: str, val: Any) -> "FullFakeTable":
        self._filters.append(("lte", col, val))
        return self

    def in_(self, col: str, vals: list[Any]) -> "FullFakeTable":
        self._filters.append(("in", col, set(vals)))
        return self

    def is_(self, col: str, val: Any) -> "FullFakeTable":
        op = "is_not" if self._negate_next else "is"
        self._negate_next = False
        self._filters.append((op, col, None if val == "null" else val))
        return self

    def or_(self, expr: str) -> "FullFakeTable":
        self._filters.append(("or_ilike", "", expr))
        return self

    def order(self, col: str, *, desc: bool = False) -> "FullFakeTable":
        self._order_col = col
        self._order_desc = desc
        return self

    def limit(self, count: int) -> "FullFakeTable":
        self._limit = count
        return self

    def range(self, start: int, end: int) -> "FullFakeTable":
        self._range = (start, end)
        return self

    def _matches(self, row: dict[str, Any]) -> bool:
        for op, col, target in self._filters:
            val = row.get(col)
            if op == "eq" and val != target:
                return False
            if op == "gte" and (val is None or str(val) < str(target) if isinstance(target, str) else val < target):
                return False
            if op == "lte" and (val is None or str(val) > str(target) if isinstance(target, str) else val > target):
                return False
            if op == "lt" and (val is None or str(val) >= str(target) if isinstance(target, str) else val >= target):
                return False
            if op == "in" and val not in target:
                return False
            if op == "is" and val is not target:
                return False
            if op == "is_not" and val is target:
                return False
            if op == "or_ilike":
                parts = [p.strip() for p in target.split(",") if p.strip()]
                any_hit = False
                for part in parts:
                    col_name, _, pat = part.partition(".ilike.")
                    needle = pat.strip("%").lower()
                    if needle in str(row.get(col_name) or "").lower():
                        any_hit = True
                        break
                if not any_hit:
                    return False
        return True

    def execute(self) -> FullFakeResponse:
        if self._op == "insert":
            inserted = []
            for row in self._insert_rows:
                row.setdefault("id", f"{self._name}-{len(self._store) + 1}")
                self._store.append(row)
                inserted.append(dict(row))
            return FullFakeResponse(data=inserted)

        if self._op == "update":
            updated = []
            for row in self._store:
                if self._matches(row):
                    row.update(self._update_fields)
                    updated.append(dict(row))
            return FullFakeResponse(data=updated)

        matched = [dict(row) for row in self._store if self._matches(row)]
        if self._order_col:
            matched.sort(
                key=lambda r: (r.get(self._order_col) is None, r.get(self._order_col)),
                reverse=self._order_desc,
            )
        if self._range is not None:
            start, end = self._range
            matched = matched[start : end + 1]
        elif self._limit is not None:
            matched = matched[: self._limit]
        return FullFakeResponse(data=matched)


class FullFakeSupabase:
    def __init__(self, initial: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {
            "airports": [],
            "airport_alternates": [],
            "flight_routes": [],
            "scan_runs": [],
            "fare_observations": [],
            "alert_notifications": [],
            "provider_usage": [],
        }
        if initial:
            for key, rows in initial.items():
                self.tables[key] = [dict(r) for r in rows]

    def table(self, name: str) -> FullFakeTable:
        self.tables.setdefault(name, [])
        return FullFakeTable(name, self.tables[name])


def test_estimate_scan_cost_calculates_quota_and_recommended_frequency():
    daily = estimate_scan_cost(
        searches_per_scan=10,
        scans_per_day=1,
        days_per_month=30,
        monthly_quota_limit=2000,
        cost_per_search=Decimal("0.015"),
    )
    assert daily.projected_monthly_requests == 300
    assert daily.fits_within_quota is True
    assert daily.quota_utilization_ratio == 0.15
    assert daily.estimated_monthly_cost == 4.5
    assert daily.recommended_max_scans_per_day == 5

    hourly = estimate_scan_cost(
        searches_per_scan=10,
        scans_per_day=24,
        days_per_month=30,
        monthly_quota_limit=2000,
    )
    assert hourly.projected_monthly_requests == 7200
    assert hourly.fits_within_quota is False


def test_scan_run_repository_prevents_overlap_and_clears_stale_runs():
    now = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
    db = FullFakeSupabase(
        {
            "scan_runs": [
                {
                    "id": "stale-1",
                    "status": "running",
                    "started_at": (now - timedelta(minutes=60)).isoformat(),
                },
                {
                    "id": "active-1",
                    "status": "running",
                    "started_at": (now - timedelta(minutes=5)).isoformat(),
                },
            ]
        }
    )
    repo = ScanRunRepository(supabase=db)

    assert repo.has_active_scan(stale_after_minutes=30, now_utc=now)["id"] == "active-1"
    closed = repo.mark_stale_scans_failed(stale_after_minutes=30, now_utc=now)
    assert closed == 1
    stale_row = next(r for r in db.tables["scan_runs"] if r["id"] == "stale-1")
    assert stale_row["status"] == "failed"


def test_run_agent_scan_dry_run_and_overlap_guard(monkeypatch):
    from dataclasses import replace
    from app.services import scan_engine

    monkeypatch.setattr(
        scan_engine,
        "settings",
        replace(
            scan_engine.settings,
            enable_live_providers=False,
            enable_live_alerts=False,
        ),
    )
    db = FullFakeSupabase(build_tables())
    result = run_agent_scan(
        live_providers=True,  # Blocked by ENABLE_LIVE_PROVIDERS=false kill switch!
        max_searches_per_scan=2,
        supabase=db,
        usage_loader=lambda: [],
    )

    assert result["status"] == "completed"
    assert result["mode"] == "dry_run"
    assert result["searches_performed"] == 0
    assert len(db.tables["scan_runs"]) == 1
    assert db.tables["scan_runs"][0]["status"] == "completed"

    # Simulate an already-running scan -> overlap guard skips cleanly
    db.tables["scan_runs"].append(
        {
            "id": "running-now",
            "status": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    overlap_res = run_agent_scan(supabase=db, usage_loader=lambda: [])
    assert overlap_res["status"] == "skipped_overlap"
    assert overlap_res["active_scan_id"] == "running-now"


def test_run_agent_scan_controlled_live_mode_and_failure_diagnosis():
    tables = build_tables()
    tables["flight_routes"] = [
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
    ]
    db = FullFakeSupabase(tables)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/security/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1799})
        return httpx.Response(200, json=sample_amadeus_payload())

    live_res = run_agent_scan(
        live_providers=True,
        live_alerts=False,
        enforce_config_kill_switches=False,
        max_searches_per_scan=1,
        supabase=db,
        provider_manager=make_live_amadeus_manager(handler),
        usage_loader=lambda: [
            {
                "provider": "Amadeus",
                "endpoint": "flight_offers_search",
                "request_count": 1,
                "request_limit": 2000,
            }
        ],
    )
    assert live_res["status"] == "completed"
    assert live_res["mode"] == "live"
    assert live_res["fares_found"] == 1
    assert live_res["alerts_summary"]["dry_run_count"] == 1
    assert len(db.tables["fare_observations"]) == 1
    assert len(db.tables["alert_notifications"]) == 1

    # Now test failure diagnosis when active routes are empty
    empty_tables = build_tables()
    empty_tables["flight_routes"] = []
    fail_db = FullFakeSupabase(empty_tables)
    fail_res = run_agent_scan(supabase=fail_db, usage_loader=lambda: [])
    assert fail_res["status"] == "failed"
    assert fail_res["failed_agent"] == "route"
    assert fail_res["quality"]["overall_status"] == "failed"
    assert fail_db.tables["scan_runs"][0]["status"] == "failed"


def test_worker_cli_estimate_only_and_exit_codes(capsys):
    exit_est = worker_main(["--estimate-only", "--max-searches", "5", "--scans-per-day", "2"])
    assert exit_est == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["projected_monthly_requests"] == 300

    exit_ok = worker_main(
        ["--mode", "dry"],
        scan_runner=lambda **_kw: {"scan_id": "s1", "status": "completed"},
    )
    assert exit_ok == 0

    exit_fail = worker_main(
        ["--mode", "dry"],
        scan_runner=lambda **_kw: {"scan_id": "s2", "status": "failed", "error": "boom"},
    )
    assert exit_fail == 1

    captured_kwargs = {}

    def capture_runner(**kwargs):
        captured_kwargs.update(kwargs)
        return {"scan_id": "s3", "status": "completed"}

    exit_targeted = worker_main(
        [
            "--mode",
            "dry",
            "--origin",
            "yyz",
            "--destination",
            "bom",
            "--departure-date",
            "2027-02-10",
            "--return-date",
            "2027-02-24",
            "--max-price-inr",
            "42000",
        ],
        scan_runner=capture_runner,
    )
    assert exit_targeted == 0
    assert captured_kwargs["route_request"]["routes"][0]["origin_code"] == "YYZ"
    assert captured_kwargs["route_request"]["routes"][0]["destination_code"] == "BOM"
    assert captured_kwargs["deal_request"]["thresholds"]["opportunity_threshold"] == 42000.0
