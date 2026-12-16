from collections.abc import Mapping
from typing import Any

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.database.fare_observations import FareObservationRepository
from app.provider_manager import ProviderManager, create_provider_manager
from app.providers.base import (
    ProviderDisabledError,
    ProviderError,
    QuotaExceededError,
)
from app.providers.schemas import NormalizedFareOffer
from app.services.fare_search import (
    build_fare_search_tasks,
    deduplicate_offers,
    serialize_offer,
)


class FareAgent(BaseAgent):
    """
    Executes bounded fare searches through ``ProviderManager`` and persists
    normalized fare observations.

    Contract:
    - Name: ``fare``
    - Consumes: ``fare_request.tasks`` or upstream ``context.data["route"]["tasks"]``
    - Defaults: ``dry_run=True`` (zero quota consumed, zero live API calls)
    - Side effects: appends new rows to ``fare_observations`` only when valid
      offers are returned and ``persist_observations`` is enabled
    - Events emitted (when ``event_bus`` is supplied): ``fare.planned``,
      ``fare.searched``, ``fare.observed``, ``fare.partial_failure``, ``fare.failed``
    """

    name = "fare"

    def __init__(
        self,
        provider_manager: ProviderManager | None = None,
        observation_repository: FareObservationRepository | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self.provider_manager = provider_manager or create_provider_manager()
        self.observation_repository = (
            observation_repository or FareObservationRepository()
        )
        self.event_bus = event_bus

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(AgentEvent(event_type, self.name, payload))

    def _fail(self, scan_id: str, message: str) -> AgentResult:
        self._publish(
            "fare.failed",
            {"scan_id": scan_id, "error": message},
        )
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.FAILED,
            error=message,
        )

    def _extract_route_tasks(
        self,
        context: AgentContext,
        request: Mapping[str, Any],
    ) -> list[Mapping[str, Any]] | None:
        if "tasks" in request:
            tasks = request["tasks"]
            return tasks if isinstance(tasks, list) else None

        upstream_route = context.data.get("route")
        if isinstance(upstream_route, Mapping) and isinstance(
            upstream_route.get("tasks"), list
        ):
            return upstream_route["tasks"]

        return None

    def run(self, context: AgentContext) -> AgentResult:
        raw_request = context.data.get("fare_request", {})
        if raw_request is not None and not isinstance(raw_request, Mapping):
            return self._fail(
                context.scan_id,
                "fare_request must be a mapping when provided",
            )
        request = raw_request or {}

        route_tasks = self._extract_route_tasks(context, request)
        if not route_tasks:
            return self._fail(
                context.scan_id,
                "No route tasks available for fare searching",
            )

        dry_run = bool(request.get("dry_run", True))
        persist_observations = bool(request.get("persist_observations", not dry_run))

        try:
            planned_searches = build_fare_search_tasks(
                route_tasks,
                currency=request.get("currency"),
                max_results_per_search=int(request.get("max_results_per_search", 20)),
                non_stop=bool(request.get("non_stop", False)),
                max_searches_per_pair=request.get("max_searches_per_pair"),
                max_total_searches=request.get("max_total_searches", 25),
            )
        except Exception as exc:
            return self._fail(context.scan_id, f"Invalid fare search plan: {exc}")

        if not planned_searches:
            return self._fail(
                context.scan_id,
                "Route tasks produced zero searchable date pairs",
            )

        self._publish(
            "fare.planned",
            {
                "scan_id": context.scan_id,
                "planned_searches": len(planned_searches),
                "dry_run": dry_run,
            },
        )

        collected_offers: list[NormalizedFareOffer] = []
        route_id_by_key: dict[str, str | None] = {}
        errors: list[dict[str, Any]] = []
        request_ids: list[str] = []
        searches_attempted = 0
        searches_succeeded = 0
        quota_consumed_count = 0

        for item in planned_searches:
            searches_attempted += 1
            try:
                result = self.provider_manager.execute_fare_search(
                    item.request,
                    dry_run=dry_run,
                )
                searches_succeeded += 1
                if result.quota_consumed:
                    quota_consumed_count += 1
                request_ids.append(result.request_id)

                for offer in result.offers:
                    collected_offers.append(offer)
                    route_id_by_key.setdefault(
                        offer.itinerary_key, item.source_route_id
                    )

                self._publish(
                    "fare.searched",
                    {
                        "scan_id": context.scan_id,
                        "provider": result.provider,
                        "request_id": result.request_id,
                        "origin_code": item.request.origin_code,
                        "destination_code": item.request.destination_code,
                        "departure_date": item.request.departure_date,
                        "return_date": item.request.return_date,
                        "offers_count": len(result.offers),
                        "dry_run": result.dry_run,
                        "quota_consumed": result.quota_consumed,
                    },
                )
            except (ProviderDisabledError, QuotaExceededError) as exc:
                errors.append(
                    {
                        "origin_code": item.request.origin_code,
                        "destination_code": item.request.destination_code,
                        "departure_date": item.request.departure_date,
                        "return_date": item.request.return_date,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "retryable": exc.retryable,
                    }
                )
                break
            except ProviderError as exc:
                errors.append(
                    {
                        "origin_code": item.request.origin_code,
                        "destination_code": item.request.destination_code,
                        "departure_date": item.request.departure_date,
                        "return_date": item.request.return_date,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "retryable": exc.retryable,
                    }
                )
            except Exception as exc:
                errors.append(
                    {
                        "origin_code": item.request.origin_code,
                        "destination_code": item.request.destination_code,
                        "departure_date": item.request.departure_date,
                        "return_date": item.request.return_date,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "retryable": False,
                    }
                )

        if not dry_run and searches_succeeded == 0 and errors:
            first_err = errors[0]
            return self._fail(
                context.scan_id,
                f"All fare searches failed ({first_err['error_type']}: {first_err['error']})",
            )

        dedup_offers, duplicates_removed = deduplicate_offers(collected_offers)
        observations_persisted = 0

        if persist_observations and dedup_offers:
            try:
                records = [
                    offer.to_observation_record(
                        scan_id=context.scan_id,
                        route_id=route_id_by_key.get(offer.itinerary_key),
                    )
                    for offer in dedup_offers
                ]
                inserted = self.observation_repository.insert_observations(records)
                observations_persisted = len(inserted) or len(records)
            except Exception as exc:
                return self._fail(
                    context.scan_id,
                    f"Failed to persist fare observations: {exc}",
                )

        if errors:
            self._publish(
                "fare.partial_failure",
                {
                    "scan_id": context.scan_id,
                    "searches_attempted": searches_attempted,
                    "searches_succeeded": searches_succeeded,
                    "error_count": len(errors),
                },
            )

        self._publish(
            "fare.observed",
            {
                "scan_id": context.scan_id,
                "offers_count": len(dedup_offers),
                "observations_persisted": observations_persisted,
                "deduplicated_offers_removed": duplicates_removed,
            },
        )

        serialized_offers = [
            serialize_offer(
                offer,
                source_route_id=route_id_by_key.get(offer.itinerary_key),
            )
            for offer in dedup_offers
        ]

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data={
                "dry_run": dry_run,
                "planned_searches": len(planned_searches),
                "searches_attempted": searches_attempted,
                "searches_succeeded": searches_succeeded,
                "quota_consumed_count": quota_consumed_count,
                "offers": serialized_offers,
                "observations_persisted": observations_persisted,
                "deduplicated_offers_removed": duplicates_removed,
                "partial_failure": bool(errors),
                "errors": errors,
                "request_ids": request_ids,
            },
        )
