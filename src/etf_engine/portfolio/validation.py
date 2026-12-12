import numpy as np
import pandas as pd

from .statistics import estimate_statistics
from .matrix import stabilize_financial_covariance
from .practical import optimize_practical


def realized_metrics(returns, risk_free_rate=0.0):
    r = np.asarray(returns, dtype=float)

    if (
        r.ndim != 1
        or len(r) < 2
        or not np.isfinite(r).all()
        or np.any(r <= -1)
    ):
        raise ValueError("INVALID_REALIZED_RETURNS")

    wealth = np.concatenate([
        [1.0], np.cumprod(1.0 + r)
    ])

    peak = np.maximum.accumulate(wealth)

    drawdown = wealth / peak - 1.0

    annualized_return = (
        wealth[-1] ** (252 / len(r)) - 1.0
    )

    volatility = float(
        np.std(r, ddof=1) * np.sqrt(252)
    )

    sharpe = (
        (np.mean(r) * 252 - risk_free_rate)
        / volatility
        if volatility > 0 else None
    )

    return {
        "total_return": float(wealth[-1] - 1),
        "annualized_return": float(annualized_return),
        "volatility": volatility,
        "max_drawdown": float(drawdown.min()),
        "sharpe": (
            float(sharpe)
            if sharpe is not None else None
        ),
        "observations": len(r),
    }


def temporal_holdout(matrix, profile, **kwargs):
    returns = matrix["returns"]

    if not isinstance(returns.index, pd.DatetimeIndex):
        raise ValueError("INVALID_RETURN_INDEX")

    if (
        not returns.index.is_monotonic_increasing
        or returns.index.has_duplicates
    ):
        raise ValueError("INVALID_RETURN_DATES")

    end = pd.Timestamp(matrix["as_of"])
    cutoff = end - pd.DateOffset(years=1)

    train = returns.loc[returns.index <= cutoff]
    test = returns.loc[returns.index > cutoff]

    if len(train) < 400 or len(test) < 200:
        raise ValueError("INSUFFICIENT_HOLDOUT_HISTORY")

    if train.index.max() >= test.index.min():
        raise RuntimeError("TRAIN_TEST_OVERLAP")

    stats = estimate_statistics(
        train,
        covariance_shrinkage=0.20,
        return_shrinkage=0.0,
    )

    covariance, _ = stabilize_financial_covariance(
        stats.covariance
    )

    train_matrix = {
        **matrix,
        "assets": tuple(stats.assets),
        "returns": train,
        "mean": stats.expected_returns,
        "covariance": covariance,
        "observations": len(train),
    }

    result = optimize_practical(
        train_matrix,
        profile=profile,
        **kwargs,
    )

    weights = pd.Series({
        h["etf_id"]: h["weight"]
        for h in result["holdings"]
    })

    # Constant-weight daily-rebalanced gross returns.
    # Trading costs are not included.
    realized = (
        test.loc[:, weights.index]
        .mul(weights, axis=1)
        .sum(axis=1)
    )

    metrics = realized_metrics(
        realized,
        result["risk_free_rate"],
    )

    return {
        "profile": profile,
        "train_start": str(train.index.min().date()),
        "train_end": str(train.index.max().date()),
        "test_start": str(test.index.min().date()),
        "test_end": str(test.index.max().date()),
        "train_observations": len(train),
        "test_observations": len(test),
        "training_sharpe": result["sharpe"],
        "holdout_metrics": metrics,
        "holdings": result["holdings"],
        "validation_type": "conditional_temporal_holdout",
        "point_in_time_universe": False,
        "survivorship_bias_possible": True,
        "selection_lookahead_possible": True,
        "missing_market_sessions_possible": True,
        "transaction_costs_included": False,
        "rebalance_method": "daily_constant_weight",
        "production_backtest_certified": False,
    }
