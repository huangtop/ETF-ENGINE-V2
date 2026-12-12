"""Portfolio candidate eligibility checks."""

from pathlib import Path
from collections import Counter
import json

import numpy as np
import pandas as pd


EXCLUDED_STRUCTURES = {
    "leveraged", "inverse", "leveraged_inverse",
    "inverse_leveraged", "short", "single_stock",
}


def inspect_candidate(item, frame, as_of, years=1):
    """Return a rejection reason, or None if eligible."""
    if item.get("active") is not True:
        return "inactive"

    if item.get("product_status") != "active":
        return "inactive_status"

    market = item.get("listing_market")
    expected_currency = {"TW": "TWD", "US": "USD"}.get(market)

    if not expected_currency:
        return "unsupported_market"

    if item.get("currency") != expected_currency:
        return "currency_mismatch"

    tags = {
        str(row.get("code", "")).lower()
        for row in item.get("classifications", [])
        if row.get("dimension") in {
            "product_structure", "strategy"
        }
    }

    if tags & EXCLUDED_STRUCTURES:
        return "excluded_structure"

    if market == "TW" and str(
        item.get("ticker", "")
    ).endswith(("L", "R")):
        return "excluded_structure"

    if item.get("bootstrap_status") != "ready":
        return "bootstrap_not_ready"

    if frame is None or frame.empty:
        return "missing_cache"

    if not isinstance(frame.index, pd.DatetimeIndex):
        return "invalid_date_index"

    if frame.index.tz is not None:
        return "timezone_not_normalized"

    if frame.index.hasnans:
        return "invalid_dates"

    if frame.index.has_duplicates:
        return "duplicate_dates"

    if not frame.index.is_monotonic_increasing:
        return "unsorted_dates"

    if "adj_close" not in frame:
        return "missing_adjusted_price"

    if "source" not in frame:
        return "missing_source"

    end = pd.Timestamp(as_of).normalize()
    start = end - pd.DateOffset(years=years)

    if frame.index.max() > end:
        return "future_prices"

    if (end - frame.index.max()).days > 5:
        return "stale_cache"

    latest = item.get("latest_price") or {}

    try:
        public_date = pd.Timestamp(latest["date"])
    except (KeyError, ValueError, TypeError):
        return "missing_public_date"

    if pd.isna(public_date):
        return "missing_public_date"

    if frame.index.max().normalize() != public_date.normalize():
        return "cache_public_date_mismatch"

    if frame.index.min() > start:
        return "insufficient_history"

    window = frame.loc[start:end]

    if len(window) < int(230 * years):
        return "insufficient_observations"

    prices = pd.to_numeric(
        window["adj_close"], errors="coerce"
    )

    values = prices.to_numpy(dtype=float)

    if not np.isfinite(values).all():
        return "invalid_adjusted_price"

    if (values <= 0).any():
        return "nonpositive_adjusted_price"

    sources = set(
        window["source"].fillna("").astype(str).str.lower()
    )

    # Conservative first-version provenance policy.
    if sources != {"yahoo"}:
        return "unverified_adjustment_source"

    returns = prices.pct_change(fill_method=None).dropna()

    # Flag large moves for review; never silently clip them.
    if (returns.abs() > 0.30).any():
        return "large_return_requires_review"

    if returns.std() <= 1e-10:
        return "constant_price"

    gaps = window.index.to_series().diff().dt.days

    if (gaps > 14).any():
        return "large_date_gap"

    return None


def audit_universe(root, as_of, years=1):
    root = Path(root)
    public = root / "data/public/etf"
    cache = root / "data/normalized/prices"

    eligible = {"TW": [], "US": []}
    rejected = {"TW": Counter(), "US": Counter()}
    rejected_ids = {}
    errors = []

    for path in sorted(public.glob("*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            market = item.get("listing_market")

            if market not in eligible:
                errors.append((path.stem, "unsupported_market"))
                continue

            etf_id = item.get("etf_id")

            if etf_id != path.stem:
                errors.append((path.stem, "identifier_mismatch"))
                continue

            price_path = cache / f"{etf_id}.parquet"

            frame = (
                pd.read_parquet(price_path)
                if price_path.is_file()
                else None
            )

            reason = inspect_candidate(
                item, frame, as_of, years
            )

            if reason is None:
                eligible[market].append(etf_id)
            else:
                rejected[market][reason] += 1
                rejected_ids[etf_id] = reason

        except Exception as exc:
            errors.append((path.stem, repr(exc)))

    return {
        "as_of": str(as_of),
        "years": years,
        "eligible": eligible,
        "rejected": {
            key: dict(value)
            for key, value in rejected.items()
        },
        "rejected_ids": rejected_ids,
        "errors": errors,
    }
