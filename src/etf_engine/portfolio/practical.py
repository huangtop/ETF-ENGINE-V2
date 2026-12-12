import json
import re
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import linprog, minimize

from .universe import audit_universe
from .eligibility import product_exclusion_reason
from .classification import classify_product
from .liquidity import inspect_liquidity
from .statistics import (
    build_returns,
    estimate_statistics,
    portfolio_metrics,
)
from .matrix import stabilize_financial_covariance


PROFILES = {
    "defensive": {
        "core": (0.20, 0.35),
        "dividend": (0.05, 0.20),
        "bond": (0.40, 0.60),
        "gold": (0.05, 0.15),
        "satellite": (0.00, 0.10),
    },
    "balanced": {
        "core": (0.30, 0.60),
        "dividend": (0.10, 0.25),
        "bond": (0.15, 0.40),
        "gold": (0.05, 0.15),
        "satellite": (0.00, 0.15),
    },
    "growth": {
        "core": (0.45, 0.75),
        "dividend": (0.00, 0.20),
        "bond": (0.05, 0.20),
        "gold": (0.00, 0.10),
        "satellite": (0.10, 0.30),
    },
}

ROLE_GROUPS = {
    "core_equity": "core",
    "dividend_equity": "dividend",
    "short_bond": "bond",
    "long_bond": "bond",
    "other_bond": "bond",
    "gold": "gold",
    "growth_equity": "satellite",
    "sector_equity": "satellite",
}

# Provisional mappings requiring product-level verification.
ADDITIONAL_ROLES = {
    "TW-00918": "dividend_equity",
    "TW-00922": "core_equity",
    "TW-00923": "sector_equity",
    "TW-00929": "sector_equity",
    "TW-00877": "sector_equity",
    "TW-00901": "sector_equity",
    "TW-00909": "sector_equity",
    "TW-00910": "sector_equity",
    "US-SPYM": "core_equity",
    "US-SCHX": "core_equity",
    "US-EFA": "core_equity",
    "US-IEFA": "core_equity",
    "US-IEMG": "core_equity",
    "US-VWO": "core_equity",
    "US-IWM": "sector_equity",
    "US-IJH": "sector_equity",
    "US-IJR": "sector_equity",
    "US-RSP": "sector_equity",
    "US-DIA": "sector_equity",
    "US-FXI": "sector_equity",
    "US-VGT": "sector_equity",
    "US-IWD": "sector_equity",
    "US-VTV": "sector_equity",
}

# Known equivalent-index groups only.
EQUIVALENT_GROUPS = (
    {"TW-0050", "TW-006208"},
    {
        "US-SPY", "US-VOO", "US-IVV",
        "US-SPYM", "US-SCHX",
    },
    {"US-GLD", "US-IAU", "US-GLDM", "US-SGOL"},
    {"US-QQQ", "US-QQQM"},
)

# Gold products share the same allocation role,
# but futures and physical products are not assumed identical.


SAFE_BOND_IDS = {
    "TW-00719B",
    "TW-00865B",
    "TW-00859B",
    "TW-00694B",
    "TW-00679B",
    "US-SGOV",
    "US-SHY",
    "US-BIL",
    "US-SCHO",
    "US-VGSH",
    "US-IEF",
    "US-TLT",
    "US-VGLT",
    "US-BND",
    "US-AGG",
    "US-SCHZ",
    "US-VGIT",
    "US-GOVT",
    "US-LQD",
    "US-VCIT",
    "US-VCSH",
}

BOND_ROLE_OVERRIDES = {
    "TW-00859B": "short_bond",
    "US-BIL": "short_bond",
    "US-SCHO": "short_bond",
    "US-VGSH": "short_bond",
    "US-VGLT": "long_bond",
}

LONG_BOND_LIMITS = {
    "defensive": 0.15,
    "balanced": 0.15,
    "growth": 0.10,
}

# Research assumptions only.
# Not live observed risk-free rates.
DEFAULT_RISK_FREE_RATES = {
    "TW": 0.015,
    "US": 0.035,
}


def bond_quality_eligible(asset, item):
    name = str(item.get("name") or "").lower()

    if re.search(
        r"high.yield|emerging.market|"
        r"non.investment.grade|"
        r"非投資等級|高收益|新興市場|"
        r"新興債|em主權|浮動利率",
        name,
    ):
        return False

    return asset in SAFE_BOND_IDS


