from copy import deepcopy

from app.services.transit_analysis import TransitPolicy, assess_itinerary_transit
from tests.test_fare_validation import amadeus_valid_fixture, duffel_valid_fixture


def test_nonstop_itinerary_scores_smooth_and_feasible():
    offer = duffel_valid_fixture()
    offer["deal_score"] = 85.0

    assessed = assess_itinerary_transit(offer)
    ta = assessed["transit_assessment"]

    assert ta["transit_feasible"] is True
    assert ta["transit_grade"] == "smooth"
    assert ta["practicality_score"] == 100.0
    assert ta["flags"] == []
    assert ta["total_layover_minutes"] == 0
    assert assessed["adjusted_deal_score"] == 88.75


def test_detects_overnight_and_carrier_change_on_amadeus_fixture():
    # amadeus_valid_fixture has LHR layover 06:15Z -> 09:00Z (165m) and AC -> AI carrier change
    offer = amadeus_valid_fixture()
    assessed = assess_itinerary_transit(offer)
    ta = assessed["transit_assessment"]

    assert ta["transit_feasible"] is True
    assert ta["outbound_layovers"][0]["layover_minutes"] == 165
    assert "carrier_change" in ta["flags"]
    assert ta["transit_airports"] == ["LHR"]

    # Shift arrival to 23:00Z and next departure to 05:30Z next day -> overnight layover (390m)
    overnight_offer = deepcopy(offer)
    overnight_offer["outbound_segments"][0]["arrival_at"] = "2027-02-10T23:00:00Z"
    overnight_offer["outbound_segments"][1]["departure_at"] = "2027-02-11T05:30:00Z"
    overnight_assessed = assess_itinerary_transit(overnight_offer)
    assert "overnight_layover" in overnight_assessed["transit_assessment"]["flags"]


def test_flags_airport_change_tight_connection_and_self_transfer():
    offer = deepcopy(amadeus_valid_fixture())
    offer["self_transfer"] = True
    # LHR arrival -> LGW departure in 55 minutes
    offer["outbound_segments"][0]["destination"] = "LHR"
    offer["outbound_segments"][1]["origin"] = "LGW"
    offer["outbound_segments"][1]["departure_at"] = "2027-02-11T07:10:00Z"

    assessed = assess_itinerary_transit(offer)
    ta = assessed["transit_assessment"]

    assert "airport_change" in ta["flags"]
    assert "tight_airport_change" in ta["flags"]
    assert "self_transfer" in ta["flags"]
    assert ta["transit_grade"] == "risky"
    assert ta["transit_airports"] == ["LHR", "LGW"]


def test_infeasible_tight_or_negative_connection_marks_infeasible():
    offer = deepcopy(amadeus_valid_fixture())
    offer["outbound_segments"][1]["departure_at"] = "2027-02-11T06:35:00Z"  # 20m layover

    assessed = assess_itinerary_transit(offer, policy=TransitPolicy(min_feasible_minutes=35))
    ta = assessed["transit_assessment"]

    assert ta["transit_feasible"] is False
    assert "infeasible_tight_connection" in ta["flags"]
    assert ta["transit_grade"] == "risky"
