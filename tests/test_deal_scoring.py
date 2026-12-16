from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.services.currency import (
    ExchangeRateQuote,
    ExchangeRateUnavailableError,
    convert_amount,
)
from app.services.deal_scoring import (
    DealThresholds,
    DealTier,
    deduplicate_evaluated_deals,
    evaluate_offer_deal,
)
from tests.test_fare_validation import amadeus_valid_fixture


def test_convert_amount_requires_timestamped_rate_and_preserves_provenance():
    obs_time = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    quote = ExchangeRateQuote(
        base_currency="CAD",
        target_currency="INR",
        rate=Decimal("62.50"),
        source="ECB_FEED",
        observed_at=obs_time,
    )

    conv = convert_amount(
        Decimal("600.00"),
        "CAD",
        "INR",
        rate_lookup=lambda b, t: quote if (b, t) == ("CAD", "INR") else None,
    )
    assert conv.original_amount == Decimal("600.00")
    assert conv.original_currency == "CAD"
    assert conv.converted_amount == Decimal("37500.00")
    assert conv.converted_currency == "INR"
    assert conv.exchange_rate_source == "ECB_FEED"
    assert conv.exchange_rate_observed_at == obs_time

    with pytest.raises(ExchangeRateUnavailableError):
        convert_amount(Decimal("600.00"), "CAD", "INR", rate_lookup=None)


def test_deal_thresholds_defaults_and_validation():
    defaults = DealThresholds()
    assert defaults.target_currency == "INR"
    assert defaults.strong_threshold == Decimal("40000")
    assert defaults.opportunity_threshold == Decimal("45000")

    with pytest.raises(ValueError):
        DealThresholds(strong_threshold=Decimal("50000"), opportunity_threshold=Decimal("40000"))


def test_evaluate_offer_deal_tiers_history_and_itinerary_ranking():
    thresholds = DealThresholds()
    history = [
        {"total_price": 52000, "currency": "INR", "cabin": "ECONOMY", "passengers": 1},
        {"total_price": 56000, "currency": "INR", "cabin": "ECONOMY", "passengers": 1},
        {"total_price": 50000, "currency": "INR", "cabin": "ECONOMY", "passengers": 1},
    ]

    strong_offer = amadeus_valid_fixture()
    strong_offer["total_price_str"] = "39450.50"
    strong_eval = evaluate_offer_deal(
        strong_offer, thresholds=thresholds, historical_rows=history
    )

    assert strong_eval["deal_tier"] == DealTier.STRONG.value
    assert strong_eval["qualified"] is True
    assert strong_eval["history_stats"]["is_new_historical_low"] is True
    assert strong_eval["history_stats"]["historical_median"] == 52000.0
    assert strong_eval["deal_score"] > 70.0

    opp_offer = amadeus_valid_fixture()
    opp_offer["total_price_str"] = "43500.00"
    opp_eval = evaluate_offer_deal(
        opp_offer, thresholds=thresholds, historical_rows=history
    )
    assert opp_eval["deal_tier"] == DealTier.OPPORTUNITY.value
    assert opp_eval["qualified"] is True

    high_offer = amadeus_valid_fixture()
    high_offer["total_price_str"] = "62000.00"
    high_eval = evaluate_offer_deal(
        high_offer, thresholds=thresholds, historical_rows=history
    )
    assert high_eval["deal_tier"] == DealTier.NOT_A_DEAL.value
    assert high_eval["qualified"] is False
    assert strong_eval["deal_score"] > opp_eval["deal_score"] > high_eval["deal_score"]


def test_evaluate_offer_deal_converts_cad_with_timestamped_quote():
    obs_time = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    quote = ExchangeRateQuote("CAD", "INR", Decimal("60.00"), "TEST_FX", obs_time)

    offer = amadeus_valid_fixture()
    offer["currency"] = "CAD"
    offer["total_price_str"] = "650.00"

    evaluated = evaluate_offer_deal(
        offer,
        thresholds=DealThresholds(),
        rate_lookup=lambda b, t: quote if (b, t) == ("CAD", "INR") else None,
    )
    assert evaluated["original_amount"] == 650.0
    assert evaluated["original_currency"] == "CAD"
    assert evaluated["converted_amount"] == 39000.0
    assert evaluated["converted_currency"] == "INR"
    assert evaluated["exchange_rate_source"] == "TEST_FX"
    assert evaluated["deal_tier"] == DealTier.STRONG.value


def test_deduplicate_evaluated_deals_keeps_highest_score():
    d1 = {"itinerary_key": "k1", "deal_score": 70.0, "converted_amount": 41000.0, "origin_code": "YYZ"}
    d2 = {"itinerary_key": "k1", "deal_score": 82.0, "converted_amount": 39000.0, "origin_code": "YYZ"}
    d3 = {"itinerary_key": "k2", "deal_score": 75.0, "converted_amount": 40500.0, "origin_code": "YTZ"}

    ranked, removed = deduplicate_evaluated_deals([d1, d2, d3])
    assert removed == 1
    assert [d["itinerary_key"] for d in ranked] == ["k1", "k2"]
    assert ranked[0]["deal_score"] == 82.0