def build_practical_universe(root, market, as_of, years=3):
    root = Path(root)

    if market not in {"TW", "US"}:
        raise ValueError("UNSUPPORTED_MARKET")

    audit = audit_universe(
        root, as_of=as_of, years=years
    )

    if audit.get("errors"):
        raise RuntimeError(audit["errors"])

    accepted = {}
    rejected = Counter()

    for asset in sorted(audit["eligible"][market]):
        path = root / "data/public/etf" / f"{asset}.json"
        item = json.loads(path.read_text())

        if item.get("etf_id") != asset:
            raise ValueError("PUBLIC_ID_MISMATCH")

        reason = product_exclusion_reason(item)

        if reason:
            rejected[reason] += 1
            continue

        liquidity = inspect_liquidity(item, as_of)

        if not liquidity["eligible"]:
            rejected[liquidity["reason"]] += 1
            continue

        role = ADDITIONAL_ROLES.get(
            asset, classify_product(item)["role"]
        )

        role = BOND_ROLE_OVERRIDES.get(asset, role)

        group = ROLE_GROUPS.get(role)

        if group == "bond" and not bond_quality_eligible(
            asset, item
        ):
            rejected["unverified_bond_quality"] += 1
            continue

        if group is None:
            rejected["unsupported_role"] += 1
            continue

        accepted[asset] = {
            "etf_id": asset,
            "name": item.get("name"),
            "role": role,
            "group": group,
            "liquidity": liquidity[
                "average_dollar_volume_20d"
            ],
        }

    for equivalent in EQUIVALENT_GROUPS:
        members = sorted(equivalent & accepted.keys())

        if len(members) <= 1:
            continue

        keep = max(
            members,
            key=lambda a: accepted[a]["liquidity"],
        )

        for asset in members:
            if asset != keep:
                del accepted[asset]
                rejected["equivalent_index"] += 1

    return accepted, dict(rejected)


def build_practical_matrix(
    root, market, as_of, years=3
):
    root = Path(root)

    metadata, rejected = build_practical_universe(
        root, market, as_of, years
    )

    if len(metadata) < 2:
        raise ValueError("INSUFFICIENT_ASSETS")

    end = pd.Timestamp(as_of)
    start = end - pd.DateOffset(years=years)

    series = []

    for asset in sorted(metadata):
        path = (
            root / "data/normalized/prices"
            / f"{asset}.parquet"
        )

        frame = pd.read_parquet(path)

        price = frame["adj_close"].astype(float)
        price = price.loc[start:end].rename(asset)

        series.append(price)

    prices = pd.concat(
        series, axis=1, join="outer"
    ).sort_index()

    returns = build_returns(
        prices, min_observations=200 * years
    )

    coverage = len(returns) / max(len(prices) - 1, 1)

    if coverage < 0.90:
        raise ValueError("INSUFFICIENT_COMMON_COVERAGE")

    stats = estimate_statistics(
        returns,
        covariance_shrinkage=0.20,
        return_shrinkage=0.0,
    )

    covariance, stability = stabilize_financial_covariance(
        stats.covariance
    )

    return {
        "assets": tuple(stats.assets),
        "market": market,
        "as_of": str(as_of),
        "years": years,
        "metadata": metadata,
        "returns": returns,
        "mean": stats.expected_returns,
        "covariance": covariance,
        "observations": len(returns),
        "coverage": coverage,
        "rejected": rejected,
        "stability": stability,
    }


