"""Calendar-period ETF performance analytics.

Yahoo Close is treated as split-adjusted price.
Yahoo Adjusted Close is treated as total-return proxy.
Never apply dividends or split ratios a second time.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

SCHEMA_VERSION = 1
TRADING_DAYS = 252
MAX_BOUNDARY_GAP_DAYS = 7
MAX_INTERNAL_GAP_DAYS = 14

PERIODS = {
    "1m": pd.DateOffset(months=1),
    "1y": pd.DateOffset(years=1),
    "2y": pd.DateOffset(years=2),
    "3y": pd.DateOffset(years=3),
}

MIN_OBSERVATIONS = {
    "1m": 15,
    "1y": 220,
    "2y": 440,
    "3y": 660,
}


def _date(value):
    return pd.Timestamp(value).date().isoformat()


def _unavailable(reason):
    return {
        "status": "unavailable",
        "reason": reason,
    }


def _empty_result(reason, as_of=None):
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": as_of,
        "periods": {
            key: _unavailable(reason)
            for key in PERIODS
        },
    }


def _numeric(series):
    return pd.to_numeric(series, errors="coerce").astype(float)


def _valid_prices(series):
    return bool(
        series.notna().all()
        and np.isfinite(series).all()
        and series.gt(0).all()
    )


def _has_discontinuity(series):
    ratios = series.div(series.shift(1)).dropna()
    return bool(
        ratios.le(0.55).any()
        or ratios.ge(1.8).any()
    )


def _round(value):
    value = float(value)
    return round(value, 8) if np.isfinite(value) else None


def _basis_metrics(series, annualize, elapsed_years):
    growth = float(series.iloc[-1] / series.iloc[0])
    returns = series.pct_change(fill_method=None).dropna()

    cagr = (
        (growth ** (1.0 / elapsed_years) - 1.0) * 100
        if annualize
        else None
    )

    volatility = (
        returns.std(ddof=1) * np.sqrt(TRADING_DAYS) * 100
    )

    drawdown = (
        series.div(series.cummax()).sub(1).min() * 100
    )

    return {
        "cumulative_return": _round((growth - 1) * 100),
        "cagr": _round(cagr) if cagr is not None else None,
        "annualized_volatility": _round(volatility),
        "max_drawdown": _round(drawdown),
    }


def _calculate_period(
    frame,
    period,
    end,
    include_curves,
    start_date=None,
):
    target = end - PERIODS[period]

    if start_date is None:
        candidates = frame.index[frame.index <= target]

        if len(candidates) == 0:
            return _unavailable("insufficient_history")

        start = candidates[-1]
    else:
        start = pd.Timestamp(start_date)

        if start not in frame.index:
            return _unavailable("missing_common_start_date")

    if start > target:
        return _unavailable("insufficient_history")

    if (target - start).days > MAX_BOUNDARY_GAP_DAYS:
        return _unavailable("start_date_gap")

    window = frame.loc[start:end]

    if len(window) < MIN_OBSERVATIONS[period]:
        return _unavailable("insufficient_observations")

    if window.index[-1] != end:
        return _unavailable("missing_end_date")

    gaps = window.index.to_series().diff().dropna()

    if (gaps.dt.total_seconds() > MAX_INTERNAL_GAP_DAYS * 86400).any():
        return _unavailable("internal_date_gap")

    if "source" not in window:
        return _unavailable("missing_price_source")

    sources = window["source"].astype(str).str.lower()

    if not sources.eq("yahoo").all():
        return _unavailable("untrusted_or_mixed_source")

    elapsed_years = (end - start).days / 365.2425

    if elapsed_years <= 0:
        return _unavailable("invalid_period")

    result = {
        "status": "unavailable",
        "start_date": _date(start),
        "end_date": _date(end),
        "observations": len(window),
        "elapsed_years": _round(elapsed_years),
        "price": _unavailable("missing_close"),
        "total": _unavailable("missing_adj_close"),
        "return_difference": None,
    }

    valid = {}

    for basis, column in (
        ("price", "close"),
        ("total", "adj_close"),
    ):
        if column not in window:
            continue

        series = _numeric(window[column])

        if not _valid_prices(series):
            result[basis] = _unavailable("invalid_price")
            continue

        if _has_discontinuity(series):
            result[basis] = _unavailable("price_discontinuity")
            continue

        valid[basis] = series

    # A discontinuity in either series requires review of both.
    if any(
        result[basis].get("reason") == "price_discontinuity"
        for basis in ("price", "total")
    ):
        return _unavailable("price_discontinuity")

    # Detect large unexplained changes in adjustment factors.
    # This is a conservative quality screen, not a corporate
    # action reconciliation algorithm.
    if "price" in valid and "total" in valid:
        factor = valid["total"].div(valid["price"])
        changes = factor.div(factor.shift(1)).dropna()

        if (
            not np.isfinite(changes).all()
            or changes.lt(0.80).any()
            or changes.gt(1.25).any()
        ):
            return _unavailable("adjustment_factor_discontinuity")

    for basis, series in valid.items():
        metrics = _basis_metrics(
            series,
            annualize=period != "1m",
            elapsed_years=elapsed_years,
        )

        result[basis] = {
            "status": "ready",
            **metrics,
        }

        if include_curves:
            result[basis]["curve"] = [
                {
                    "date": _date(day),
                    "value": _round(value),
                }
                for day, value in (
                    series.div(series.iloc[0]).mul(100).items()
                )
            ]

    if len(valid) == 2:
        result["status"] = "ready"

        result["return_difference"] = _round(
            result["total"]["cumulative_return"]
            - result["price"]["cumulative_return"]
        )

    elif valid:
        result["status"] = "partial"

    else:
        result["reason"] = "no_valid_return_basis"

    return result


def calculate_performance(
    frame: pd.DataFrame | None,
    *,
    as_of=None,
    include_curves=False,
    common_start_dates=None,
):
    """Calculate performance without mutating input or fetching data.

    as_of, when supplied, must be an actual observed session.
    common_start_dates optionally specifies shared period anchors
    for portfolio comparisons.
    """

    if frame is None or frame.empty:
        return _empty_result("missing_history")

    if not isinstance(frame.index, pd.DatetimeIndex):
        return _empty_result("invalid_date_index")

    if (
        frame.index.hasnans
        or frame.index.has_duplicates
        or frame.columns.has_duplicates
        or frame.index.tz is not None
        or not frame.index.equals(frame.index.normalize())
    ):
        return _empty_result("invalid_date_index")

    frame = frame.sort_index()

    end = (
        frame.index[-1]
        if as_of is None
        else pd.Timestamp(as_of)
    )

    if pd.isna(end) or end not in frame.index:
        return _empty_result("missing_end_date")

    frame = frame.loc[:end]

    common_start_dates = common_start_dates or {}

    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": _date(end),
        "periods": {
            period: _calculate_period(
                frame,
                period,
                end,
                include_curves,
                common_start_dates.get(period),
            )
            for period in PERIODS
        },
    }
