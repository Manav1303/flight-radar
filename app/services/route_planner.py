from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from app.services.airport_classification import IATA_PATTERN, classify_airport
from app.services.date_planner import count_date_pairs

VALID_CABINS = frozenset({"ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"})
VALID_TRIP_TYPES = frozenset({"ROUND_TRIP", "ONE_WAY"})
_TRIP_TYPE_ALIASES = {
    "RETURN": "ROUND_TRIP",
    "ROUNDTRIP": "ROUND_TRIP",
    "ONEWAY": "ONE_WAY",
}
VALID_ALTERNATE_SOURCES = frozenset(
    {"none", "approved_only", "nearby_candidates", "approved_and_nearby"}
)


def _normalize_iata_code(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a 3-letter IATA string")
    code = value.strip().upper()
    if not IATA_PATTERN.fullmatch(code):
        raise ValueError(f"Invalid {field_name}: {value!r}")
    return code


def _normalize_code_set(
    values: Iterable[str] | None,
    *,
    expected_length: int,
    field_name: str,
) -> frozenset[str] | None:
    if values is None:
        return None
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{field_name} must be an iterable of codes, not a string")
    normalized: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise ValueError(f"{field_name} entries must be strings")
        code = raw.strip().upper()
        if len(code) != expected_length or not code.isalpha():
            raise ValueError(f"Invalid code in {field_name}: {raw!r}")
        normalized.add(code)
    return frozenset(normalized)


@dataclass(frozen=True)
class RouteConstraints:
    """Bounds and geographic/region filters applied during route expansion."""

    alternate_source: str = "approved_only"
    include_origin_alternates: bool = True
    include_destination_alternates: bool = True
    origin_radius_km: float = 150.0
    destination_radius_km: float = 150.0
    allowed_origin_countries: frozenset[str] | None = None
    allowed_destination_countries: frozenset[str] | None = None
    allowed_origin_continents: frozenset[str] | None = None
    allowed_destination_continents: frozenset[str] | None = None
    excluded_airports: frozenset[str] = frozenset()
    require_distinct_countries: bool = False
    max_alternates_per_side: int | None = None
    max_pairs_per_route: int | None = None
    max_total_queries: int | None = None
    fail_on_budget_exceeded: bool = False

    def __post_init__(self) -> None:
        if self.alternate_source not in VALID_ALTERNATE_SOURCES:
            raise ValueError(
                f"Unsupported alternate_source: {self.alternate_source!r}"
            )
        for radius_name, radius_val in (
            ("origin_radius_km", self.origin_radius_km),
            ("destination_radius_km", self.destination_radius_km),
        ):
            if isinstance(radius_val, bool) or not isinstance(radius_val, (int, float)):
                raise ValueError(f"{radius_name} must be numeric")
            if radius_val < 0:
                raise ValueError(f"{radius_name} must be non-negative")

        for bound_name, bound_val in (
            ("max_alternates_per_side", self.max_alternates_per_side),
            ("max_pairs_per_route", self.max_pairs_per_route),
            ("max_total_queries", self.max_total_queries),
        ):
            if bound_val is not None:
                if isinstance(bound_val, bool) or not isinstance(bound_val, int):
                    raise ValueError(f"{bound_name} must be an integer")
                if bound_val < 1:
                    raise ValueError(f"{bound_name} must be at least 1")


def parse_route_constraints(raw: Mapping[str, Any] | None) -> RouteConstraints:
    """Validate and build a ``RouteConstraints`` instance from a mapping."""
    if raw is None:
        return RouteConstraints()
    if not isinstance(raw, Mapping):
        raise ValueError("constraints must be a mapping")

    excluded_raw = raw.get("excluded_airports")
    excluded = (
        _normalize_code_set(
            excluded_raw,
            expected_length=3,
            field_name="excluded_airports",
        )
        if excluded_raw is not None
        else frozenset()
    )

    return RouteConstraints(
        alternate_source=str(raw.get("alternate_source", "approved_only")).strip().lower(),
        include_origin_alternates=bool(raw.get("include_origin_alternates", True)),
        include_destination_alternates=bool(raw.get("include_destination_alternates", True)),
        origin_radius_km=float(raw.get("origin_radius_km", 150.0)),
        destination_radius_km=float(raw.get("destination_radius_km", 150.0)),
        allowed_origin_countries=_normalize_code_set(
            raw.get("allowed_origin_countries"),
            expected_length=2,
            field_name="allowed_origin_countries",
        ),
        allowed_destination_countries=_normalize_code_set(
            raw.get("allowed_destination_countries"),
            expected_length=2,
            field_name="allowed_destination_countries",
        ),
        allowed_origin_continents=_normalize_code_set(
            raw.get("allowed_origin_continents"),
            expected_length=2,
            field_name="allowed_origin_continents",
        ),
        allowed_destination_continents=_normalize_code_set(
            raw.get("allowed_destination_continents"),
            expected_length=2,
            field_name="allowed_destination_continents",
        ),
        excluded_airports=excluded or frozenset(),
        require_distinct_countries=bool(raw.get("require_distinct_countries", False)),
        max_alternates_per_side=raw.get("max_alternates_per_side"),
        max_pairs_per_route=raw.get("max_pairs_per_route"),
        max_total_queries=raw.get("max_total_queries"),
        fail_on_budget_exceeded=bool(raw.get("fail_on_budget_exceeded", False)),
    )


@dataclass(frozen=True)
class MonitoredRouteConfig:
    """Validated route configuration matching ``flight_routes``."""

    origin_code: str
    destination_code: str
    date_start: str
    date_end: str
    min_trip_days: int = 7
    max_trip_days: int = 30
    passengers: int = 1
    cabin: str = "ECONOMY"
    trip_type: str = "ROUND_TRIP"
    active: bool = True
    route_id: str | None = None
    constraints: RouteConstraints | None = None


def normalize_route_config(raw: Mapping[str, Any]) -> MonitoredRouteConfig:
    """Validate and normalize a route record or caller route specification."""
    if not isinstance(raw, Mapping):
        raise ValueError("Route entry must be a mapping")

    origin_code = _normalize_iata_code(raw.get("origin_code"), "origin_code")
    destination_code = _normalize_iata_code(
        raw.get("destination_code"), "destination_code"
    )
    if origin_code == destination_code:
        raise ValueError(
            f"origin_code and destination_code must differ: {origin_code}"
        )

    raw_start = raw.get("date_start")
    raw_end = raw.get("date_end")
    if not isinstance(raw_start, str) or not isinstance(raw_end, str):
        raise ValueError("date_start and date_end must be ISO date strings")

    start_date = date.fromisoformat(raw_start)
    end_date = date.fromisoformat(raw_end)
    if end_date < start_date:
        raise ValueError("date_end must not be earlier than date_start")

    min_days = raw.get("min_trip_days", 7)
    max_days = raw.get("max_trip_days", 30)
    passengers = raw.get("passengers", 1)

    for int_name, int_val in (
        ("min_trip_days", min_days),
        ("max_trip_days", max_days),
        ("passengers", passengers),
    ):
        if isinstance(int_val, bool) or not isinstance(int_val, int):
            raise ValueError(f"{int_name} must be an integer")

    if min_days < 1 or max_days < min_days:
        raise ValueError("Invalid trip-duration bounds: min_trip_days/max_trip_days")
    if passengers < 1:
        raise ValueError("passengers must be at least 1")

    cabin = str(raw.get("cabin", "ECONOMY")).strip().upper()
    if cabin not in VALID_CABINS:
        raise ValueError(f"Unsupported cabin: {cabin!r}")

    raw_trip_type = str(raw.get("trip_type", "ROUND_TRIP")).strip().upper()
    trip_type = _TRIP_TYPE_ALIASES.get(raw_trip_type, raw_trip_type)
    if trip_type not in VALID_TRIP_TYPES:
        raise ValueError(f"Unsupported trip_type: {trip_type!r}")

    raw_constraints = raw.get("constraints")
    constraints = (
        parse_route_constraints(raw_constraints)
        if raw_constraints is not None
        else None
    )

    route_id_val = raw.get("id") or raw.get("route_id")
    return MonitoredRouteConfig(
        route_id=str(route_id_val) if route_id_val is not None else None,
        origin_code=origin_code,
        destination_code=destination_code,
        active=bool(raw.get("active", True)),
        cabin=cabin,
        trip_type=trip_type,
        date_start=start_date.isoformat(),
        date_end=end_date.isoformat(),
        min_trip_days=min_days,
        max_trip_days=max_days,
        passengers=passengers,
        constraints=constraints,
    )


@dataclass(frozen=True)
class AirportEndpoint:
    """Normalized airport candidate on one side of a route pair."""

    iata_code: str
    role: str  # "primary" | "approved_alternate" | "nearby_candidate"
    country_code: str | None = None
    continent: str | None = None
    distance_km: float = 0.0


@dataclass(frozen=True)
class RoutePairTask:
    """Normalized, deduplicated search unit passed to the Fare Agent."""

    origin_code: str
    destination_code: str
    is_primary_pair: bool
    origin_role: str
    destination_role: str
    cabin: str
    trip_type: str
    date_start: str
    date_end: str
    min_trip_days: int
    max_trip_days: int
    passengers: int
    estimated_date_pairs: int
    priority: int
    alternate_distance_km: float = 0.0
    source_route_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["source_route_ids"] = list(self.source_route_ids)
        return payload


@dataclass(frozen=True)
class RouteSearchPlan:
    """Bounded, deduplicated search plan produced by route expansion."""

    tasks: list[RoutePairTask]
    total_routes_input: int
    total_unique_pairs: int
    total_estimated_queries: int
    deduplicated_pairs_removed: int
    excluded_items: list[dict[str, Any]]
    budget_exceeded: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tasks": [task.to_dict() for task in self.tasks],
            "summary": {
                "total_routes_input": self.total_routes_input,
                "total_unique_pairs": self.total_unique_pairs,
                "total_estimated_queries": self.total_estimated_queries,
                "deduplicated_pairs_removed": self.deduplicated_pairs_removed,
                "excluded_count": len(self.excluded_items),
                "budget_exceeded": self.budget_exceeded,
            },
            "excluded": list(self.excluded_items),
        }


