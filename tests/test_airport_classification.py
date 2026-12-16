from app.services.airport_classification import (
    AirportCategory,
    classify_airport,
    is_search_eligible,
)


def make_airport(**overrides):
    base = {
        "source_record_id": 1934,
        "ident": "CYYZ",
        "airport_type": "large_airport",
        "name": "Toronto Pearson International Airport",
        "scheduled_service": True,
        "iata_code": "YYZ",
        "icao_code": "CYYZ",
    }
    base.update(overrides)
    return base


def test_classifies_major_regional_and_minor_scheduled_airports():
    major = classify_airport(make_airport(airport_type="large_airport"))
    regional = classify_airport(make_airport(airport_type="medium_airport"))
    minor = classify_airport(make_airport(airport_type="small_airport"))

    assert major.category == AirportCategory.MAJOR_COMMERCIAL
    assert major.search_eligible is True
    assert regional.category == AirportCategory.REGIONAL_COMMERCIAL
    assert regional.search_eligible is True
    assert minor.category == AirportCategory.MINOR_SCHEDULED
    assert minor.search_eligible is True


def test_rejects_missing_scheduled_service_when_required():
    result = classify_airport(make_airport(scheduled_service=False))

    assert result.category == AirportCategory.NON_SCHEDULED
    assert result.search_eligible is False
    assert result.ineligibility_reason == "no scheduled commercial service"


def test_rejects_missing_or_invalid_iata_for_search_eligibility():
    missing_iata = classify_airport(make_airport(iata_code=None))
    invalid_iata = classify_airport(make_airport(iata_code="12A"))

    assert missing_iata.has_iata is False
    assert missing_iata.search_eligible is False
    assert missing_iata.ineligibility_reason == "missing valid IATA code"
    assert invalid_iata.search_eligible is False


def test_rejects_heliport_seaplane_and_closed_airports():
    for airport_type in ("heliport", "seaplane_base", "balloonport", "closed"):
        result = classify_airport(make_airport(airport_type=airport_type))
        assert result.category == AirportCategory.SPECIALTY_OR_CLOSED
        assert result.search_eligible is False
        assert airport_type in (result.ineligibility_reason or "")


def test_is_search_eligible_normalizes_lowercase_iata():
    assert is_search_eligible(make_airport(iata_code=" yyz ")) is True
