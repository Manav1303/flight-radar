from copy import deepcopy

from app.services.fare_validation import validate_fare_offer, validate_fare_offers


def amadeus_valid_fixture() -> dict:
    return {
        "provider": "Amadeus",
        "provider_offer_id": "ama-offer-1",
        "origin_code": "YYZ",
        "destination_code": "DEL",
        "departure_date": "2027-02-10",
        "return_date": "2027-02-24",
        "trip_type": "ROUND_TRIP",
        "cabin": "ECONOMY",
        "passengers": 1,
        "total_price": 39450.5,
        "total_price_str": "39450.50",
        "currency": "INR",
        "outbound_stops": 1,
        "inbound_stops": 0,
        "total_stops": 1,
        "outbound_segments": [
            {
                "origin": "YYZ",
                "destination": "LHR",
                "departure_at": "2027-02-10T18:00:00Z",
                "arrival_at": "2027-02-11T06:15:00Z",
                "marketing_carrier": "AC",
                "flight_number": "854",
                "duration_minutes": 435,
            },
            {
                "origin": "LHR",
                "destination": "DEL",
                "departure_at": "2027-02-11T09:00:00Z",
                "arrival_at": "2027-02-11T22:45:00Z",
                "marketing_carrier": "AI",
                "flight_number": "162",
                "duration_minutes": 525,
            },
        ],
        "inbound_segments": [
            {
                "origin": "DEL",
                "destination": "YYZ",
                "departure_at": "2027-02-24T02:00:00Z",
                "arrival_at": "2027-02-24T12:30:00Z",
                "marketing_carrier": "AC",
                "flight_number": "43",
                "duration_minutes": 930,
            }
        ],
        "booking_url": None,
        "provider_verified": False,
        "independent_booking_verified": False,
        "observed_at": "2026-12-16T18:00:00+00:00",
    }


def duffel_valid_fixture() -> dict:
    return {
        "provider": "Duffel",
        "provider_offer_id": "off_0000999",
        "origin_code": "YYZ",
        "destination_code": "BOM",
        "departure_date": "2027-03-05",
        "return_date": "2027-03-20",
        "trip_type": "ROUND_TRIP",
        "cabin": "ECONOMY",
        "passengers": 1,
        "total_price": 43200.0,
        "total_price_str": "43200.00",
        "currency": "INR",
        "outbound_stops": 0,
        "inbound_stops": 0,
        "total_stops": 0,
        "outbound_segments": [
            {
                "origin": "YYZ",
                "destination": "BOM",
                "departure_at": "2027-03-05T20:00:00Z",
                "arrival_at": "2027-03-06T21:00:00Z",
                "marketing_carrier": "AC",
                "flight_number": "46",
            }
        ],
        "inbound_segments": [
            {
                "origin": "BOM",
                "destination": "YYZ",
                "departure_at": "2027-03-20T01:30:00Z",
                "arrival_at": "2027-03-20T11:30:00Z",
                "marketing_carrier": "AC",
                "flight_number": "47",
            }
        ],
        "booking_url": "https://example-booking.invalid/offers/off_0000999",
        "provider_verified": True,
        "independent_booking_verified": False,
        "observed_at": "2026-12-16T18:05:00Z",
    }


def test_accepts_amadeus_and_duffel_valid_fixtures():
    batch = validate_fare_offers([amadeus_valid_fixture(), duffel_valid_fixture()])

    assert batch.total_checked == 2
    assert batch.valid_count == 2
    assert batch.rejected_count == 0
    assert batch.valid_offers[0]["booking_link_present"] is False
    assert batch.valid_offers[1]["booking_link_present"] is True


def test_rejects_invalid_price_currency_and_naive_timestamp():
    bad = deepcopy(amadeus_valid_fixture())
    bad["total_price_str"] = "-100"
    bad["currency"] = "INDIAN"
    bad["observed_at"] = "2026-12-16T18:00:00"  # missing timezone

    res = validate_fare_offer(bad)
    codes = {issue.code for issue in res.issues}
    assert res.valid is False
    assert {"invalid_price", "invalid_currency", "invalid_observed_at"} <= codes


def test_rejects_missing_inbound_or_disconnected_segments():
    missing_inbound = deepcopy(amadeus_valid_fixture())
    missing_inbound["inbound_segments"] = []
    res1 = validate_fare_offer(missing_inbound)
    assert res1.valid is False
    assert any(i.code == "missing_segments" for i in res1.issues)

    disconnected = deepcopy(amadeus_valid_fixture())
    disconnected["outbound_segments"][1]["origin"] = "FRA"
    res2 = validate_fare_offer(disconnected)
    assert res2.valid is False
    assert any(i.code == "disconnected_segment" for i in res2.issues)


def test_rejects_negative_layover_and_stop_mismatch():
    bad = deepcopy(amadeus_valid_fixture())
    bad["outbound_segments"][1]["departure_at"] = "2027-02-11T05:00:00Z"  # before 06:15 arrival
    bad["total_stops"] = 0

    res = validate_fare_offer(bad)
    codes = {i.code for i in res.issues}
    assert {"negative_layover", "stop_count_mismatch"} <= codes


def test_rejects_fabricated_or_blank_booking_url_and_ungrounded_verification():
    bad_blank = deepcopy(amadeus_valid_fixture())
    bad_blank["booking_url"] = "   "
    res1 = validate_fare_offer(bad_blank)
    assert any(i.code == "invalid_booking_url" for i in res1.issues)

    bad_verified = deepcopy(amadeus_valid_fixture())
    bad_verified["independent_booking_verified"] = True
    res2 = validate_fare_offer(bad_verified)
    assert any(i.code == "ungrounded_booking_verification" for i in res2.issues)
