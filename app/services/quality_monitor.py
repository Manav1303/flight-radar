from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import time
from typing import Any

from app.agents.events import AgentEvent, EventBus
from app.providers.schemas import utc_now


@dataclass(frozen=True)
class QualityThresholds:
    """Configurable thresholds for scan health and data-quality diagnostics."""

    max_observation_age_minutes: int = 120
    max_provider_error_rate: float = 0.25
    max_validation_rejection_rate: float = 0.20
    quota_warning_ratio: float = 0.80

    def __post_init__(self) -> None:
        if self.max_observation_age_minutes < 1:
            raise ValueError("max_observation_age_minutes must be at least 1")
        for name, ratio in (
            ("max_provider_error_rate", self.max_provider_error_rate),
            ("max_validation_rejection_rate", self.max_validation_rejection_rate),
            ("quota_warning_ratio", self.quota_warning_ratio),
        ):
            if not 0.0 <= ratio <= 1.0:
                raise ValueError(f"{name} must be between 0.0 and 1.0")


def parse_quality_thresholds(raw: Mapping[str, Any] | None) -> QualityThresholds:
    if raw is None:
        return QualityThresholds()
    if not isinstance(raw, Mapping):
        raise ValueError("thresholds must be a mapping")
    return QualityThresholds(
        max_observation_age_minutes=int(raw.get("max_observation_age_minutes", 120)),
        max_provider_error_rate=float(raw.get("max_provider_error_rate", 0.25)),
        max_validation_rejection_rate=float(
            raw.get("max_validation_rejection_rate", 0.20)
        ),
        quota_warning_ratio=float(raw.get("quota_warning_ratio", 0.80)),
    )


@dataclass(frozen=True)
class QualityFinding:
    severity: str  # "error" | "warning" | "info"
    component: str
    code: str
    message: str
    recommendation: str


