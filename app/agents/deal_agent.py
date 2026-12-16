from collections.abc import Callable, Mapping
from typing import Any

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.database.fare_observations import FareObservationRepository
from app.services.currency import (
    ExchangeRateQuote,
    ExchangeRateUnavailableError,
    parse_exchange_rate_quotes,
)
from app.services.deal_scoring import (
    DealTier,
    deduplicate_evaluated_deals,
    evaluate_offer_deal,
    parse_deal_thresholds,
)


class DealAgent(BaseAgent):
    """
    Evaluates validated fare offers against configurable thresholds,
    timestamped exchange rates, and historical route observations.

    Contract:
    - Name: ``deal``
    - Consumes: ``deal_request.offers`` or upstream ``context.data["validation"]["valid_offers"]``
    - Refuses unvalidated offers when ``require_validated=True`` (default)
    - Produces: ``evaluated_offers``, ``qualified_deals``, ``summary``, ``errors``, ``dry_run``
    - Side effects: read-only historical queries on ``fare_observations`` when enabled
    - Events emitted (when ``event_bus`` is supplied): ``deal.evaluated``,
      ``deal.qualified``, and ``deal.failed``
    """

    name = "deal"

    def __init__(
        self,
        observation_repository: FareObservationRepository | None = None,
        rate_lookup: Callable[[str, str], ExchangeRateQuote | None] | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self.observation_repository = observation_repository
        self.rate_lookup = rate_lookup
        self.event_bus = event_bus

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(AgentEvent(event_type, self.name, payload))

    def _fail(self, scan_id: str, message: str) -> AgentResult:
        self._publish(
            "deal.failed",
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

        upstream_val = context.data.get("validation")
        if isinstance(upstream_val, Mapping) and "valid_offers" in upstream_val:
            offers = upstream_val["valid_offers"]
            dry_run = bool(upstream_val.get("dry_run", False))
            return (offers if isinstance(offers, list) else None), dry_run

        return None, False

    def _build_rate_lookup(
        self,
        request: Mapping[str, Any],
    ) -> Callable[[str, str], ExchangeRateQuote | None] | None:
        raw_rates = request.get("exchange_rates")
        if raw_rates is None:
            return self.rate_lookup
        if not isinstance(raw_rates, list):
            raise ValueError("exchange_rates must be a list of quote mappings")

        quotes_map = parse_exchange_rate_quotes(raw_rates)

        def _combined_lookup(base: str, target: str) -> ExchangeRateQuote | None:
            found = quotes_map.get((base, target))
            if found is not None:
                return found
            return self.rate_lookup(base, target) if self.rate_lookup else None

        return _combined_lookup

    def run(self, context: AgentContext) -> AgentResult:
        raw_request = context.data.get("deal_request", {})
        if raw_request is not None and not isinstance(raw_request, Mapping):
            return self._fail(
                context.scan_id,
                "deal_request must be a mapping when provided",
            )
        request = raw_request or {}

        offers, upstream_dry_run = self._extract_offers(context, request)
        if offers is None:
            return self._fail(
                context.scan_id,
                "Missing offers in deal_request or upstream validation output",
            )

        try:
            thresholds = parse_deal_thresholds(request.get("thresholds"))
            rate_lookup = self._build_rate_lookup(request)
        except Exception as exc:
            return self._fail(context.scan_id, f"Invalid deal configuration: {exc}")

        if upstream_dry_run and not offers:
            self._publish(
                "deal.evaluated",
                {
                    "scan_id": context.scan_id,
                    "evaluated_count": 0,
                    "qualified_count": 0,
                    "strong_count": 0,
                    "opportunity_count": 0,
                    "dry_run": True,
                },
            )
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.SUCCESS,
                data={
                    "dry_run": True,
                    "thresholds": {
                        "target_currency": thresholds.target_currency,
                        "strong_threshold": float(thresholds.strong_threshold),
                        "opportunity_threshold": float(thresholds.opportunity_threshold),
                    },
                    "evaluated_offers": [],
                    "qualified_deals": [],
                    "summary": {
                        "evaluated_count": 0,
                        "qualified_count": 0,
                        "strong_count": 0,
                        "opportunity_count": 0,
                        "deduplicated_removed": 0,
                    },
                    "errors": [],
                },
            )

        require_validated = bool(request.get("require_validated", True))
        for offer in offers:
            if not isinstance(offer, Mapping):
                return self._fail(context.scan_id, "Offer entry must be a mapping")
            if require_validated and offer.get("validation_status") != "valid":
                return self._fail(
                    context.scan_id,
                    "DealAgent requires offers to pass ValidationAgent (validation_status='valid')",
                )

        preloaded_history = request.get("history_by_route") or {}
        if not isinstance(preloaded_history, Mapping):
            return self._fail(
                context.scan_id,
                "history_by_route must be a mapping keyed by 'ORIGIN-DEST'",
            )
        use_repo_history = bool(
            request.get("use_repository_history", self.observation_repository is not None)
        )
        history_cache: dict[tuple[str, str], list[Mapping[str, Any]]] = {}

        evaluated_raw: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for offer in offers:
            origin = str(offer.get("origin_code", "")).strip().upper()
            dest = str(offer.get("destination_code", "")).strip().upper()
            route_key = (origin, dest)

            if route_key not in history_cache:
                str_key = f"{origin}-{dest}"
                if str_key in preloaded_history:
                    history_cache[route_key] = list(preloaded_history[str_key])
                elif use_repo_history and self.observation_repository is not None:
                    history_cache[route_key] = (
                        self.observation_repository.get_observations_for_route(
                            origin, dest
                        )
                    )
                else:
                    history_cache[route_key] = []

            try:
                evaluated = evaluate_offer_deal(
                    offer,
                    thresholds=thresholds,
                    historical_rows=history_cache[route_key],
                    rate_lookup=rate_lookup,
                )
                evaluated_raw.append(evaluated)
            except ExchangeRateUnavailableError as exc:
                errors.append(
                    {
                        "provider_offer_id": offer.get("provider_offer_id"),
                        "origin_code": origin,
                        "destination_code": dest,
                        "currency": offer.get("currency"),
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    }
                )
            except Exception as exc:
                errors.append(
                    {
                        "provider_offer_id": offer.get("provider_offer_id"),
                        "origin_code": origin,
                        "destination_code": dest,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    }
                )

        if offers and not evaluated_raw and errors:
            return self._fail(
                context.scan_id,
                f"Deal evaluation failed for all offers: {errors[0]['error']}",
            )

        ranked_offers, dedup_removed = deduplicate_evaluated_deals(evaluated_raw)
        qualified_deals = [item for item in ranked_offers if item["qualified"]]
        strong_count = sum(
            1 for item in qualified_deals if item["deal_tier"] == DealTier.STRONG.value
        )
        opportunity_count = sum(
            1
            for item in qualified_deals
            if item["deal_tier"] == DealTier.OPPORTUNITY.value
        )

        self._publish(
            "deal.evaluated",
            {
                "scan_id": context.scan_id,
                "evaluated_count": len(ranked_offers),
                "qualified_count": len(qualified_deals),
                "strong_count": strong_count,
                "opportunity_count": opportunity_count,
                "deduplicated_removed": dedup_removed,
            },
        )

        if qualified_deals:
            top = qualified_deals[0]
            self._publish(
                "deal.qualified",
                {
                    "scan_id": context.scan_id,
                    "qualified_count": len(qualified_deals),
                    "top_origin": top["origin_code"],
                    "top_destination": top["destination_code"],
                    "top_price": top["converted_amount"],
                    "top_currency": top["converted_currency"],
                    "top_tier": top["deal_tier"],
                    "top_score": top["deal_score"],
                },
            )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data={
                "dry_run": upstream_dry_run,
                "thresholds": {
                    "target_currency": thresholds.target_currency,
                    "strong_threshold": float(thresholds.strong_threshold),
                    "opportunity_threshold": float(thresholds.opportunity_threshold),
                },
                "evaluated_offers": ranked_offers,
                "qualified_deals": qualified_deals,
                "summary": {
                    "evaluated_count": len(ranked_offers),
                    "qualified_count": len(qualified_deals),
                    "strong_count": strong_count,
                    "opportunity_count": opportunity_count,
                    "deduplicated_removed": dedup_removed,
                },
                "errors": errors,
            },
        )
