import json
import math
import os
import tempfile
from pathlib import Path

from .practical import (
    PROFILES,
    LONG_BOND_LIMITS,
    build_practical_matrix,
    optimize_practical,
)


SCHEMA_VERSION = 1
MODEL_VERSION = "1.0.0"

MARKETS = {
    "TW": "TWD",
    "US": "USD",
}

PERIODS = (1, 2, 3)

LIMITATIONS = [
    "historical_estimates_not_forecasts",
    "risk_free_rate_is_research_assumption",
    "uncertainty_penalty_is_heuristic",
    "cardinality_global_optimum_not_certified",
    "current_universe_survivorship_bias_possible",
    "partial_exposure_deduplication",
    "transaction_costs_not_included",
    "cross_currency_comparison_not_supported",
    "bond_quality_allowlist_provisional",
    "missing_market_sessions_possible",
]


def validate_payload(payload):
    if payload["schema_version"] != SCHEMA_VERSION:
        raise ValueError("INVALID_SCHEMA_VERSION")

    if not payload["run_id"] or not payload["as_of"]:
        raise ValueError("MISSING_RUN_IDENTITY")

    expected = {
        (market, years, profile)
        for market in MARKETS
        for years in PERIODS
        for profile in PROFILES
    }

    seen = set()

    for item in payload["portfolios"]:
        market = item["market"]
        years = item["years"]
        profile = item["profile"]

        key = (market, years, profile)

        if key not in expected or key in seen:
            raise ValueError("INVALID_PORTFOLIO_KEY")

        seen.add(key)

        if item["currency"] != MARKETS[market]:
            raise ValueError("CURRENCY_MISMATCH")

        if item["as_of"] != payload["as_of"]:
            raise ValueError("AS_OF_MISMATCH")

        if item["status"] == "unavailable":
            if item.get("holdings"):
                raise ValueError("UNAVAILABLE_HAS_HOLDINGS")
            if not item.get("reason"):
                raise ValueError("MISSING_UNAVAILABLE_REASON")
            continue

        if item["status"] != "ready":
            raise ValueError("INVALID_STATUS")

        holdings = item["holdings"]

        if not 2 <= len(holdings) <= 8:
            raise ValueError("INVALID_POSITION_COUNT")

        ids = [h["etf_id"] for h in holdings]

        if len(ids) != len(set(ids)):
            raise ValueError("DUPLICATE_HOLDINGS")

        allocation = {
            group: 0.0
            for group in PROFILES[profile]
        }

        long_bond = 0.0

        for h in holdings:
            weight = h["weight"]
            group = h["group"]

            if not h["etf_id"].startswith(market + "-"):
                raise ValueError("MARKET_MISMATCH")

            if group not in allocation:
                raise ValueError("INVALID_GROUP")

            cap = 0.10 if group == "satellite" else 0.40

            if not math.isfinite(weight):
                raise ValueError("NONFINITE_WEIGHT")

            if not 0 < weight <= cap + 1e-7:
                raise ValueError("INVALID_WEIGHT")

            allocation[group] += weight

            if h["role"] == "long_bond":
                long_bond += weight

        if abs(sum(allocation.values()) - 1) > 1e-7:
            raise ValueError("INVALID_WEIGHT_SUM")

        for group, (lower, upper) in PROFILES[profile].items():
            weight = allocation[group]

            if not lower - 1e-7 <= weight <= upper + 1e-7:
                raise ValueError("GROUP_LIMIT_VIOLATION")

            if abs(weight - item["allocation"][group]) > 1e-7:
                raise ValueError("ALLOCATION_MISMATCH")

        if long_bond > LONG_BOND_LIMITS[profile] + 1e-7:
            raise ValueError("LONG_BOND_LIMIT_VIOLATION")

        for field in (
            "expected_return",
            "conservative_return",
            "volatility",
            "sharpe",
            "adjusted_sharpe",
            "risk_free_rate",
            "common_coverage",
        ):
            if not math.isfinite(item[field]):
                raise ValueError("NONFINITE_METRIC")

        if item["volatility"] <= 0:
            raise ValueError("INVALID_VOLATILITY")

        if not 0.90 <= item["common_coverage"] <= 1:
            raise ValueError("INVALID_COVERAGE")

        if item["conservative_return"] > item["expected_return"] + 1e-9:
            raise ValueError("INVALID_CONSERVATIVE_RETURN")

        expected_sharpe = (
            item["expected_return"] - item["risk_free_rate"]
        ) / item["volatility"]

        adjusted_sharpe = (
            item["conservative_return"] - item["risk_free_rate"]
        ) / item["volatility"]

        if abs(expected_sharpe - item["sharpe"]) > 1e-7:
            raise ValueError("SHARPE_MISMATCH")

        if abs(adjusted_sharpe - item["adjusted_sharpe"]) > 1e-7:
            raise ValueError("ADJUSTED_SHARPE_MISMATCH")

        method = item["optimization_method"]

        if method == "conservative_maximum_sharpe":
            if item["fallback_used"] or adjusted_sharpe <= 0:
                raise ValueError("INVALID_SHARPE_METHOD")

        elif method == "minimum_variance_fallback":
            if not item["fallback_used"]:
                raise ValueError("INVALID_FALLBACK_METHOD")

        else:
            raise ValueError("UNKNOWN_OPTIMIZATION_METHOD")

    if seen != expected:
        raise ValueError("INCOMPLETE_PORTFOLIO_GRID")

    ready = sum(
        p["status"] == "ready"
        for p in payload["portfolios"]
    )

    if payload["ready_count"] != ready:
        raise ValueError("READY_COUNT_MISMATCH")

    if payload["unavailable_count"] != len(expected) - ready:
        raise ValueError("UNAVAILABLE_COUNT_MISMATCH")

    # Reject NaN and Infinity anywhere in the document.
    json.dumps(payload, allow_nan=False)


