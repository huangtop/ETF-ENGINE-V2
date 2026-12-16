import json

import numpy as np
import pandas as pd
import pytest

from etf_engine.services.performance_service import (
    calculate_performance,
)


@pytest.fixture
def prices():
    dates = pd.bdate_range("2023-11-01", "2026-12-11")
    n = len(dates)

    close = np.linspace(100.0, 150.0, n)
    factor = np.linspace(0.85, 1.0, n)

    return pd.DataFrame(
        {
            "close": close,
            "adj_close": close * factor,
            "source": "yahoo",
            "stock_splits": 0.0,
            "dividends": 0.0,
        },
        index=dates,
    )


@pytest.mark.parametrize("period", ["1m", "1y", "2y", "3y"])
def test_calendar_period_returns(prices, period):
    result = calculate_performance(prices)["periods"][period]

    assert result["status"] == "ready"

    window = prices.loc[
        result["start_date"]:result["end_date"]
    ]

    for basis, column in [
        ("price", "close"),
        ("total", "adj_close"),
    ]:
        expected = (
            window[column].iloc[-1]
            / window[column].iloc[0]
            - 1
        ) * 100

        assert result[basis]["cumulative_return"] == pytest.approx(
            expected, abs=1e-7
        )

    assert result["total"]["cumulative_return"] > (
        result["price"]["cumulative_return"]
    )


def test_cagr_and_monthly_no_annualization(prices):
    periods = calculate_performance(prices)["periods"]

    assert periods["1m"]["total"]["cagr"] is None

    for period in ("1y", "2y", "3y"):
        row = periods[period]

        years = (
            pd.Timestamp(row["end_date"])
            - pd.Timestamp(row["start_date"])
        ).days / 365.2425

        expected = (
            (1 + row["total"]["cumulative_return"] / 100)
            ** (1 / years)
            - 1
        ) * 100

        assert row["total"]["cagr"] == pytest.approx(
            expected, abs=1e-6
        )


def test_curves_and_drawdown(prices):
    prices.loc[prices.index[-1], ["close", "adj_close"]] *= 0.9

    result = calculate_performance(
        prices, include_curves=True
    )["periods"]["1y"]

    for basis in ("price", "total"):
        row = result[basis]
        assert row["curve"][0]["value"] == 100.0
        assert row["curve"][-1]["value"] == pytest.approx(
            100 + row["cumulative_return"], abs=1e-7
        )
        assert row["max_drawdown"] < 0
        assert row["annualized_volatility"] > 0


def test_summary_has_no_curves(prices):
    result = calculate_performance(prices)

    for row in result["periods"].values():
        assert "curve" not in row["total"]
        assert "curve" not in row["price"]


def test_insufficient_history(prices):
    result = calculate_performance(prices.iloc[-100:])

    assert result["periods"]["1m"]["status"] == "ready"

    for period in ("1y", "2y", "3y"):
        assert result["periods"][period]["status"] == "unavailable"


def test_no_double_split_adjustment(prices):
    prices.loc[prices.index[-100], "stock_splits"] = 5.0

    expected = (
        prices["close"].iloc[-1]
        / prices.loc["2025-12-11", "close"]
        - 1
    ) * 100

    result = calculate_performance(prices)["periods"]["1y"]

    assert result["price"]["cumulative_return"] == pytest.approx(
        expected, abs=1e-7
    )


def test_unadjusted_split_is_blocked(prices):
    prices.loc[
        prices.index[-10:], ["close", "adj_close"]
    ] /= 5.0

    result = calculate_performance(prices)

    for row in result["periods"].values():
        assert row["status"] == "unavailable"
        assert row["reason"] == "price_discontinuity"


def test_mixed_source_only_blocks_affected_periods(prices):
    prices.loc[prices.index[0:100], "source"] = "twse"

    result = calculate_performance(prices)["periods"]

    assert result["1y"]["status"] == "ready"
    assert result["3y"]["status"] == "unavailable"
    assert result["3y"]["reason"] == "untrusted_or_mixed_source"


@pytest.mark.parametrize("bad", [0, -1, np.nan, np.inf])
def test_invalid_adjusted_prices_do_not_fallback(prices, bad):
    prices.loc[prices.index[-1], "adj_close"] = bad

    row = calculate_performance(prices)["periods"]["1y"]

    assert row["status"] == "partial"
    assert row["price"]["status"] == "ready"
    assert row["total"]["status"] == "unavailable"
    assert row["return_difference"] is None


def test_missing_adjusted_close(prices):
    result = calculate_performance(
        prices.drop(columns=["adj_close"])
    )

    row = result["periods"]["1y"]

    assert row["status"] == "partial"
    assert row["total"]["reason"] == "missing_adj_close"


def test_adjustment_factor_jump(prices):
    prices.loc[prices.index[-5:], "adj_close"] *= 1.4

    row = calculate_performance(prices)["periods"]["1y"]

    assert row["status"] == "unavailable"
    assert row["reason"] == "adjustment_factor_discontinuity"


def test_missing_internal_dates(prices):
    prices = prices.drop(prices.index[-100:-75])

    row = calculate_performance(prices)["periods"]["1y"]

    assert row["status"] == "unavailable"
    assert row["reason"] == "internal_date_gap"


def test_duplicate_dates_rejected(prices):
    duplicate = pd.concat([prices, prices.iloc[[-1]]])

    result = calculate_performance(duplicate)

    assert result["periods"]["1y"]["reason"] == "invalid_date_index"


def test_explicit_end_date(prices):
    end = prices.index[-20]

    result = calculate_performance(prices, as_of=end)

    assert result["as_of"] == end.date().isoformat()
    assert result["periods"]["1y"]["end_date"] == result["as_of"]


def test_missing_end_date(prices):
    result = calculate_performance(
        prices, as_of="2026-12-12"
    )

    assert result["periods"]["1y"]["reason"] == "missing_end_date"


def test_common_portfolio_start_date(prices):
    result = calculate_performance(
        prices,
        common_start_dates={"1y": "2025-12-10"},
    )

    row = result["periods"]["1y"]

    assert row["status"] == "ready"
    assert row["start_date"] == "2025-12-10"


def test_missing_common_start_date(prices):
    result = calculate_performance(
        prices,
        common_start_dates={"1y": "2025-12-07"},
    )

    assert result["periods"]["1y"]["reason"] == (
        "missing_common_start_date"
    )


def test_no_mutation_and_strict_json(prices):
    original = prices.copy(deep=True)

    result = calculate_performance(
        prices, include_curves=True
    )

    pd.testing.assert_frame_equal(prices, original)

    json.dumps(result, allow_nan=False)


def test_missing_history():
    result = calculate_performance(None)

    assert result["as_of"] is None

    for row in result["periods"].values():
        assert row["status"] == "unavailable"
