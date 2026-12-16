import json

import numpy as np
import pandas as pd

from etf_engine.services.performance_public import (
    build_public_performance,
    performance_summary,
    validate_performance,
)


def sample():
    dates = pd.bdate_range("2023-11-01", "2026-12-11")
    close = np.linspace(100, 150, len(dates))

    frame = pd.DataFrame(
        {
            "close": close,
            "adj_close": close * np.linspace(
                0.85, 1, len(dates)
            ),
            "source": "yahoo",
        },
        index=dates,
    )

    latest = {
        "date": "2026-12-11",
        "value": 150,
    }

    return frame, latest


def test_performance_and_summary():
    frame, latest = sample()

    result = build_public_performance(
        frame, latest, {}, "US-TEST"
    )

    assert "history" not in result
    assert result["periods"]["3y"]["status"] == "ready"
    assert validate_performance(result)

    summary = performance_summary(result)

    assert "history" not in summary
    assert "history" not in result
    assert summary["periods"] == result["periods"]

    json.dumps(result, allow_nan=False)


def test_failed_prices_block_publication():
    frame, latest = sample()

    state = {
        "errors": [
            {"etf_id": "US-TEST", "stage": "prices"}
        ]
    }

    result = build_public_performance(
        frame, latest, state, "US-TEST"
    )

    assert all(
        row["reason"] == "price_update_failed"
        for row in result["periods"].values()
    )


def test_stale_cached_price_blocked():
    frame, latest = sample()

    state = {
        "metrics_degraded": {
            "US-TEST": "price_cached_fallback"
        }
    }

    result = build_public_performance(
        frame, latest, state, "US-TEST"
    )

    assert result["periods"]["1y"]["reason"] == (
        "price_quality_degraded"
    )


def test_date_mismatch_blocked():
    frame, latest = sample()
    latest["date"] = "2026-12-14"

    result = build_public_performance(
        frame, latest, {}, "US-TEST"
    )

    assert result["periods"]["1y"]["reason"] == (
        "price_date_mismatch"
    )


def test_stale_requested_date_blocked():
    frame, latest = sample()

    state = {
        "price_end_by_id": {
            "US-TEST": "2026-12-21"
        }
    }

    result = build_public_performance(
        frame, latest, state, "US-TEST"
    )

    assert result["periods"]["1y"]["reason"] == (
        "stale_or_future_price"
    )


def test_mixed_source_blocked():
    frame, latest = sample()
    frame["source"] = "twse"

    result = build_public_performance(
        frame, latest, {}, "TW-TEST"
    )

    assert "history" not in result
    assert result["periods"]["1y"]["reason"] == (
        "untrusted_or_mixed_source"
    )


def test_absolute_close_history():
    from etf_engine.services.performance_public import (
        build_close_history_1y,
    )

    frame, latest = sample()
    result = build_public_performance(
        frame, latest, {}, "US-TEST"
    )
    history = build_close_history_1y(
        frame, latest, result
    )

    assert history
    assert history[-1]["close"] == 150.0
    assert history[-1]["date"] == latest["date"]
    assert history[0]["close"] == round(
        float(frame.loc[history[0]["date"], "close"]), 8
    )
    assert history[0]["date"] >= "2025-12-11"
    assert "history" not in result
    json.dumps(history, allow_nan=False)


def test_close_history_blocks_invalid_performance():
    from etf_engine.services.performance_public import (
        build_close_history_1y,
    )

    frame, latest = sample()
    result = build_public_performance(
        frame,
        latest,
        {"errors": [
            {"etf_id": "US-TEST", "stage": "prices"}
        ]},
        "US-TEST",
    )

    assert build_close_history_1y(
        frame, latest, result
    ) == []
