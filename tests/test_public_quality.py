import pytest

from etf_engine.services.public_quality import (
    build_quality,
)


def item(etf_id="US-SPY"):
    return {
        "etf_id": etf_id,
        "latest_price": {
            "date": "2026-12-03",
            "value": 100.0,
        },
        "metrics": {
            "total_return_1y": {
                "value": 10.0,
                "as_of": "2026-12-03",
            }
        },
    }


def state(**overrides):
    result = {
        "run_id": "run-test",
        "run_date": "2026-12-04",
        "metrics_refreshed_ids": [],
        "metrics_degraded": {},
        "errors": [],
        "price_end_by_id": {
            "US-SPY": "2026-12-04",
        },
    }

    result.update(overrides)
    return result


def test_refreshed_status():
    result = build_quality(
        [item()],
        state(metrics_refreshed_ids=["US-SPY"]),
    )

    row = result["entities"]["US-SPY"]

    assert row["status"] == "refreshed"
    assert row["metrics_recomputed"] is True
    assert result["counts"]["refreshed"] == 1


def test_cached_fallback_is_degraded():
    result = build_quality(
        [item()],
        state(metrics_degraded={
            "US-SPY": "price_cached_fallback",
        }),
    )

    row = result["entities"]["US-SPY"]

    assert row["status"] == "degraded"
    assert row["reason"] == "price_cached_fallback"
    assert row["metrics_recomputed"] is False


def test_benchmark_degraded_overrides_refreshed():
    result = build_quality(
        [item()],
        state(
            metrics_refreshed_ids=["US-SPY"],
            metrics_degraded={
                "US-SPY": "benchmark_unavailable",
            },
        ),
    )

    row = result["entities"]["US-SPY"]

    assert row["status"] == "degraded"
    assert row["metrics_recomputed"] is True
    assert result["counts"]["refreshed"] == 0


@pytest.mark.parametrize(
    "stage", ["prices", "metrics"]
)
def test_failed_update_status(stage):
    result = build_quality(
        [item()],
        state(errors=[{
            "etf_id": "US-SPY",
            "stage": stage,
            "error": "internal provider message",
        }]),
    )

    row = result["entities"]["US-SPY"]

    assert row["status"] == "failed"
    assert row["reason"] == stage + "_failed"
    assert "internal provider message" not in str(result)


def test_not_refreshed():
    result = build_quality([item()], state())

    assert result["entities"]["US-SPY"][
        "status"
    ] == "not_refreshed"


def test_legacy_state_is_unknown():
    result = build_quality([item()], {})

    assert result["entities"]["US-SPY"][
        "status"
    ] == "unknown"


def test_actual_dates_are_not_replaced_by_run_date():
    result = build_quality([item()], state())
    row = result["entities"]["US-SPY"]

    assert row["price_as_of"] == "2026-12-03"

    assert row["metric_as_of"] == {
        "total_return_1y": "2026-12-03",
    }

    assert row["requested_price_end"] == "2026-12-04"
    assert result["run_date"] == "2026-12-04"


def test_counts_cover_all_public_entities():
    result = build_quality(
        [item("US-SPY"), item("US-QQQ")],
        state(metrics_refreshed_ids=["US-SPY"]),
    )

    assert sum(result["counts"].values()) == 2
    assert result["counts"]["refreshed"] == 1
    assert result["counts"]["not_refreshed"] == 1


def test_missing_data_dates_are_not_invented():
    result = build_quality(
        [{"etf_id": "US-NEW"}],
        state(),
    )

    row = result["entities"]["US-NEW"]

    assert row["price_as_of"] is None
    assert row["metric_as_of"] == {}
    assert row["requested_price_end"] is None


def test_invalid_state_rejected():
    with pytest.raises(
        ValueError,
        match="INVALID_QUALITY_RUN_STATE",
    ):
        build_quality([item()], [])


import pandas as pd

from etf_engine.services.public_quality import (
    filter_public_prices,
)


@pytest.mark.parametrize(
    "value", [0, -1, float("nan"), float("inf")]
)
def test_public_rejects_invalid_adjusted_price(value):
    frame = pd.DataFrame(
        {"adj_close": [value]},
        index=pd.to_datetime(["2026-12-04"]),
    )

    assert filter_public_prices(frame).empty


def test_public_rejects_unadjusted_cache():
    frame = pd.DataFrame(
        {"close": [100.0]},
        index=pd.to_datetime(["2026-12-04"]),
    )

    assert filter_public_prices(frame).empty


def test_public_rejects_twse_unadjusted_source():
    frame = pd.DataFrame(
        {"adj_close": [100.0], "source": ["twse"]},
        index=pd.to_datetime(["2026-12-04"]),
    )

    assert filter_public_prices(frame).empty


def test_public_cutoff_preserves_original_cache():
    frame = pd.DataFrame(
        {"adj_close": [100.0, 101.0]},
        index=pd.to_datetime([
            "2026-12-03", "2026-12-04"
        ]),
    )

    original = frame.copy()

    result = filter_public_prices(
        frame, "2026-12-03"
    )

    assert len(result) == 1
    assert result.index[-1].date().isoformat() == "2026-12-03"

    pd.testing.assert_frame_equal(frame, original)


def test_public_without_calendar_keeps_valid_history():
    frame = pd.DataFrame(
        {"adj_close": [100.0, 101.0]},
        index=pd.to_datetime([
            "2026-12-03", "2026-12-04"
        ]),
    )

    pd.testing.assert_frame_equal(
        filter_public_prices(frame),
        frame,
    )