class ScanEventTracker:
    """
    Cross-cutting ``EventBus`` subscriber that records agent outcomes, timings,
    and domain events per ``scan_id``.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._started_at: dict[tuple[str, str], float] = {}
        self.events_by_scan: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.agent_outcomes: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

    def attach(self, event_bus: EventBus) -> None:
        """Subscribe to lifecycle and domain events on ``event_bus``."""
        for event_type in (
            "agent.started",
            "agent.completed",
            "agent.failed",
            "airport.failed",
            "route.budget_trimmed",
            "route.failed",
            "fare.partial_failure",
            "fare.failed",
            "validation.rejected",
            "validation.failed",
            "deal.failed",
            "transit.risk_flagged",
            "transit.failed",
            "alert.failed",
        ):
            event_bus.subscribe(event_type, self.handle_event)

    def handle_event(self, event: AgentEvent) -> None:
        scan_id = str(event.payload.get("scan_id", "unknown"))
        self.events_by_scan[scan_id].append(
            {
                "event_type": event.event_type,
                "source": event.source,
                "payload": dict(event.payload),
            }
        )

        agent_name = event.source
        if event.event_type == "agent.started":
            self._started_at[(scan_id, agent_name)] = self._clock()
            self.agent_outcomes[scan_id][agent_name] = {
                "status": "running",
                "duration_ms": None,
                "error": None,
            }
        elif event.event_type in ("agent.completed", "agent.failed"):
            started = self._started_at.pop((scan_id, agent_name), None)
            duration_ms = (
                round((self._clock() - started) * 1000.0, 3)
                if started is not None
                else None
            )
            status = (
                "completed" if event.event_type == "agent.completed" else "failed"
            )
            self.agent_outcomes[scan_id][agent_name] = {
                "status": status,
                "duration_ms": duration_ms,
                "error": event.payload.get("error"),
            }
        elif event.event_type.endswith(".failed"):
            existing = self.agent_outcomes[scan_id].get(agent_name, {})
            if existing.get("error") is None and event.payload.get("error"):
                existing["error"] = event.payload.get("error")
                existing.setdefault("status", "failed")
                self.agent_outcomes[scan_id][agent_name] = existing


def _parse_iso_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def evaluate_scan_quality(
    *,
    scan_id: str,
    context_data: Mapping[str, Any],
    agent_outcomes: Mapping[str, Mapping[str, Any]] | None = None,
    tracked_events: list[dict[str, Any]] | None = None,
    provider_usage_rows: list[Mapping[str, Any]] | None = None,
    thresholds: QualityThresholds | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Produce a structured health summary and actionable diagnostics for a scan."""
    cfg = thresholds or QualityThresholds()
    reference_now = now_utc or utc_now()
    outcomes = {name: dict(info) for name, info in (agent_outcomes or {}).items()}
    events = list(tracked_events or [])
    findings: list[QualityFinding] = []

    # 1. Agent failure detection
    failed_agents = [
        (name, info)
        for name, info in outcomes.items()
        if info.get("status") == "failed"
    ]
    for agent_name, info in failed_agents:
        findings.append(
            QualityFinding(
                severity="error",
                component=agent_name,
                code="agent_failed",
                message=f"Agent '{agent_name}' failed: {info.get('error') or 'unknown error'}",
                recommendation=f"Inspect '{agent_name}' inputs, upstream context, and error logs for scan {scan_id}.",
            )
        )

    # 2. Fare & provider health
    fare_data = context_data.get("fare")
    fare_map = fare_data if isinstance(fare_data, Mapping) else {}
    attempted = int(fare_map.get("searches_attempted", 0) or 0)
    succeeded = int(fare_map.get("searches_succeeded", 0) or 0)
    fare_errors = list(fare_map.get("errors") or [])
    error_count = len(fare_errors)
    error_rate = round(error_count / attempted, 4) if attempted > 0 else 0.0

    if attempted > 0 and error_rate > cfg.max_provider_error_rate:
        findings.append(
            QualityFinding(
                severity="warning",
                component="fare",
                code="high_provider_error_rate",
                message=(
                    f"Provider error rate {error_rate:.0%} ({error_count}/{attempted}) "
                    f"exceeds threshold {cfg.max_provider_error_rate:.0%}"
                ),
                recommendation="Check provider latency, rate limits, and retry/backoff settings before increasing scan frequency.",
            )
        )

    # 3. Validation & freshness / completeness checks
    val_data = context_data.get("validation")
    val_map = val_data if isinstance(val_data, Mapping) else {}
    val_summary = val_map.get("summary") or {}
    checked = int(val_summary.get("total_checked", 0) or 0)
    valid_count = int(val_summary.get("valid_count", 0) or 0)
    rejected_count = int(val_summary.get("rejected_count", 0) or 0)
    rejection_rate = round(rejected_count / checked, 4) if checked > 0 else 0.0

    if checked > 0 and rejection_rate > cfg.max_validation_rejection_rate:
        findings.append(
            QualityFinding(
                severity="warning",
                component="validation",
                code="high_validation_rejection_rate",
                message=(
                    f"Validation rejected {rejected_count}/{checked} offers "
                    f"({rejection_rate:.0%})"
                ),
                recommendation="Review rejected offer issue codes and verify provider adapter normalization fixtures.",
            )
        )

    offers_to_inspect = (
        val_map.get("valid_offers")
        if isinstance(val_map.get("valid_offers"), list)
        else fare_map.get("offers")
    )
    stale_count = 0
    missing_booking_links = 0
    stale_cutoff = reference_now - timedelta(minutes=cfg.max_observation_age_minutes)

    if isinstance(offers_to_inspect, list):
        for offer in offers_to_inspect:
            if not isinstance(offer, Mapping):
                continue
            obs_dt = _parse_iso_dt(offer.get("observed_at"))
            if obs_dt is None or obs_dt < stale_cutoff:
                stale_count += 1
            if not offer.get("booking_url"):
                missing_booking_links += 1

    if stale_count > 0:
        findings.append(
            QualityFinding(
                severity="warning",
                component="fare",
                code="stale_observations",
                message=f"{stale_count} offer(s) have missing or stale observation timestamps (> {cfg.max_observation_age_minutes}m old)",
                recommendation="Verify provider freshness and UTC clock synchronization.",
            )
        )

    # 4. Transit & Alert checks
    transit_data = context_data.get("transit")
    transit_map = transit_data if isinstance(transit_data, Mapping) else {}
    transit_summary = transit_map.get("summary") or {}
    risky_count = int(transit_summary.get("risky_count", 0) or 0)
    assessed_count = int(transit_summary.get("assessed_count", 0) or 0)
    if assessed_count > 0 and risky_count == assessed_count:
        findings.append(
            QualityFinding(
                severity="info",
                component="transit",
                code="all_deals_risky_transit",
                message=f"All {assessed_count} qualified deal(s) flagged with risky transit connections",
                recommendation="Consider tightening route/layover filters or reviewing alternate airports.",
            )
        )

    alert_data = context_data.get("alert")
    alert_map = alert_data if isinstance(alert_data, Mapping) else {}
    alert_summary = alert_map.get("summary") or {}
    alert_failed_count = int(alert_summary.get("failed_count", 0) or 0)
    if alert_failed_count > 0:
        findings.append(
            QualityFinding(
                severity="error",
                component="alert",
                code="alert_delivery_failures",
                message=f"{alert_failed_count} alert delivery failure(s) occurred",
                recommendation="Check Telegram credentials, chat ID permissions, and API connectivity.",
            )
        )

    # 5. Quota utilization checks
    quota_status: list[dict[str, Any]] = []
    for row in provider_usage_rows or []:
        req_count = int(row.get("request_count", 0) or 0)
        req_limit = row.get("request_limit")
        ratio = (
            round(req_count / req_limit, 4)
            if isinstance(req_limit, int) and req_limit > 0
            else None
        )
        warning = ratio is not None and ratio >= cfg.quota_warning_ratio
        quota_status.append(
            {
                "provider": row.get("provider"),
                "endpoint": row.get("endpoint"),
                "request_count": req_count,
                "request_limit": req_limit,
                "utilization_ratio": ratio,
                "warning": warning,
            }
        )
        if warning and ratio is not None:
            findings.append(
                QualityFinding(
                    severity="warning",
                    component="quota",
                    code="quota_threshold_warning",
                    message=(
                        f"{row.get('provider')}:{row.get('endpoint')} quota at "
                        f"{ratio:.0%} ({req_count}/{req_limit})"
                    ),
                    recommendation="Reduce search volume or tighten RouteAgent max_total_queries before exceeding monthly quota.",
                )
            )

    has_errors = any(f.severity == "error" for f in findings)
    has_warnings = any(f.severity == "warning" for f in findings)
    if has_errors:
        overall_status = "failed"
    elif has_warnings:
        overall_status = "degraded"
    else:
        overall_status = "healthy"

    return {
        "scan_id": scan_id,
        "overall_status": overall_status,
        "evaluated_at": reference_now.astimezone(timezone.utc).isoformat(),
        "agent_outcomes": outcomes,
        "events_recorded": len(events),
        "provider_health": {
            "searches_attempted": attempted,
            "searches_succeeded": succeeded,
            "error_count": error_count,
            "error_rate": error_rate,
            "quota_consumed_count": int(fare_map.get("quota_consumed_count", 0) or 0),
            "request_ids": list(fare_map.get("request_ids") or []),
            "errors": fare_errors,
        },
        "data_quality": {
            "total_checked": checked,
            "valid_count": valid_count,
            "rejected_count": rejected_count,
            "rejection_rate": rejection_rate,
            "stale_offers_count": stale_count,
            "missing_booking_links_count": missing_booking_links,
        },
        "quota_status": quota_status,
        "findings": [asdict(f) for f in findings],
    }