def _solve(
    mean,
    covariance,
    groups,
    profile,
    max_weight,
    risk_free_rate,
    uncertainty_penalty,
    observations,
    roles,
    force_minimum_variance=False,
):
    n = len(mean)

    if n < 2 or n * max_weight < 1 - 1e-10:
        raise ValueError("INSUFFICIENT_WEIGHT_CAPACITY")

    if not np.isfinite(mean).all():
        raise ValueError("INVALID_EXPECTED_RETURN")

    if not np.isfinite(covariance).all():
        raise ValueError("INVALID_COVARIANCE")

    np.linalg.cholesky(covariance)

    limits = PROFILES[profile]

    group_matrix = np.array([
        [float(g == key) for g in groups]
        for key in limits
    ])

    lower = np.array([
        limits[key][0] for key in limits
    ])

    upper = np.array([
        limits[key][1] for key in limits
    ])

    a_ub = np.vstack([
        group_matrix, -group_matrix
    ])

    b_ub = np.concatenate([upper, -lower])

    long_bond_row = np.array([
        float(role == "long_bond")
        for role in roles
    ])

    a_ub = np.vstack([a_ub, long_bond_row])

    b_ub = np.append(
        b_ub, LONG_BOND_LIMITS[profile]
    )

    caps = np.array([
        min(max_weight, 0.10)
        if group == "satellite"
        else max_weight
        for group in groups
    ])

    bounds = [(0, float(cap)) for cap in caps]

    feasible = linprog(
        np.zeros(n),
        A_ub=a_ub,
        b_ub=b_ub,
        A_eq=np.ones((1, n)),
        b_eq=[1.0],
        bounds=bounds,
        method="highs",
    )

    if not feasible.success:
        raise ValueError("INFEASIBLE_PROFILE")

    # Positive-excess-return Sharpe optimization.
    # The uncertainty adjustment is a conservative
    # IID-based heuristic, not a confidence guarantee.
    # Conservative asset-level mean adjustment.
    # Annualized IID standard-error approximation.
    standard_error = np.sqrt(
        np.diag(covariance) * 252 / observations
    )

    conservative_mean = (
        mean - uncertainty_penalty * standard_error
    )

    excess = conservative_mean - risk_free_rate

    def objective(w):
        variance = float(w @ covariance @ w)
        volatility = np.sqrt(max(variance, 1e-18))

        return -float(w @ excess) / volatility

    def gradient(w):
        cw = covariance @ w
        variance = max(float(w @ cw), 1e-18)
        volatility = np.sqrt(variance)
        numerator = float(w @ excess)

        return (
            -excess / volatility
            + numerator * cw / volatility**3
        )

    constraints = [
        {
            "type": "eq",
            "fun": lambda w: np.sum(w) - 1,
            "jac": lambda w: np.ones(n),
        },
        {
            "type": "ineq",
            "fun": lambda w: b_ub - a_ub @ w,
            "jac": lambda w: -a_ub,
        },
    ]

    def valid(w):
        return (
            np.isfinite(w).all()
            and abs(w.sum() - 1) <= 1e-7
            and w.min() >= -1e-8
            and np.all(w <= caps + 1e-7)
            and np.max(a_ub @ w - b_ub) <= 1e-7
        )

    # Additional feasible start maximizing excess return.
    high_return = linprog(
        -excess,
        A_ub=a_ub,
        b_ub=b_ub,
        A_eq=np.ones((1, n)),
        b_eq=[1.0],
        bounds=bounds,
        method="highs",
    )

    if not high_return.success:
        raise RuntimeError("EXCESS_RETURN_LP_FAILED")

    maximum_excess = float(high_return.x @ excess)

    use_minimum_variance = (
        force_minimum_variance
        or maximum_excess <= 1e-10
    )

    if use_minimum_variance:
        scale = float(np.median(np.diag(covariance)))
        scaled_covariance = covariance / scale

        def objective(w):
            return float(w @ scaled_covariance @ w)

        def gradient(w):
            return 2.0 * scaled_covariance @ w

    starts = [feasible.x]

    if high_return.success:
        starts.append(high_return.x)
        starts.append(
            (feasible.x + high_return.x) / 2
        )

    solutions = []

    for start in starts:
        result = minimize(
            objective,
            start,
            jac=gradient,
            method="SLSQP",
            bounds=bounds,
            constraints=constraints,
            options={
                "maxiter": 1000,
                "ftol": 1e-11,
            },
        )

        if result.success and valid(result.x):
            solutions.append(result.x)

    if not solutions:
        raise RuntimeError("OPTIMIZATION_FAILED")

    weights = min(solutions, key=objective)

    if not use_minimum_variance:
        if float(weights @ excess) <= 1e-10:
            raise RuntimeError(
                "POSITIVE_EXCESS_OPTIMIZATION_FAILED"
            )

    return weights, (
        "minimum_variance_fallback"
        if use_minimum_variance
        else "conservative_maximum_sharpe"
    )


