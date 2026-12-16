import pytest

from etf_engine.portfolio.classification import (
    classify_product,
)
from etf_engine.portfolio.liquidity import (
    inspect_liquidity,
)
from etf_engine.portfolio.eligibility import (
    product_exclusion_reason,
)


@pytest.mark.parametrize("asset,role", [
    ("TW-0050", "core_equity"),
    ("TW-006208", "core_equity"),
    ("TW-00646", "core_equity"),
    ("TW-00878", "dividend_equity"),
    ("TW-00635U", "gold"),
    ("TW-00682U", "other"),
    ("TW-00719B", "short_bond"),
    ("US-VOO", "core_equity"),
    ("US-QQQ", "growth_equity"),
    ("US-SGOV", "short_bond"),
    ("US-TLT", "long_bond"),
    ("US-BND", "other_bond"),
    ("US-GLD", "gold"),
    ("US-SCHD", "dividend_equity"),
])
def test_explicit_roles(asset, role):
    assert classify_product({
        "etf_id": asset,
    })["role"] == role


@pytest.mark.parametrize("name,role", [
    ("Example Short-Term Bond ETF", "short_bond"),
    ("Example Long-Term Treasury ETF", "long_bond"),
    ("Example Total Bond ETF", "other_bond"),
    ("Example Gold Miners ETF", "sector_equity"),
    ("Example Covered Call ETF", "other"),
    ("Example Technology ETF", "sector_equity"),
    ("Example Dividend ETF", "dividend_equity"),
    ("Example Growth ETF", "growth_equity"),
    ("Example Total Stock Market ETF", "core_equity"),
    ("Unknown Strategy ETF", "unclassified"),
    ("Unknown Gold ETF", "unclassified"),
])
def test_name_classification(name, role):
    assert classify_product({
        "name": name,
    })["role"] == role


def test_broad_market_alone_not_core():
    result = classify_product({
        "name": "Unknown Strategy ETF",
        "classifications": [{
            "dimension": "strategy",
            "code": "broad_market",
        }],
    })
    assert result["role"] == "unclassified"


def test_mixed_bond_tags():
    result = classify_product({
        "name": "Example Bond ETF",
        "classifications": [
            {"dimension": "asset_class", "code": "equity"},
            {"dimension": "asset_class", "code": "fixed_income"},
        ],
    })
    assert result["role"] == "other_bond"


@pytest.mark.parametrize("code", [
    "single_stock_inverse",
    "single_stock_leveraged",
    "daily_long_2x",
    "daily_long_3x",
    "daily_inverse_1x",
    "daily_inverse_2x",
    "daily_inverse_3x",
])
def test_extended_exclusions(code):
    assert product_exclusion_reason({
        "name": "Example ETF",
        "classifications": [{
            "dimension": "strategy",
            "code": code,
        }],
    }) == "excluded_structure"


def sample(market="TW", **changes):
    liquidity = {
        "as_of": "2026-12-11",
        "average_dollar_volume_20d": (
            10_000_000 if market == "TW" else 1_000_000
        ),
        "currency": "TWD" if market == "TW" else "USD",
        "volume_unit": "shares",
        "observation_count": 20,
    }

    liquidity.update(changes)

    return {
        "listing_market": market,
        "liquidity": liquidity,
    }


@pytest.mark.parametrize("market", ["TW", "US"])
def test_liquidity_threshold(market):
    assert inspect_liquidity(
        sample(market), "2026-12-11"
    )["eligible"]


@pytest.mark.parametrize("changes,reason", [
    (
        {"average_dollar_volume_20d": 253094},
        "low_dollar_volume",
    ),
    (
        {"average_dollar_volume_20d": float("nan")},
        "invalid_dollar_volume",
    ),
    (
        {"average_dollar_volume_20d": float("inf")},
        "invalid_dollar_volume",
    ),
    (
        {"average_dollar_volume_20d": -1},
        "invalid_dollar_volume",
    ),
    (
        {"average_dollar_volume_20d": None},
        "missing_liquidity_values",
    ),
    (
        {"observation_count": 19},
        "insufficient_liquidity_observations",
    ),
    (
        {"observation_count": 20.5},
        "insufficient_liquidity_observations",
    ),
    (
        {"as_of": "2026-12-01"},
        "stale_liquidity",
    ),
    (
        {"as_of": "2026-12-12"},
        "future_liquidity",
    ),
    (
        {"as_of": None},
        "missing_liquidity_date",
    ),
    (
        {"currency": "USD"},
        "liquidity_currency_mismatch",
    ),
    (
        {"volume_unit": "lots"},
        "unverified_volume_unit",
    ),
])
def test_liquidity_rejections(changes, reason):
    result = inspect_liquidity(
        sample(**changes), "2026-12-11"
    )
    assert not result["eligible"]
    assert result["reason"] == reason


def test_missing_liquidity():
    assert inspect_liquidity(
        {"listing_market": "TW"},
        "2026-12-11",
    )["reason"] == "missing_liquidity"


def test_custom_threshold():
    assert not inspect_liquidity(
        sample(),
        "2026-12-11",
        min_dollar_volume=20_000_000,
    )["eligible"]


def test_invalid_threshold():
    with pytest.raises(ValueError):
        inspect_liquidity(
            sample(),
            "2026-12-11",
            min_dollar_volume=-1,
        )