def estimate_route_queries(route: MonitoredRouteConfig) -> int:
    """Estimate number of provider date-pair queries for one route pair."""
    if route.trip_type == "ONE_WAY":
        start = date.fromisoformat(route.date_start)
        end = date.fromisoformat(route.date_end)
        return (end - start).days + 1

    return count_date_pairs(
        {
            "origin_code": route.origin_code,
            "destination_code": route.destination_code,
            "date_start": route.date_start,
            "date_end": route.date_end,
            "min_trip_days": route.min_trip_days,
            "max_trip_days": route.max_trip_days,
            "cabin": route.cabin,
            "passengers": route.passengers,
        }
    )


def _passes_region_filter(
    endpoint: AirportEndpoint,
    allowed_countries: frozenset[str] | None,
    allowed_continents: frozenset[str] | None,
) -> str | None:
    if allowed_countries is not None:
        if not endpoint.country_code or endpoint.country_code not in allowed_countries:
            return f"country {endpoint.country_code!r} not in allowed countries"
    if allowed_continents is not None:
        if not endpoint.continent or endpoint.continent not in allowed_continents:
            return f"continent {endpoint.continent!r} not in allowed continents"
    return None


def endpoint_from_airport_record(
    airport: Mapping[str, Any],
    *,
    role: str,
    distance_km: float = 0.0,
) -> tuple[AirportEndpoint | None, str | None]:
    """Validate an airport catalog row for route expansion eligibility."""
    classification = classify_airport(
        airport,
        require_scheduled_service=True,
        require_iata=True,
    )
    if not classification.search_eligible or not classification.iata_code:
        return None, classification.ineligibility_reason or "not search eligible"

    country = airport.get("country_code")
    continent = airport.get("continent")
    return (
        AirportEndpoint(
            iata_code=classification.iata_code,
            role=role,
            country_code=str(country).strip().upper() if country else None,
            continent=str(continent).strip().upper() if continent else None,
            distance_km=float(distance_km),
        ),
        None,
    )


