from collections.abc import Mapping
import math
from typing import Any

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.database.airport_repository import AirportRepository
from app.services.airport_classification import (
    AirportClassification,
    classify_airport,
)
from app.services.airport_geo import haversine_km

DEFAULT_NEARBY_RADIUS_KM = 150.0


def _classification_to_dict(classification: AirportClassification) -> dict[str, Any]:
    return {
        "airport_type": classification.airport_type,
        "scheduled_service": classification.scheduled_service,
        "has_iata": classification.has_iata,
        "iata_code": classification.iata_code,
        "category": classification.category.value,
        "search_eligible": classification.search_eligible,
        "ineligibility_reason": classification.ineligibility_reason,
    }


def _enrich_airport(
    airport: Mapping[str, Any],
    classification: AirportClassification,
    *,
    distance_km: float | None = None,
    candidate_status: str | None = None,
) -> dict[str, Any]:
    enriched = dict(airport)
    enriched["classification"] = _classification_to_dict(classification)
    enriched["search_eligible"] = classification.search_eligible
    enriched["ineligibility_reason"] = classification.ineligibility_reason
    if distance_km is not None:
        enriched["distance_km"] = round(distance_km, 2)
    if candidate_status is not None:
        enriched["candidate_status"] = candidate_status
    return enriched


