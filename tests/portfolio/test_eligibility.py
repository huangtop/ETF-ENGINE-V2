import numpy as np
import pandas as pd
import pytest

from etf_engine.portfolio.eligibility import (
    product_exclusion_reason,
)
from etf_engine.portfolio.statistics import (
    estimate_statistics,
)


@pytest.mark.parametrize("name", [
    "Direxion Daily S&P 500 Bear 1X ETF",
    "ProShares Short MSCI Emerging Markets",
    "ProShares UltraShort S&P 500",
    "Daily Nasdaq 100 Inverse ETF",
    "Daily Semiconductor Bull 3X ETF",
    "Daily Technology 2X ETF",
    "ProShares Ultra QQQ",
    "Daily Single Stock ETF",
    "Daily Nasdaq -1X ETF",
])
def test_excluded_product_names(name):
    assert product_exclusion_reason({
        "name": name,
        "listing_market": "US",
    }) is not None


@pytest.mark.parametrize("name", [
    "iShares 0-3 Month Treasury Bond ETF",
    "Vanguard Short-Term Bond ETF",
    "Short Duration Income ETF",
    "SPDR Gold Shares",
    "Vanguard Total Stock Market ETF",
    "Invesco S&P 500 Downside Hedged ETF",
    "Global X S&P 500 Risk Managed Income ETF",
])
def test_normal_product_names_preserved(name):
    assert product_exclusion_reason({
        "name": name,
        "listing_market": "US",
    }) is None


@pytest.mark.parametrize("ticker,name", [
    ("00715L", "期街口布蘭特正2"),
    ("00632R", "元大台灣50反1"),
    ("00631L", "元大台灣50正2"),
])
def test_tw_leverage_inverse(ticker, name):
    assert product_exclusion_reason({
        "ticker": ticker,
        "name": name,
        "listing_market": "TW",
    }) is not None


@pytest.mark.parametrize("ticker,name", [
    ("00865B", "國泰US短期公債"),
    ("00635U", "期元大S&P黃金"),
    ("0050", "元大台灣50"),
])
def test_tw_standard_products(ticker, name):
    assert product_exclusion_reason({
        "ticker": ticker,
        "name": name,
        "listing_market": "TW",
    }) is None


def test_classification_exclusion():
    assert product_exclusion_reason({
        "name": "Example ETF",
        "classifications": [{
            "dimension": "product_structure",
            "code": "inverse",
        }],
    }) == "excluded_structure"


@pytest.mark.parametrize("asset", [
    "US-SPDN", "US-EUM",
])
def test_confirmed_product_override(asset):
    assert product_exclusion_reason({
        "etf_id": asset,
        "name": "Incorrect Standard ETF",
    }) == "excluded_confirmed_product"


def test_missing_name_rejected():
    assert product_exclusion_reason({}) == "missing_product_name"


def test_default_returns_not_artificially_increased():
    returns = pd.DataFrame({
        "BOND": [0.0001, 0.0002, 0.0003, 0.0002],
        "EQUITY": [0.01, -0.005, 0.02, 0.01],
    })

    stats = estimate_statistics(returns)

    np.testing.assert_allclose(
        stats.expected_returns,
        returns.mean().to_numpy() * 252,
    )


def test_negative_return_not_artificially_reversed():
    returns = pd.DataFrame({
        "A": [-0.01, -0.02, 0.005, -0.01],
        "B": [0.02, 0.03, -0.005, 0.02],
    })

    stats = estimate_statistics(returns)

    assert stats.expected_returns[0] < 0
    assert stats.expected_returns[1] > 0