def _filter_side_endpoints(
    primary: AirportEndpoint,
    alternates: list[AirportEndpoint],
    *,
    side: str,
    constraints: RouteConstraints,
    excluded: list[dict[str, Any]],
) -> list[AirportEndpoint]:
    allowed_countries = (
        constraints.allowed_origin_countries
        if side == "origin"
        else constraints.allowed_destination_countries
    )
    allowed_continents = (
        constraints.allowed_origin_continents
        if side == "origin"
        else constraints.allowed_destination_continents
    )

    kept: list[AirportEndpoint] = []
    seen_iatas: set[str] = set()

    # Always evaluate primary first; primary is rejected only if it violates
    # explicit country/continent/excluded constraints.
    candidates = [primary] + sorted(
        alternates,
        key=lambda item: (
            0 if item.role == "approved_alternate" else 1,
            item.distance_km,
            item.iata_code,
        ),
    )

    alternates_kept = 0
    for endpoint in candidates:
        if endpoint.iata_code in seen_iatas:
            continue

        if endpoint.iata_code in constraints.excluded_airports:
            excluded.append(
                {
                    "side": side,
                    "iata_code": endpoint.iata_code,
                    "role": endpoint.role,
                    "reason": "airport is in excluded_airports",
                }
            )
            continue

        region_error = _passes_region_filter(
            endpoint, allowed_countries, allowed_continents
        )
        if region_error is not None:
            excluded.append(
                {
                    "side": side,
                    "iata_code": endpoint.iata_code,
                    "role": endpoint.role,
                    "reason": region_error,
                }
            )
            continue

        if endpoint.role != "primary":
            if (
                constraints.max_alternates_per_side is not None
                and alternates_kept >= constraints.max_alternates_per_side
            ):
                excluded.append(
                    {
                        "side": side,
                        "iata_code": endpoint.iata_code,
                        "role": endpoint.role,
                        "reason": "exceeded max_alternates_per_side",
                    }
                )
                continue
            alternates_kept += 1

        seen_iatas.add(endpoint.iata_code)
        kept.append(endpoint)

    return kept


