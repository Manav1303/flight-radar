from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.services.quality_monitor import (
    ScanEventTracker,
    evaluate_scan_quality,
    parse_quality_thresholds,
)


class QualityAgent(BaseAgent):
    """
    Cross-cutting observability agent monitoring agent outcomes, provider
    errors, data freshness/completeness, and quota consumption.

    Contract:
    - Name: ``quality``
    - Attaches a ``ScanEventTracker`` to ``event_bus`` when provided so all
      lifecycle and failure events in a scan are recorded automatically.
    - Consumes: ``context.data`` across executed stages, tracked events, and
      optional ``quality_request`` (``thresholds``, ``provider_usage``,
      ``fail_on_agent_failure``, ``fail_on_degraded``).
    - Produces: ``overall_status`` (``"healthy" | "degraded" | "failed"``),
      ``agent_outcomes``, ``provider_health``, ``data_quality``, ``quota_status``,
      and actionable ``findings``.
    - Events emitted: ``quality.reported``, ``quality.warning``, ``quality.failed``.
    """

    name = "quality"

    def __init__(
        self,
        *,
        event_bus: EventBus | None = None,
        tracker: ScanEventTracker | None = None,
        usage_loader: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.event_bus = event_bus
        self.tracker = tracker or ScanEventTracker()
        if self.event_bus is not None and tracker is None:
            self.tracker.attach(self.event_bus)
        self.usage_loader = usage_loader

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(AgentEvent(event_type, self.name, payload))

    def _fail(self, scan_id: str, message: str) -> AgentResult:
        self._publish(
            "quality.failed",
            {"scan_id": scan_id, "error": message},
        )
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.FAILED,
            error=message,
        )

    def run(self, context: AgentContext) -> AgentResult:
        raw_request = context.data.get("quality_request", {})
        if raw_request is not None and not isinstance(raw_request, Mapping):
            return self._fail(
                context.scan_id,
                "quality_request must be a mapping when provided",
            )
        request = raw_request or {}

        try:
            thresholds = parse_quality_thresholds(request.get("thresholds"))
        except Exception as exc:
            return self._fail(context.scan_id, f"Invalid quality thresholds: {exc}")

        usage_rows = request.get("provider_usage")
        if usage_rows is None and self.usage_loader is not None:
            try:
                usage_rows = self.usage_loader()
            except Exception as exc:
                return self._fail(
                    context.scan_id,
                    f"Failed to load provider quota usage: {exc}",
                )

        if usage_rows is not None and not isinstance(usage_rows, list):
            return self._fail(
                context.scan_id,
                "provider_usage must be a list when provided",
            )

        now_utc = request.get("now_utc")
        if now_utc is not None and not isinstance(now_utc, datetime):
            return self._fail(context.scan_id, "now_utc must be a datetime object")

        report = evaluate_scan_quality(
            scan_id=context.scan_id,
            context_data=context.data,
            agent_outcomes=self.tracker.agent_outcomes.get(context.scan_id, {}),
            tracked_events=self.tracker.events_by_scan.get(context.scan_id, []),
            provider_usage_rows=usage_rows,
            thresholds=thresholds,
            now_utc=now_utc,
        )

        if report["overall_status"] != "healthy":
            self._publish(
                "quality.warning",
                {
                    "scan_id": context.scan_id,
                    "overall_status": report["overall_status"],
                    "findings_count": len(report["findings"]),
                    "codes": [f["code"] for f in report["findings"]],
                },
            )

        self._publish(
            "quality.reported",
            {
                "scan_id": context.scan_id,
                "overall_status": report["overall_status"],
                "findings_count": len(report["findings"]),
            },
        )

        fail_on_agent_failure = bool(request.get("fail_on_agent_failure", False))
        fail_on_degraded = bool(request.get("fail_on_degraded", False))
        if fail_on_agent_failure and report["overall_status"] == "failed":
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                data=report,
                error="Scan quality failed due to upstream agent/delivery errors",
            )
        if fail_on_degraded and report["overall_status"] in ("degraded", "failed"):
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                data=report,
                error=f"Scan quality status is {report['overall_status']}",
            )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data=report,
        )
