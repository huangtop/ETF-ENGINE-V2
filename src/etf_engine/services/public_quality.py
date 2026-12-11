"""Public update provenance without changing financial metrics."""

from collections import Counter


def build_quality(payload, state):
    if not isinstance(state, dict):
        raise ValueError("INVALID_QUALITY_RUN_STATE")

    known = (
        "metrics_refreshed_ids" in state
        and "metrics_degraded" in state
    )

    refreshed = set(
        state.get("metrics_refreshed_ids", [])
    )

    degraded = state.get("metrics_degraded", {})

    if not isinstance(degraded, dict):
        raise ValueError("INVALID_METRICS_DEGRADED")

    failures = {}

    for error in state.get("errors", []):
        if not isinstance(error, dict):
            continue

        etf_id = error.get("etf_id")
        stage = error.get("stage")

        if etf_id and stage in ("prices", "metrics"):
            failures[etf_id] = stage

    rows = {}

    for item in payload:
        etf_id = item["etf_id"]

        if etf_id in failures:
            status = "failed"
            reason = failures[etf_id] + "_failed"

        elif etf_id in degraded:
            status = "degraded"
            reason = degraded[etf_id]

        elif etf_id in refreshed:
            status = "refreshed"
            reason = None

        elif known:
            status = "not_refreshed"
            reason = "not_refreshed_in_last_run"

        else:
            status = "unknown"
            reason = "legacy_or_missing_run_state"

        latest = item.get("latest_price") or {}
        metrics = item.get("metrics") or {}

        metric_dates = {
            code: metric["as_of"]
            for code, metric in metrics.items()
            if isinstance(metric, dict)
            and isinstance(metric.get("as_of"), str)
        }

        rows[etf_id] = {
            "status": status,
            "reason": reason,
            "metrics_recomputed": etf_id in refreshed,
            "price_as_of": latest.get("date"),
            "metric_as_of": metric_dates,
            "requested_price_end": state.get(
                "price_end_by_id", {}
            ).get(etf_id),
        }

    counts = Counter(
        row["status"] for row in rows.values()
    )

    return {
        "schema_version": "1.0",
        "scope": "last_completed_engine_run",
        "run_id": state.get("run_id"),
        "run_date": state.get("run_date"),
        "counts": {
            status: counts.get(status, 0)
            for status in (
                "refreshed",
                "degraded",
                "failed",
                "not_refreshed",
                "unknown",
            )
        },
        "entities": rows,
    }


def filter_public_prices(frame, requested_end=None):
    """Return a validated publication view without changing cache."""
    import numpy as np
    import pandas as pd
    from datetime import date

    if frame.empty:
        return frame.copy()

    if not isinstance(frame.index, pd.DatetimeIndex):
        return pd.DataFrame()

    if (
        frame.index.hasnans
        or frame.index.has_duplicates
        or not frame.index.is_monotonic_increasing
        or "adj_close" not in frame
    ):
        return pd.DataFrame()

    if (
        "source" in frame
        and frame["source"].astype(str).str.lower().eq("twse").any()
    ):
        return pd.DataFrame()

    adjusted = pd.to_numeric(
        frame["adj_close"], errors="coerce"
    )

    if (
        not np.isfinite(adjusted).all()
        or not adjusted.gt(0).all()
    ):
        return pd.DataFrame()

    if requested_end is not None:
        cutoff = date.fromisoformat(requested_end)

        return frame.loc[
            frame.index.date <= cutoff
        ].copy()

    return frame.copy()


def validate_public_quality(directory):
    import json

    def read(name):
        return json.loads(
            (directory / name).read_text(encoding="utf-8")
        )

    payload = read("etfs.json")
    manifest = read("manifest.json")
    quality = read("data_quality.json")

    def require(condition, reason):
        if not condition:
            raise ValueError(
                "PUBLIC_QUALITY_MISMATCH: " + reason
            )

    rows = quality["entities"]
    ids = [item["etf_id"] for item in payload]

    require(
        len(ids) == len(set(ids)),
        "duplicate ETF IDs",
    )

    require(
        set(ids) == set(rows),
        "ETF coverage",
    )

    statuses = {
        "refreshed", "degraded", "failed",
        "not_refreshed", "unknown",
    }

    require(
        all(
            row["status"] in statuses
            for row in rows.values()
        ),
        "invalid status",
    )

    counts = Counter(
        row["status"] for row in rows.values()
    )

    expected_counts = {
        status: counts.get(status, 0)
        for status in statuses
    }

    require(
        quality["counts"] == expected_counts,
        "status counts",
    )

    require(
        quality["schema_version"] == "1.0",
        "schema version",
    )

    require(
        manifest["data_quality"] == {
            "schema_version": "1.0",
            "path": "data_quality.json",
            "run_id": quality["run_id"],
            "run_date": quality["run_date"],
            "counts": expected_counts,
        },
        "manifest metadata",
    )

    for item in payload:
        row = rows[item["etf_id"]]

        require(
            row["price_as_of"]
            == (item.get("latest_price") or {}).get("date"),
            "price date: " + item["etf_id"],
        )

        expected_dates = {
            code: metric["as_of"]
            for code, metric in (
                item.get("metrics") or {}
            ).items()
            if isinstance(metric, dict)
            and isinstance(metric.get("as_of"), str)
        }

        require(
            row["metric_as_of"] == expected_dates,
            "metric dates: " + item["etf_id"],
        )
