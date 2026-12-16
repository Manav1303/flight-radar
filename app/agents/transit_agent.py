from collections.abc import Mapping
from typing import Any

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.services.transit_analysis import (
    assess_itinerary_transit,
    parse_transit_policy,
)


class TransitAgent(BaseAgent):
    """
    Evaluates connection practicality, layovers, overnight stops, airport
    changes, and transfer risks for qualified deals or validated offers.

    Contract:
    - Name: ``transit``
    - Consumes: ``transit_request.offers`` or upstream
      ``context.data["deal"]["qualified_deals"]`` (or ``validation.valid_offers``)
    - Produces: ``assessed_deals``, ``feasible_deals``, ``flagged_deals``,
      ``summary``, ``dry_run``
    - Side effects: pure itinerary evaluation; zero network or database writes
    - Events emitted (when ``event_bus`` is supplied): ``transit.assessed``,
      ``transit.risk_flagged``, and ``transit.failed``
    """

    name = "transit"

    def __init__(self, event_bus: EventBus | None = None) -> None:
        self.event_bus = event_bus

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(AgentEvent(event_type, self.name, payload))

    def _fail(self, scan_id: str, message: str) -> AgentResult:
        self._publish(
            "transit.failed",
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

        upstream_deal = context.data.get("deal")
        if isinstance(upstream_deal, Mapping):
            key = (
                "evaluated_offers"
                if request.get("include_unqualified", False)
                else "qualified_deals"
            )
            if key in upstream_deal:
                offers = upstream_deal[key]
                dry_run = bool(upstream_deal.get("dry_run", False))
                return (offers if isinstance(offers, list) else None), dry_run

        upstream_val = context.data.get("validation")
        if isinstance(upstream_val, Mapping) and "valid_offers" in upstream_val:
            offers = upstream_val["valid_offers"]
            dry_run = bool(upstream_val.get("dry_run", False))
            return (offers if isinstance(offers, list) else None), dry_run

        return None, False

    def run(self, context: AgentContext) -> AgentResult:
        raw_request = context.data.get("transit_request", {})
        if raw_request is not None and not isinstance(raw_request, Mapping):
            return self._fail(
                context.scan_id,
                "transit_request must be a mapping when provided",
            )
        request = raw_request or {}

        offers, upstream_dry_run = self._extract_offers(context, request)
        if offers is None:
            return self._fail(
                context.scan_id,
                "Missing offers in transit_request, upstream deal, or validation output",
            )

        try:
            policy = parse_transit_policy(request.get("policy"))
        except Exception as exc:
            return self._fail(context.scan_id, f"Invalid transit policy: {exc}")

        if not offers:
            self._publish(
                "transit.assessed",
                {
                    "scan_id": context.scan_id,
                    "assessed_count": 0,
                    "feasible_count": 0,
                    "risky_count": 0,
                    "dry_run": upstream_dry_run,
                },
            )
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.SUCCESS,
                data={
                    "dry_run": upstream_dry_run,
                    "assessed_deals": [],
                    "feasible_deals": [],
                    "flagged_deals": [],
                    "summary": {
                        "assessed_count": 0,
                        "feasible_count": 0,
                        "risky_count": 0,
                        "overnight_count": 0,
                        "airport_change_count": 0,
                        "tight_connection_count": 0,
                    },
                },
            )

        assessed: list[dict[str, Any]] = []
        try:
            for item in offers:
                if not isinstance(item, Mapping):
                    return self._fail(context.scan_id, "Offer entry must be a mapping")
                assessed.append(assess_itinerary_transit(item, policy=policy))
        except Exception as exc:
            return self._fail(context.scan_id, f"Transit analysis failed: {exc}")

        assessed.sort(
            key=lambda d: (
                -d["adjusted_deal_score"],
                -d["transit_assessment"]["practicality_score"],
            )
        )
        feasible_deals = [
            d for d in assessed if d["transit_assessment"]["transit_feasible"]
        ]
        flagged_deals = [d for d in assessed if d["transit_assessment"]["flags"]]

        risky_count = sum(
            1
            for d in assessed
            if d["transit_assessment"]["transit_grade"] == "risky"
        )
        overnight_count = sum(
            1
            for d in assessed
            if "overnight_layover" in d["transit_assessment"]["flags"]
        )
        airport_change_count = sum(
            1
            for d in assessed
            if "airport_change" in d["transit_assessment"]["flags"]
        )
        tight_connection_count = sum(
            1
            for d in assessed
            if "tight_connection" in d["transit_assessment"]["flags"]
            or "infeasible_tight_connection" in d["transit_assessment"]["flags"]
        )

        if risky_count > 0:
            self._publish(
                "transit.risk_flagged",
                {
                    "scan_id": context.scan_id,
                    "risky_count": risky_count,
                    "overnight_count": overnight_count,
                    "airport_change_count": airport_change_count,
                    "tight_connection_count": tight_connection_count,
                },
            )

        self._publish(
            "transit.assessed",
            {
                "scan_id": context.scan_id,
                "assessed_count": len(assessed),
                "feasible_count": len(feasible_deals),
                "risky_count": risky_count,
                "dry_run": upstream_dry_run,
            },
        )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data={
                "dry_run": upstream_dry_run,
                "assessed_deals": assessed,
                "feasible_deals": feasible_deals,
                "flagged_deals": flagged_deals,
                "summary": {
                    "assessed_count": len(assessed),
                    "feasible_count": len(feasible_deals),
                    "risky_count": risky_count,
                    "overnight_count": overnight_count,
                    "airport_change_count": airport_change_count,
                    "tight_connection_count": tight_connection_count,
                },
            },
        )
