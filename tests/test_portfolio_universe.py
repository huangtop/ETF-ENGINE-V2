import numpy as np
import pandas as pd
import pytest

from etf_engine.portfolio.universe import inspect_candidate


@pytest.fixture
def candidate():
    dates = pd.bdate_range("2025-12-11", "2026-12-11")

    frame = pd.DataFrame({
        "adj_close": 100 * np.exp(
            np.cumsum(
                0.0003 + np.sin(np.arange(len(dates))) * 0.005
            )
        ),
        "source": "yahoo",
    }, index=dates)

    item = {
        "etf_id": "TW-0050",
        "ticker": "0050",
        "active": True,
        "product_status": "active",
        "listing_market": "TW",
        "currency": "TWD",
        "bootstrap_status": "ready",
        "latest_price": {"date": "2026-12-11"},
        "classifications": [
            {"dimension": "product_structure", "code": "standard"}
        ],
    }

    return item, frame


def test_valid_candidate(candidate):
    item, frame = candidate
    assert inspect_candidate(item, frame, "2026-12-11") is None


@pytest.mark.parametrize("code", ["leveraged", "inverse"])
def test_excluded_structure(candidate, code):
    item, frame = candidate
    item["classifications"][0]["code"] = code
    assert inspect_candidate(
        item, frame, "2026-12-11"
    ) == "excluded_structure"


def test_missing_cache(candidate):
    item, _ = candidate
    assert inspect_candidate(
        item, None, "2026-12-11"
    ) == "missing_cache"


def test_stale_cache(candidate):
    item, frame = candidate
    assert inspect_candidate(
        item, frame.iloc[:-20], "2026-12-11"
    ) == "stale_cache"


def test_cache_public_mismatch(candidate):
    item, frame = candidate
    assert inspect_candidate(
        item, frame.iloc[:-1], "2026-12-11"
    ) == "cache_public_date_mismatch"


def test_insufficient_history(candidate):
    item, frame = candidate
    assert inspect_candidate(
        item, frame.iloc[30:], "2026-12-11"
    ) == "insufficient_history"


def test_invalid_price(candidate):
    item, frame = candidate
    frame.iloc[20, 0] = np.nan
    assert inspect_candidate(
        item, frame, "2026-12-11"
    ) == "invalid_adjusted_price"


def test_large_return(candidate):
    item, frame = candidate
    frame.iloc[30, 0] *= 2
    assert inspect_candidate(
        item, frame, "2026-12-11"
    ) == "large_return_requires_review"


def test_unverified_source(candidate):
    item, frame = candidate
    frame.iloc[20, 1] = "twse"
    assert inspect_candidate(
        item, frame, "2026-12-11"
    ) == "unverified_adjustment_source"


def test_duplicate_dates(candidate):
    item, frame = candidate
    frame = pd.concat([frame, frame.iloc[-1:]])
    assert inspect_candidate(
        item, frame, "2026-12-11"
    ) == "duplicate_dates"


def test_future_prices(candidate):
    item, frame = candidate
    assert inspect_candidate(
        item, frame, "2026-12-10"
    ) == "future_prices"


def test_currency_mismatch(candidate):
    item, frame = candidate
    item["currency"] = "USD"
    assert inspect_candidate(
        item, frame, "2026-12-11"
    ) == "currency_mismatch"


def test_missing_adjusted_price(candidate):
    item, frame = candidate
    frame = frame.rename(columns={"adj_close": "close"})
    assert inspect_candidate(
        item, frame, "2026-12-11"
    ) == "missing_adjusted_price"
