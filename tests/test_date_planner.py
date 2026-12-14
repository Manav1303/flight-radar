from app.services.date_planner import (
    count_date_pairs,
    generate_date_pairs,
)


def sample_route():
    return {
        "origin_code": "YYZ",
        "destination_code": "DEL",
        "date_start": "2027-01-01",
        "date_end": "2027-01-31",
        "min_trip_days": 7,
        "max_trip_days": 30,
        "cabin": "ECONOMY",
        "passengers": 1,
    }


def test_trip_duration_is_within_limits():
    pairs = list(generate_date_pairs(sample_route()))
    assert pairs
    assert all(7 <= pair["trip_days"] <= 30 for pair in pairs)


def test_return_date_does_not_exceed_window():
    pairs = list(generate_date_pairs(sample_route()))
    assert all(pair["return_date"] <= "2027-01-31" for pair in pairs)


def test_first_valid_pair():
    pairs = list(generate_date_pairs(sample_route()))
    assert pairs[0]["departure_date"] == "2027-01-01"
    assert pairs[0]["return_date"] == "2027-01-08"


def test_count_matches_generated_pairs():
    route = sample_route()
    assert count_date_pairs(route) == len(list(generate_date_pairs(route)))
