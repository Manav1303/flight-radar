from collections.abc import Mapping
from typing import Any

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.database.airport_repository import AirportRepository
from app.database.routes import RouteRepository
from app.services.airport_geo import haversine_km
from app.services.route_planner import (
    AirportEndpoint,
    MonitoredRouteConfig,
    RouteConstraints,
    build_route_search_plan,
    endpoint_from_airport_record,
    normalize_route_config,
    parse_route_constraints,
)


class RouteAgent(BaseAgent):
    """
    Converts monitored routes into a bounded, deduplicated search plan.

    Contract:
    - Name: ``route``
    - Optional ``AgentContext.data["route_request"]``:
      - ``routes``: list of route mappings (falls back to ``RouteRepository``)
      - ``constraints``: ``RouteConstraints`` mapping (defaults applied if omitted)
    - Optional upstream ``AgentContext.data["airport"]``: reuses already
      resolved airports/candidates when available before querying ``AirportRepository``.
    - Output ``AgentResult.data``: ``tasks`` (normalized ``RoutePairTask`` dicts),
      ``summary`` (counts & estimated query volume), and ``excluded`` audit list.
    - Side effects: read-only database queries; makes zero provider requests.
    - Events emitted (when ``event_bus`` is supplied): ``route.loaded``,
      ``route.expanded``, ``route.budget_trimmed``, and ``route.failed``.
    """

    name = "route"

    def __init__(
        self,
        route_repository: RouteRepository | None = None,
        airport_repository: AirportRepository | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self.route_repository = route_repository or RouteRepository()
        self.airport_repository = airport_repository or AirportRepository()
        self.event_bus = event_bus

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(AgentEvent(event_type, self.name, payload))

    def _fail(self, scan_id: str, message: str) -> AgentResult:
        self._publish(
            "route.failed",
            {"scan_id": scan_id, "error": message},
        )
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.FAILED,
            error=message,
        )

    def _seed_airport_cache(
        self,
        context: AgentContext,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        """Extract already-resolved airport data from upstream AirportAgent output."""
        by_iata: dict[str, dict[str, Any]] = {}
        nearby_by_iata: dict[str, list[dict[str, Any]]] = {}

        upstream = context.data.get("airport")
        if not isinstance(upstream, Mapping):
            return by_iata, nearby_by_iata

        for key in ("airport", "primary_airport"):
            record = upstream.get(key)
            if isinstance(record, Mapping) and record.get("iata_code"):
                by_iata[str(record["iata_code"]).upper()] = dict(record)

        for record in upstream.get("airports", []) or []:
            if isinstance(record, Mapping) and record.get("iata_code"):
                by_iata[str(record["iata_code"]).upper()] = dict(record)

        primary = upstream.get("primary_airport")
        if isinstance(primary, Mapping) and primary.get("iata_code"):
            primary_iata = str(primary["iata_code"]).upper()
            candidates = upstream.get("candidates")
            if isinstance(candidates, list):
                nearby_by_iata[primary_iata] = [
                    dict(item) for item in candidates if isinstance(item, Mapping)
                ]

        return by_iata, nearby_by_iata

    def _resolve_primary_airport(
        self,
        iata_code: str,
        iata_cache: dict[str, dict[str, Any]],
        id_cache: dict[int, dict[str, Any]],
    ) -> dict[str, Any]:
        if iata_code in iata_cache:
            return iata_cache[iata_code]

        record = self.airport_repository.get_by_iata(iata_code)
        if record is None:
            raise LookupError(f"Monitored airport not found in catalog: {iata_code}")

        iata_cache[iata_code] = record
        source_id = record.get("source_record_id")
        if isinstance(source_id, int):
            id_cache[source_id] = record
        return record

    def _resolve_by_source_id(
        self,
        source_record_id: int,
        id_cache: dict[int, dict[str, Any]],
    ) -> dict[str, Any] | None:
        if source_record_id in id_cache:
            return id_cache[source_record_id]

        record = self.airport_repository.get_by_source_id(source_record_id)
        if record is not None:
            id_cache[source_record_id] = record
        return record

    def _gather_side_endpoints(
        self,
        primary_iata: str,
        *,
        include_alternates: bool,
        alternate_source: str,
        radius_km: float,
        iata_cache: dict[str, dict[str, Any]],
        id_cache: dict[int, dict[str, Any]],
        nearby_cache: dict[str, list[dict[str, Any]]],
    ) -> list[AirportEndpoint]:
        primary_record = self._resolve_primary_airport(
            primary_iata, iata_cache, id_cache
        )
        primary_ep, primary_err = endpoint_from_airport_record(
            primary_record, role="primary", distance_km=0.0
        )
        if primary_ep is None:
            raise ValueError(
                f"Primary airport {primary_iata} is not search eligible: {primary_err}"
            )

        endpoints: list[AirportEndpoint] = [primary_ep]
        if not include_alternates or alternate_source == "none":
            return endpoints

        primary_id = primary_record["source_record_id"]

        if alternate_source in ("approved_only", "approved_and_nearby"):
            approved_rows = self.airport_repository.get_approved_alternates(primary_id)
            for row in approved_rows:
                alt_id = row.get("alternate_airport_id")
                if not isinstance(alt_id, int):
                    continue
                alt_record = self._resolve_by_source_id(alt_id, id_cache)
                if alt_record is None:
                    continue
                alt_ep, _ = endpoint_from_airport_record(
                    alt_record,
                    role="approved_alternate",
                    distance_km=float(row.get("distance_km") or 0.0),
                )
                if alt_ep is not None:
                    endpoints.append(alt_ep)

        if alternate_source in ("nearby_candidates", "approved_and_nearby"):
            if primary_iata in nearby_cache:
                for candidate in nearby_cache[primary_iata]:
                    dist = float(candidate.get("distance_km") or 0.0)
                    if dist <= radius_km:
                        cand_ep, _ = endpoint_from_airport_record(
                            candidate,
                            role="nearby_candidate",
                            distance_km=dist,
                        )
                        if cand_ep is not None:
                            endpoints.append(cand_ep)
            else:
                primary_lat = primary_record["latitude"]
                primary_lon = primary_record["longitude"]
                raw_nearby = self.airport_repository.find_nearby_candidates(
                    primary_lat,
                    primary_lon,
                    radius_km,
                    scheduled_only=True,
                )
                for candidate in raw_nearby:
                    if candidate.get("source_record_id") == primary_id:
                        continue
                    exact_dist = haversine_km(
                        primary_lat,
                        primary_lon,
                        candidate["latitude"],
                        candidate["longitude"],
                    )
                    if exact_dist > radius_km:
                        continue
                    cand_ep, _ = endpoint_from_airport_record(
                        candidate,
                        role="nearby_candidate",
                        distance_km=exact_dist,
                    )
                    if cand_ep is not None:
                        endpoints.append(cand_ep)

        return endpoints

    def run(self, context: AgentContext) -> AgentResult:
        raw_request = context.data.get("route_request", {})
        if raw_request is not None and not isinstance(raw_request, Mapping):
            return self._fail(
                context.scan_id,
                "route_request must be a mapping when provided",
            )
        request = raw_request or {}

        try:
            default_constraints = parse_route_constraints(request.get("constraints"))
        except ValueError as exc:
            return self._fail(context.scan_id, f"Invalid route constraints: {exc}")

        try:
            if "routes" in request:
                raw_routes = request["routes"]
                if not isinstance(raw_routes, list):
                    return self._fail(
                        context.scan_id,
                        "route_request.routes must be a list",
                    )
            else:
                raw_routes = self.route_repository.get_active_routes()

            if not raw_routes:
                return self._fail(
                    context.scan_id,
                    "No monitored routes available for expansion",
                )

            routes: list[MonitoredRouteConfig] = [
                normalize_route_config(item) for item in raw_routes
            ]
            active_routes = [route for route in routes if route.active]
            if not active_routes:
                return self._fail(
                    context.scan_id,
                    "No active monitored routes available for expansion",
                )

            self._publish(
                "route.loaded",
                {"scan_id": context.scan_id, "route_count": len(active_routes)},
            )

            iata_cache, nearby_cache = self._seed_airport_cache(context)
            id_cache: dict[int, dict[str, Any]] = {
                record["source_record_id"]: record
                for record in iata_cache.values()
                if isinstance(record.get("source_record_id"), int)
            }

            endpoints_by_route: dict[
                int, tuple[list[AirportEndpoint], list[AirportEndpoint]]
            ] = {}
            for idx, route in enumerate(active_routes):
                constraints = route.constraints or default_constraints
                origins = self._gather_side_endpoints(
                    route.origin_code,
                    include_alternates=constraints.include_origin_alternates,
                    alternate_source=constraints.alternate_source,
                    radius_km=constraints.origin_radius_km,
                    iata_cache=iata_cache,
                    id_cache=id_cache,
                    nearby_cache=nearby_cache,
                )
                destinations = self._gather_side_endpoints(
                    route.destination_code,
                    include_alternates=constraints.include_destination_alternates,
                    alternate_source=constraints.alternate_source,
                    radius_km=constraints.destination_radius_km,
                    iata_cache=iata_cache,
                    id_cache=id_cache,
                    nearby_cache=nearby_cache,
                )
                endpoints_by_route[idx] = (origins, destinations)

            plan = build_route_search_plan(
                active_routes,
                endpoints_by_route,
                default_constraints=default_constraints,
            )

            if plan.budget_exceeded and default_constraints.fail_on_budget_exceeded:
                return self._fail(
                    context.scan_id,
                    f"Estimated queries exceed max_total_queries ({default_constraints.max_total_queries})",
                )

            if plan.budget_exceeded:
                self._publish(
                    "route.budget_trimmed",
                    {
                        "scan_id": context.scan_id,
                        "max_total_queries": default_constraints.max_total_queries,
                        "total_estimated_queries": plan.total_estimated_queries,
                    },
                )

            self._publish(
                "route.expanded",
                {
                    "scan_id": context.scan_id,
                    "total_routes_input": plan.total_routes_input,
                    "total_unique_pairs": plan.total_unique_pairs,
                    "total_estimated_queries": plan.total_estimated_queries,
                    "deduplicated_pairs_removed": plan.deduplicated_pairs_removed,
                },
            )

            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.SUCCESS,
                data=plan.to_dict(),
            )
        except Exception as exc:
            return self._fail(context.scan_id, str(exc))
