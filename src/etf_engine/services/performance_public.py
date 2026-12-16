"""Publication adapter for multi-period performance analytics."""

from copy import deepcopy

import numpy as np
import pandas as pd

from etf_engine.services.performance_service import (
    calculate_performance,
    PERIODS,
)


def unavailable_performance(reason, as_of=None):
    return {
        "schema_version": 1,
        "as_of": as_of,
        "periods": {
            period: {
                "status": "unavailable",
                "reason": reason,
            }
            for period in PERIODS
        },
    }


def build_public_performance(frame, latest_price, state, etf_id):
    latest_price = latest_price or {}
    as_of = latest_price.get("date")

    for error in state.get("errors", []):
        if (
            isinstance(error, dict)
            and error.get("etf_id") == etf_id
            and error.get("stage") == "prices"
        ):
            return unavailable_performance(
                "price_update_failed", as_of
            )

    degraded = state.get("metrics_degraded", {}).get(etf_id)
    reason = str(degraded or "").lower()

    if any(
        token in reason
        for token in (
            "price_cached",
            "price_failed",
            "discontinuity",
            "corporate_action",
            "untrusted",
            "split",
        )
    ):
        return unavailable_performance(
            "price_quality_degraded", as_of
        )

    if frame is None or frame.empty or not as_of:
        return unavailable_performance(
            "missing_validated_history", as_of
        )

    end = pd.Timestamp(as_of)

    if frame.index.max() != end:
        return unavailable_performance(
            "price_date_mismatch", as_of
        )

    requested = state.get("price_end_by_id", {}).get(etf_id)

    if requested:
        cutoff = pd.Timestamp(requested)
        lag = (cutoff - end).days

        if lag < 0 or lag > 5:
            return unavailable_performance(
                "stale_or_future_price", as_of
            )

    result = calculate_performance(
        frame,
        as_of=as_of,
        include_curves=False,
    )

    validate_performance(result)

    return result


def performance_summary(performance):
    result = deepcopy(performance)
    result.pop("history", None)
    return result


def validate_performance(performance):
    if performance.get("schema_version") != 1:
        raise ValueError("INVALID_PERFORMANCE_SCHEMA")

    periods = performance.get("periods", {})

    if set(periods) != set(PERIODS):
        raise ValueError("INVALID_PERFORMANCE_PERIODS")

    for period, row in periods.items():
        status = row.get("status")

        if status not in ("ready", "partial", "unavailable"):
            raise ValueError("INVALID_PERFORMANCE_STATUS")

        if status == "unavailable":
            continue

        if row["end_date"] != performance["as_of"]:
            raise ValueError("PERFORMANCE_END_DATE_MISMATCH")

        if row["start_date"] >= row["end_date"]:
            raise ValueError("INVALID_PERFORMANCE_DATE_RANGE")

        for basis in ("price", "total"):
            metrics = row.get(basis, {})

            if metrics.get("status") != "ready":
                continue

            for key in (
                "cumulative_return",
                "annualized_volatility",
                "max_drawdown",
            ):
                if not np.isfinite(metrics[key]):
                    raise ValueError("INVALID_PERFORMANCE_METRIC")

            if period != "1m" and not np.isfinite(metrics["cagr"]):
                raise ValueError("INVALID_PERFORMANCE_CAGR")

    return True


def build_close_history_1y(frame, latest_price, performance):
    if frame is None or frame.empty or "close" not in frame:
        return []

    latest_price = latest_price or {}
    as_of = latest_price.get("date")

    if not as_of or performance.get("as_of") != as_of:
        return []

    eligible = [
        row for row in performance.get("periods", {}).values()
        if row.get("price", {}).get("status") == "ready"
    ]

    if not eligible:
        return []

    end = pd.Timestamp(as_of)

    if frame.index.max() != end:
        return []

    start = max(
        end - pd.DateOffset(days=365),
        min(pd.Timestamp(row["start_date"]) for row in eligible),
    )

    series = pd.to_numeric(
        frame.loc[start:end, "close"],
        errors="coerce",
    ).sort_index()

    if (
        len(series) < 2
        or series.index.has_duplicates
        or not np.isfinite(series).all()
        or not series.gt(0).all()
        or series.index[-1] != end
    ):
        return []

    return [
        {
            "date": day.date().isoformat(),
            "close": round(float(value), 8),
        }
        for day, value in series.items()
    ]
