import pytest

from app.services.route_planner import (
    AirportEndpoint,
    RouteConstraints,
    build_route_search_plan,
    estimate_route_queries,
    normalize_route_config,
    parse_route_constraints,
)


def sample_raw_route(**overrides):
    base = {
        "id": "route-1",
        "origin_code": "yyz",
        "destination_code": "del",
        "active": True,
        "cabin": "economy",
        "trip_type": "ROUND_TRIP",
        "date_start": "2027-01-01",
        "date_end": "2027-01-15",
        "min_trip_days": 7,
        "max_trip_days": 10,
        "passengers": 1,
    }
    base.update(overrides)
    return base


def test_normalize_route_config_validates_and_normalizes():
    cfg = normalize_route_config(sample_raw_route())
    assert cfg.origin_code == "YYZ"
    assert cfg.destination_code == "DEL"
    assert cfg.cabin == "ECONOMY"
    assert cfg.route_id == "route-1"

    return_alias = normalize_route_config(sample_raw_route(trip_type="RETURN"))
    assert return_alias.trip_type == "ROUND_TRIP"


def test_normalize_route_config_rejects_invalid_inputs():
    with pytest.raises(ValueError, match="origin_code"):
        normalize_route_config(sample_raw_route(origin_code="YY"))
    with pytest.raises(ValueError, match="differ"):
        normalize_route_config(sample_raw_route(destination_code="YYZ"))
    with pytest.raises(ValueError, match="date_end"):
        normalize_route_config(sample_raw_route(date_end="2026-12-31"))
    with pytest.raises(ValueError, match="Unsupported cabin"):
        normalize_route_config(sample_raw_route(cabin="CHARTER"))
    with pytest.raises(ValueError, match="trip-duration"):
        normalize_route_config(sample_raw_route(min_trip_days=15, max_trip_days=10))


def test_estimate_route_queries_supports_round_trip_and_one_way():
    rt_cfg = normalize_route_config(sample_raw_route())
    ow_cfg = normalize_route_config(sample_raw_route(trip_type="ONE_WAY"))

    assert estimate_route_queries(rt_cfg) > 0
    assert estimate_route_queries(ow_cfg) == 15


def test_build_route_search_plan_deduplicates_and_applies_region_constraints():
    route_yyz = normalize_route_config(sample_raw_route(id="r1"))
    route_ytz = normalize_route_config(
        sample_raw_route(id="r2", origin_code="YTZ", destination_code="DEL")
    )

    yyz = AirportEndpoint("YYZ", "primary", "CA", "NA", 0.0)
    ytz = AirportEndpoint("YTZ", "approved_alternate", "CA", "NA", 19.2)
    buf = AirportEndpoint("BUF", "approved_alternate", "US", "NA", 109.1)
    del_ep = AirportEndpoint("DEL", "primary", "IN", "AS", 0.0)

    constraints = RouteConstraints(
        allowed_origin_countries=frozenset({"CA"}),
        allowed_destination_countries=frozenset({"IN"}),
    )

    plan = build_route_search_plan(
        [route_yyz, route_ytz],
        {
            0: ([yyz, ytz, buf], [del_ep]),
            1: ([AirportEndpoint("YTZ", "primary", "CA", "NA", 0.0)], [del_ep]),
        },
        default_constraints=constraints,
    )

    # BUF (US) is excluded by allowed_origin_countries={"CA"};
    # YTZ->DEL is deduplicated across route_yyz alternate and route_ytz primary!
    pairs = [(t.origin_code, t.destination_code) for t in plan.tasks]
    assert pairs == [("YTZ", "DEL"), ("YYZ", "DEL")]
    assert plan.deduplicated_pairs_removed == 1

    ytz_task = next(t for t in plan.tasks if t.origin_code == "YTZ")
    assert ytz_task.is_primary_pair is True
    assert ytz_task.source_route_ids == ("r1", "r2")
    assert any(item.get("iata_code") == "BUF" for item in plan.excluded_items)


def test_build_route_search_plan_bounds_queries_by_priority():
    route = normalize_route_config(sample_raw_route(id="r1"))
    per_pair = estimate_route_queries(route)

    yyz = AirportEndpoint("YYZ", "primary", "CA", "NA", 0.0)
    ytz = AirportEndpoint("YTZ", "approved_alternate", "CA", "NA", 19.2)
    del_ep = AirportEndpoint("DEL", "primary", "IN", "AS", 0.0)

    constraints = parse_route_constraints({"max_total_queries": per_pair})
    plan = build_route_search_plan(
        [route],
        {0: ([yyz, ytz], [del_ep])},
        default_constraints=constraints,
    )

    assert plan.budget_exceeded is True
    assert len(plan.tasks) == 1
    assert plan.tasks[0].origin_code == "YYZ"
    assert plan.total_estimated_queries == per_pair
    assert any(item.get("reason") == "query_budget_exceeded" for item in plan.excluded_items)