def optimize_practical(
    matrix,
    profile="balanced",
    max_assets=8,
    max_weight=0.40,
    risk_free_rate=None,
    uncertainty_penalty=1.0,
):
    if profile not in PROFILES:
        raise ValueError("UNKNOWN_PROFILE")

    if not 2 <= max_assets <= 20:
        raise ValueError("INVALID_MAX_ASSETS")

    if not 0 < max_weight <= 1:
        raise ValueError("INVALID_MAX_WEIGHT")

    if risk_free_rate is None:
        risk_free_rate = DEFAULT_RISK_FREE_RATES[
            matrix["market"]
        ]

    if not np.isfinite(risk_free_rate):
        raise ValueError("INVALID_RISK_FREE_RATE")

    if (
        not np.isfinite(uncertainty_penalty)
        or uncertainty_penalty < 0
    ):
        raise ValueError("INVALID_UNCERTAINTY_PENALTY")

    assets = matrix["assets"]
    metadata = matrix["metadata"]
    mean = matrix["mean"]
    covariance = matrix["covariance"]
    observations = matrix["observations"]

    groups = [
        metadata[a]["group"] for a in assets
    ]

    def solve_indices(
        indices,
        force_minimum_variance=False,
    ):
        idx = np.asarray(indices, dtype=int)

        return _solve(
            mean[idx],
            covariance[np.ix_(idx, idx)],
            [groups[i] for i in idx],
            profile,
            max_weight,
            risk_free_rate,
            uncertainty_penalty,
            observations,
            [metadata[assets[i]]["role"] for i in idx],
            force_minimum_variance=force_minimum_variance,
        )

    full_indices = list(range(len(assets)))
    full_weights, optimization_method = solve_indices(
        full_indices
    )

    fallback = (
        optimization_method == "minimum_variance_fallback"
    )

    active = [
        i for i, w in enumerate(full_weights)
        if w > 1e-8
    ]

    current = full_weights[active]

    while len(active) > max_assets:
        removed = False

        for j in np.argsort(current):
            trial = [
                i for k, i in enumerate(active)
                if k != j
            ]

            try:
                trial_weights, trial_method = solve_indices(
                    trial,
                    force_minimum_variance=fallback,
                )

                if trial_method != optimization_method:
                    continue
            except (ValueError, RuntimeError):
                continue

            active = trial
            current = trial_weights
            removed = True
            break

        if not removed:
            raise RuntimeError(
                "CARDINALITY_REDUCTION_FAILED"
            )

    # Re-optimize the restricted portfolio.
    weights, final_method = solve_indices(
        active,
        force_minimum_variance=fallback,
    )

    if final_method != optimization_method:
        raise RuntimeError("OPTIMIZATION_METHOD_CHANGED")

    full = np.zeros(len(assets))
    full[active] = weights

    expected = float(full @ mean)
    volatility = float(
        np.sqrt(full @ covariance @ full)
    )

    sharpe = (
        expected - risk_free_rate
    ) / volatility

    allocation = {
        group: float(sum(
            full[i]
            for i, g in enumerate(groups)
            if g == group
        ))
        for group in PROFILES[profile]
    }

    holdings = [
        {
            **metadata[assets[i]],
            "weight": float(full[i]),
        }
        for i in range(len(assets))
        if full[i] > 1e-8
    ]

    holdings.sort(
        key=lambda x: -x["weight"]
    )

    if len(holdings) > max_assets:
        raise RuntimeError("ASSET_LIMIT_VIOLATION")

    if abs(full.sum() - 1) > 1e-7:
        raise RuntimeError("WEIGHT_SUM_VIOLATION")

    for group, (lower, upper) in PROFILES[profile].items():
        if not lower - 1e-7 <= allocation[group] <= upper + 1e-7:
            raise RuntimeError("GROUP_LIMIT_VIOLATION")

    standard_error = np.sqrt(
        np.diag(covariance) * 252 / observations
    )

    conservative_return = float(
        full @ (mean - uncertainty_penalty * standard_error)
    )

    long_bond_weight = sum(
        h["weight"] for h in holdings
        if h["role"] == "long_bond"
    )

    if long_bond_weight > LONG_BOND_LIMITS[profile] + 1e-7:
        raise RuntimeError("LONG_BOND_LIMIT_VIOLATION")

    for h in holdings:
        cap = (
            min(max_weight, 0.10)
            if h["group"] == "satellite"
            else max_weight
        )

        if h["weight"] > cap + 1e-7:
            raise RuntimeError("POSITION_LIMIT_VIOLATION")

    return {
        "profile": profile,
        "holdings": holdings,
        "allocation": allocation,
        "expected_return": expected,
        "volatility": volatility,
        "sharpe": sharpe,
        "conservative_return": conservative_return,
        "adjusted_sharpe": (
            conservative_return - risk_free_rate
        ) / volatility,
        "return_estimation_method": (
            "historical_mean_minus_asset_standard_error"
        ),
        "uncertainty_penalty": uncertainty_penalty,
        "long_bond_weight": float(long_bond_weight),
        "risk_free_rate_source": "research_assumption",
        "risk_free_rate": risk_free_rate,
        "candidate_count": len(assets),
        "observations": observations,
        "common_coverage": matrix["coverage"],
        "solver": "SLSQP",
        "optimization_method": optimization_method,
        "fallback_used": fallback,
        "fallback_reason": (
            "no_positive_conservative_excess_return"
            if fallback else None
        ),
        "cardinality_method": "iterative_feasible_removal",
        "global_cardinality_optimum_certified": False,
    }