def _pair_priority(origin_role: str, dest_role: str) -> int:
    if origin_role == "primary" and dest_role == "primary":
        return 1
    if origin_role == "primary" or dest_role == "primary":
        return 2
    return 3


def build_route_search_plan(
    routes: list[MonitoredRouteConfig],
    endpoints_by_route: Mapping[int, tuple[list[AirportEndpoint], list[AirportEndpoint]]],
    default_constraints: RouteConstraints | None = None,
) -> RouteSearchPlan:
    """
    Build a deterministic, deduplicated, query-bounded ``RouteSearchPlan``.

    ``endpoints_by_route`` maps route index (0..len(routes)-1) to
    ``(origin_endpoints, destination_endpoints)`` where index 0 of each list is
    typically the primary airport followed by eligible alternates.
    """
    global_constraints = default_constraints or RouteConstraints()
    dedup_map: dict[tuple[Any, ...], RoutePairTask] = {}
    excluded: list[dict[str, Any]] = []
    duplicate_removals = 0

    for idx, route in enumerate(routes):
        if not route.active:
            continue

        constraints = route.constraints or global_constraints
        raw_origins, raw_destinations = endpoints_by_route[idx]
        if not raw_origins or not raw_destinations:
            continue

        primary_origin = raw_origins[0]
        primary_dest = raw_destinations[0]

        origin_pool = _filter_side_endpoints(
            primary_origin,
            raw_origins[1:] if constraints.include_origin_alternates else [],
            side="origin",
            constraints=constraints,
            excluded=excluded,
        )
        dest_pool = _filter_side_endpoints(
            primary_dest,
            raw_destinations[1:] if constraints.include_destination_alternates else [],
            side="destination",
            constraints=constraints,
            excluded=excluded,
        )

        queries_per_pair = estimate_route_queries(route)
        route_pairs_added = 0

        candidate_pairs = [
            (origin_ep, dest_ep)
            for origin_ep in origin_pool
            for dest_ep in dest_pool
        ]
        candidate_pairs.sort(
            key=lambda pair: (
                _pair_priority(pair[0].role, pair[1].role),
                pair[0].distance_km + pair[1].distance_km,
                pair[0].iata_code,
                pair[1].iata_code,
            )
        )

        for origin_ep, dest_ep in candidate_pairs:
            if origin_ep.iata_code == dest_ep.iata_code:
                excluded.append(
                    {
                        "origin_code": origin_ep.iata_code,
                        "destination_code": dest_ep.iata_code,
                        "reason": "origin and destination cannot be identical",
                    }
                )
                continue

            if (
                constraints.require_distinct_countries
                and origin_ep.country_code
                and dest_ep.country_code
                and origin_ep.country_code == dest_ep.country_code
            ):
                excluded.append(
                    {
                        "origin_code": origin_ep.iata_code,
                        "destination_code": dest_ep.iata_code,
                        "reason": f"same country excluded ({origin_ep.country_code})",
                    }
                )
                continue

            if (
                constraints.max_pairs_per_route is not None
                and route_pairs_added >= constraints.max_pairs_per_route
            ):
                excluded.append(
                    {
                        "origin_code": origin_ep.iata_code,
                        "destination_code": dest_ep.iata_code,
                        "reason": "exceeded max_pairs_per_route",
                    }
                )
                continue

            route_pairs_added += 1
            dedup_key = (
                origin_ep.iata_code,
                dest_ep.iata_code,
                route.cabin,
                route.trip_type,
                route.date_start,
                route.date_end,
                route.min_trip_days,
                route.max_trip_days,
                route.passengers,
            )
            priority = _pair_priority(origin_ep.role, dest_ep.role)
            route_id_tuple = (route.route_id,) if route.route_id else ()

            if dedup_key in dedup_map:
                duplicate_removals += 1
                existing = dedup_map[dedup_key]
                merged_ids = tuple(
                    dict.fromkeys((*existing.source_route_ids, *route_id_tuple))
                )
                # Prefer primary status/lower priority number if two routes collide
                best_priority = min(existing.priority, priority)
                is_primary = existing.is_primary_pair or (priority == 1)
                origin_role = (
                    "primary"
                    if origin_ep.role == "primary"
                    else existing.origin_role
                )
                dest_role = (
                    "primary"
                    if dest_ep.role == "primary"
                    else existing.destination_role
                )
                pair_dist = round(
                    (0.0 if origin_role == "primary" else origin_ep.distance_km)
                    + (0.0 if dest_role == "primary" else dest_ep.distance_km),
                    2,
                )
                dedup_map[dedup_key] = RoutePairTask(
                    origin_code=existing.origin_code,
                    destination_code=existing.destination_code,
                    is_primary_pair=is_primary,
                    origin_role=origin_role,
                    destination_role=dest_role,
                    cabin=existing.cabin,
                    trip_type=existing.trip_type,
                    date_start=existing.date_start,
                    date_end=existing.date_end,
                    min_trip_days=existing.min_trip_days,
                    max_trip_days=existing.max_trip_days,
                    passengers=existing.passengers,
                    estimated_date_pairs=existing.estimated_date_pairs,
                    priority=best_priority,
                    alternate_distance_km=min(existing.alternate_distance_km, pair_dist),
                    source_route_ids=merged_ids,
                )
                continue

            dedup_map[dedup_key] = RoutePairTask(
                origin_code=origin_ep.iata_code,
                destination_code=dest_ep.iata_code,
                is_primary_pair=(priority == 1),
                origin_role=origin_ep.role,
                destination_role=dest_ep.role,
                cabin=route.cabin,
                trip_type=route.trip_type,
                date_start=route.date_start,
                date_end=route.date_end,
                min_trip_days=route.min_trip_days,
                max_trip_days=route.max_trip_days,
                passengers=route.passengers,
                estimated_date_pairs=queries_per_pair,
                priority=priority,
                alternate_distance_km=round(
                    origin_ep.distance_km + dest_ep.distance_km, 2
                ),
                source_route_ids=route_id_tuple,
            )

    ordered_tasks = sorted(
        dedup_map.values(),
        key=lambda t: (
            t.priority,
            0 if "nearby_candidate" not in (t.origin_role, t.destination_role) else 1,
            t.alternate_distance_km,
            t.origin_code,
            t.destination_code,
            t.date_start,
            t.date_end,
            t.cabin,
        ),
    )

    budget_exceeded = False
    if global_constraints.max_total_queries is not None:
        running_queries = 0
        bounded_tasks: list[RoutePairTask] = []
        for task in ordered_tasks:
            if running_queries + task.estimated_date_pairs > global_constraints.max_total_queries:
                budget_exceeded = True
                excluded.append(
                    {
                        "origin_code": task.origin_code,
                        "destination_code": task.destination_code,
                        "estimated_date_pairs": task.estimated_date_pairs,
                        "reason": "query_budget_exceeded",
                    }
                )
                continue
            running_queries += task.estimated_date_pairs
            bounded_tasks.append(task)
        ordered_tasks = bounded_tasks

    total_queries = sum(task.estimated_date_pairs for task in ordered_tasks)
    return RouteSearchPlan(
        tasks=ordered_tasks,
        total_routes_input=len(routes),
        total_unique_pairs=len(ordered_tasks),
        total_estimated_queries=total_queries,
        deduplicated_pairs_removed=duplicate_removals,
        excluded_items=excluded,
        budget_exceeded=budget_exceeded,
    )