class AirportAgent(BaseAgent):
    """
    Resolves airport metadata and discovers nearby geographic airport candidates.

    Contract:
    - Name: ``airport``
    - Required ``AgentContext.data``: ``airport_request`` dict (or top-level
      ``mode`` / ``identifier`` / ``identifiers``) specifying ``mode``
      (``"lookup"`` or ``"nearby"``) and target identifier(s).
    - Side effects: read-only database queries; never creates or approves rows
      in ``airport_alternates``.
    - Events emitted (when ``event_bus`` is supplied): ``airport.resolved``,
      ``airport.nearby_discovered``, and ``airport.failed``.
    """

    name = "airport"

    def __init__(
        self,
        repository: AirportRepository | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self.repository = repository or AirportRepository()
        self.event_bus = event_bus

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(AgentEvent(event_type, self.name, payload))

    def _fail(self, scan_id: str, message: str) -> AgentResult:
        self._publish(
            "airport.failed",
            {"scan_id": scan_id, "error": message},
        )
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.FAILED,
            error=message,
        )

    def _extract_request(self, context: AgentContext) -> Mapping[str, Any] | None:
        if "airport_request" in context.data:
            req = context.data["airport_request"]
            return req if isinstance(req, Mapping) else None

        if any(
            key in context.data
            for key in ("mode", "identifier", "identifiers")
        ):
            return context.data

        return None

    def _run_lookup(
        self,
        context: AgentContext,
        request: Mapping[str, Any],
    ) -> AgentResult:
        identifier = request.get("identifier")
        identifiers = request.get("identifiers")

        if identifier is not None and identifiers is not None:
            return self._fail(
                context.scan_id,
                "Provide either 'identifier' or 'identifiers', not both",
            )

        if identifier is not None:
            airport = self.repository.resolve_airport(identifier)
            if airport is None:
                return self._fail(
                    context.scan_id,
                    f"Airport not found: {identifier}",
                )

            classification = classify_airport(airport)
            approved = self.repository.get_approved_alternates(
                airport["source_record_id"]
            )
            enriched = _enrich_airport(airport, classification)
            self._publish(
                "airport.resolved",
                {
                    "scan_id": context.scan_id,
                    "source_record_id": airport["source_record_id"],
                    "iata_code": airport.get("iata_code"),
                },
            )
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.SUCCESS,
                data={
                    "mode": "lookup",
                    "airport": enriched,
                    "classification": _classification_to_dict(classification),
                    "approved_alternates": approved,
                },
            )

        if not isinstance(identifiers, list) or not identifiers:
            return self._fail(
                context.scan_id,
                "Lookup mode requires 'identifier' or a non-empty 'identifiers' list",
            )

        airports: list[dict[str, Any]] = []
        approved_by_id: dict[int, list[dict[str, Any]]] = {}

        for item in identifiers:
            airport = self.repository.resolve_airport(item)
            if airport is None:
                return self._fail(
                    context.scan_id,
                    f"Airport not found: {item}",
                )

            classification = classify_airport(airport)
            source_id = airport["source_record_id"]
            airports.append(_enrich_airport(airport, classification))
            approved_by_id[source_id] = self.repository.get_approved_alternates(
                source_id
            )
            self._publish(
                "airport.resolved",
                {
                    "scan_id": context.scan_id,
                    "source_record_id": source_id,
                    "iata_code": airport.get("iata_code"),
                },
            )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data={
                "mode": "lookup",
                "airports": airports,
                "approved_alternates_by_id": approved_by_id,
            },
        )

    def _run_nearby(
        self,
        context: AgentContext,
        request: Mapping[str, Any],
    ) -> AgentResult:
        identifier = request.get("identifier")
        if identifier is None:
            return self._fail(
                context.scan_id,
                "Nearby mode requires 'identifier'",
            )

        raw_radius = request.get("radius_km", DEFAULT_NEARBY_RADIUS_KM)
        if isinstance(raw_radius, bool) or not isinstance(raw_radius, (int, float)):
            return self._fail(
                context.scan_id,
                "radius_km must be a numeric value",
            )
        radius_km = float(raw_radius)
        if not math.isfinite(radius_km) or radius_km < 0.0:
            return self._fail(
                context.scan_id,
                "radius_km must be finite and non-negative",
            )

        scheduled_only = bool(request.get("scheduled_only", True))
        require_iata = bool(request.get("require_iata", True))

        limit = request.get("limit")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                return self._fail(
                    context.scan_id,
                    "limit must be a positive integer when provided",
                )

        raw_types = request.get("airport_types")
        airport_types: tuple[str, ...] | None = None
        if raw_types is not None:
            if not isinstance(raw_types, (list, tuple)):
                return self._fail(
                    context.scan_id,
                    "airport_types must be a list or tuple of strings",
                )
            airport_types = tuple(str(item) for item in raw_types)

        primary = self.repository.resolve_airport(identifier)
        if primary is None:
            return self._fail(
                context.scan_id,
                f"Primary airport not found: {identifier}",
            )

        primary_id = primary["source_record_id"]
        primary_lat = primary["latitude"]
        primary_lon = primary["longitude"]
        primary_classification = classify_airport(
            primary,
            require_scheduled_service=False,
            require_iata=False,
        )

        self._publish(
            "airport.resolved",
            {
                "scan_id": context.scan_id,
                "source_record_id": primary_id,
                "iata_code": primary.get("iata_code"),
            },
        )

        raw_candidates = self.repository.find_nearby_candidates(
            primary_lat,
            primary_lon,
            radius_km,
            scheduled_only=scheduled_only,
            airport_types=airport_types,
        )

        eligible_scored: list[tuple[float, int, dict[str, Any]]] = []
        excluded_scored: list[tuple[float, int, dict[str, Any]]] = []

        for candidate in raw_candidates:
            candidate_id = candidate.get("source_record_id")
            if candidate_id == primary_id:
                continue

            exact_distance = haversine_km(
                primary_lat,
                primary_lon,
                candidate["latitude"],
                candidate["longitude"],
            )
            if exact_distance > radius_km:
                continue

            classification = classify_airport(
                candidate,
                require_scheduled_service=scheduled_only,
                require_iata=require_iata,
            )
            enriched = _enrich_airport(
                candidate,
                classification,
                distance_km=exact_distance,
                candidate_status="discovered_candidate",
            )
            sort_key = (exact_distance, int(candidate_id or 0))
            if classification.search_eligible:
                eligible_scored.append((*sort_key, enriched))
            else:
                excluded_scored.append((*sort_key, enriched))

        eligible_scored.sort(key=lambda item: (item[0], item[1]))
        excluded_scored.sort(key=lambda item: (item[0], item[1]))

        candidates = [item[2] for item in eligible_scored]
        if limit is not None:
            candidates = candidates[:limit]
        excluded_candidates = [item[2] for item in excluded_scored]

        approved_alternates = self.repository.get_approved_alternates(primary_id)

        self._publish(
            "airport.nearby_discovered",
            {
                "scan_id": context.scan_id,
                "primary_source_record_id": primary_id,
                "radius_km": radius_km,
                "eligible_count": len(candidates),
                "excluded_count": len(excluded_candidates),
                "approved_alternate_count": len(approved_alternates),
            },
        )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data={
                "mode": "nearby",
                "primary_airport": _enrich_airport(primary, primary_classification),
                "radius_km": radius_km,
                "candidates": candidates,
                "excluded_candidates": excluded_candidates,
                "approved_alternates": approved_alternates,
                "summary": {
                    "eligible_count": len(candidates),
                    "excluded_count": len(excluded_candidates),
                    "approved_alternate_count": len(approved_alternates),
                },
            },
        )

    def run(self, context: AgentContext) -> AgentResult:
        request = self._extract_request(context)
        if request is None:
            return self._fail(
                context.scan_id,
                "Missing or invalid airport_request in context.data",
            )

        mode = str(request.get("mode", "lookup")).strip().lower()
        try:
            if mode == "lookup":
                return self._run_lookup(context, request)
            if mode == "nearby":
                return self._run_nearby(context, request)
            return self._fail(
                context.scan_id,
                f"Unsupported AirportAgent mode: {mode!r}",
            )
        except Exception as exc:
            return self._fail(context.scan_id, str(exc))