def atomic_write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)

    temporary = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            delete=False,
        ) as handle:
            temporary = Path(handle.name)

            json.dump(
                payload,
                handle,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            )

            handle.write(chr(10))
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary, path)

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def generate(root):
    root = Path(root)

    state_path = root / "data/state/last_run.json"
    state_raw = state_path.read_bytes()
    state = json.loads(state_raw)

    as_of = state["run_date"]
    run_id = state["run_id"]

    if not isinstance(run_id, str) or not run_id:
        raise ValueError("INVALID_RUN_ID")

    portfolios = []

    for market, currency in MARKETS.items():
        for years in PERIODS:
            matrix = None
            matrix_reason = None

            try:
                matrix = build_practical_matrix(
                    root, market, as_of, years
                )
            except ValueError as exc:
                if str(exc) not in {
                    "INSUFFICIENT_ASSETS",
                    "INSUFFICIENT_COMMON_COVERAGE",
                }:
                    raise

                matrix_reason = str(exc)

            for profile in PROFILES:
                base = {
                    "market": market,
                    "currency": currency,
                    "years": years,
                    "profile": profile,
                    "as_of": as_of,
                }

                if matrix is None:
                    portfolios.append({
                        **base,
                        "status": "unavailable",
                        "reason": matrix_reason,
                        "holdings": [],
                    })
                    continue

                try:
                    result = optimize_practical(
                        matrix,
                        profile=profile,
                        max_assets=8,
                        max_weight=0.40,
                        uncertainty_penalty=1.0,
                    )

                except ValueError as exc:
                    if str(exc) not in {
                        "INFEASIBLE_PROFILE",
                        "INSUFFICIENT_WEIGHT_CAPACITY",
                    }:
                        raise

                    portfolios.append({
                        **base,
                        "status": "unavailable",
                        "reason": str(exc),
                        "holdings": [],
                    })
                    continue

                portfolios.append({
                    **base,
                    **result,
                    "status": "ready",
                })

    ready = sum(
        p["status"] == "ready"
        for p in portfolios
    )

    payload = {
        "schema_version": SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        "run_id": run_id,
        "as_of": as_of,
        "status": (
            "ready" if ready == 18
            else "partial" if ready
            else "unavailable"
        ),
        "ready_count": ready,
        "unavailable_count": 18 - ready,
        "limitations": LIMITATIONS,
        "portfolios": portfolios,
    }

    validate_payload(payload)

    if state_path.read_bytes() != state_raw:
        raise RuntimeError("RUN_STATE_CHANGED")

    output = (
        root / "data/public/portfolio"
        / "recommendations.json"
    )

    atomic_write_json(output, payload)

    return payload


if __name__ == "__main__":
    payload = generate(Path.cwd())

    print("PORTFOLIO PUBLICATION COMPLETE")
    print("RUN ID:", payload["run_id"])
    print("AS OF:", payload["as_of"])
    print("READY:", payload["ready_count"], "/ 18")
    print("UNAVAILABLE:", payload["unavailable_count"])
    print("STATUS:", payload["status"])
