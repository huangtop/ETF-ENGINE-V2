import math

import pandas as pd


DEFAULT_MIN_DOLLAR_VOLUME = {
    "TW": 10_000_000.0,
    "US": 1_000_000.0,
}

EXPECTED_CURRENCY = {
    "TW": "TWD",
    "US": "USD",
}


def inspect_liquidity(
    item: dict,
    as_of,
    min_dollar_volume=None,
    min_observations=20,
    max_age_days=5,
) -> dict:
    market = str(
        item.get("listing_market") or ""
    ).upper()

    def reject(reason):
        return {
            "eligible": False,
            "reason": reason,
        }

    if market not in EXPECTED_CURRENCY:
        return reject("unsupported_market")

    threshold = (
        DEFAULT_MIN_DOLLAR_VOLUME[market]
        if min_dollar_volume is None
        else float(min_dollar_volume)
    )

    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("INVALID_LIQUIDITY_THRESHOLD")

    if min_observations < 1 or max_age_days < 0:
        raise ValueError("INVALID_LIQUIDITY_POLICY")

    liquidity = item.get("liquidity")

    if not isinstance(liquidity, dict):
        return reject("missing_liquidity")

    if liquidity.get("currency") != EXPECTED_CURRENCY[market]:
        return reject("liquidity_currency_mismatch")

    if liquidity.get("volume_unit") != "shares":
        return reject("unverified_volume_unit")

    try:
        end = pd.Timestamp(as_of)
        date = pd.Timestamp(liquidity.get("as_of"))

        if pd.isna(end) or pd.isna(date):
            return reject("missing_liquidity_date")

        if end.tzinfo is not None or date.tzinfo is not None:
            return reject("invalid_liquidity_timezone")

        age = (end.normalize() - date.normalize()).days

    except (ValueError, TypeError, OverflowError):
        return reject("invalid_liquidity_date")

    if age < 0:
        return reject("future_liquidity")

    if age > max_age_days:
        return reject("stale_liquidity")

    try:
        raw_amount = liquidity["average_dollar_volume_20d"]
        raw_count = liquidity["observation_count"]

        if isinstance(raw_amount, bool) or isinstance(raw_count, bool):
            return reject("invalid_liquidity_values")

        amount = float(raw_amount)
        count = float(raw_count)

    except (KeyError, ValueError, TypeError, OverflowError):
        return reject("missing_liquidity_values")

    if not math.isfinite(amount) or amount <= 0:
        return reject("invalid_dollar_volume")

    if (
        not math.isfinite(count)
        or not count.is_integer()
        or count < min_observations
    ):
        return reject("insufficient_liquidity_observations")

    if amount < threshold:
        return reject("low_dollar_volume")

    return {
        "eligible": True,
        "reason": None,
        "average_dollar_volume_20d": amount,
        "currency": EXPECTED_CURRENCY[market],
        "observation_count": int(count),
        "age_days": age,
        "threshold": threshold,
    }
