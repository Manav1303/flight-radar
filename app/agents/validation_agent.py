from collections.abc import Mapping
from typing import Any

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.services.fare_validation import validate_fare_offers


class ValidationAgent(BaseAgent):
    """
    Validates normalized fare offers before deal evaluation or alert delivery.

    Contract:
    - Name: ``validation``
    - Consumes: ``validation_request.offers`` or upstream ``context.data["fare"]["offers"]``
    - Produces: ``valid_offers``, ``rejected_offers``, ``summary``, ``dry_run``
    - Side effects: pure validation; makes zero network or database writes
    - Events emitted (when ``event_bus`` is supplied): ``validation.completed``,
      ``validation.rejected``, and ``validation.failed``
    """

    name = "validation"

    def __init__(self, event_bus: EventBus | None = None) -> None:
        self.event_bus = event_bus

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(AgentEvent(event_type, self.name, payload))

    def _fail(self, scan_id: str, message: str) -> AgentResult:
        self._publish(
            "validation.failed",
            {"scan_id": scan_id, "error": message},
        )
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.FAILED,
            error=message,
        )

    def _extract_offers(
        self,
        context: AgentContext,
        request: Mapping[str, Any],
    ) -> tuple[list[Any] | None, bool]:
        if "offers" in request:
            offers = request["offers"]
            dry_run = bool(request.get("dry_run", False))
            return (offers if isinstance(offers, list) else None), dry_run

        upstream_fare = context.data.get("fare")
        if isinstance(upstream_fare, Mapping) and "offers" in upstream_fare:
            offers = upstream_fare["offers"]
            dry_run = bool(upstream_fare.get("dry_run", False))
            return (offers if isinstance(offers, list) else None), dry_run

        return None, False

    def run(self, context: AgentContext) -> AgentResult:
        raw_request = context.data.get("validation_request", {})
        if raw_request is not None and not isinstance(raw_request, Mapping):
            return self._fail(
                context.scan_id,
                "validation_request must be a mapping when provided",
            )
        request = raw_request or {}

        offers, upstream_dry_run = self._extract_offers(context, request)
        if offers is None:
            return self._fail(
                context.scan_id,
                "Missing offers list in validation_request or upstream fare output",
            )

        batch = validate_fare_offers(offers)

        if batch.rejected_count > 0:
            self._publish(
                "validation.rejected",
                {
                    "scan_id": context.scan_id,
                    "rejected_count": batch.rejected_count,
                    "sample_codes": [
                        issue["code"]
                        for item in batch.rejected_offers[:5]
                        for issue in item.get("issues", [])
                    ],
                },
            )

        fail_on_all_rejected = bool(request.get("fail_on_all_rejected", False))
        if (
            fail_on_all_rejected
            and batch.total_checked > 0
            and batch.valid_count == 0
        ):
            return self._fail(
                context.scan_id,
                f"All {batch.total_checked} fare offers failed validation",
            )

        self._publish(
            "validation.completed",
            {
                "scan_id": context.scan_id,
                "total_checked": batch.total_checked,
                "valid_count": batch.valid_count,
                "rejected_count": batch.rejected_count,
                "dry_run": upstream_dry_run,
            },
        )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data={
                "dry_run": upstream_dry_run,
                "valid_offers": batch.valid_offers,
                "rejected_offers": batch.rejected_offers,
                "summary": {
                    "total_checked": batch.total_checked,
                    "valid_count": batch.valid_count,
                    "rejected_count": batch.rejected_count,
                },
            },
        )
