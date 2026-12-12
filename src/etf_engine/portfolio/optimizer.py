from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize

from .statistics import (
    PortfolioStatistics,
    portfolio_metrics,
)


@dataclass(frozen=True)
class OptimizationResult:
    strategy: str
    assets: tuple[str, ...]
    weights: np.ndarray
    metrics: dict
    diagnostics: dict


def validate_weights(
    weights: np.ndarray,
    max_weight: float,
    tolerance: float = 1e-8,
) -> None:
    w = np.asarray(weights, dtype=float)

    if w.ndim != 1 or not np.isfinite(w).all():
        raise ValueError("INVALID_OPTIMIZED_WEIGHTS")

    if abs(w.sum() - 1.0) > tolerance:
        raise ValueError("WEIGHT_SUM_VIOLATION")

    if np.min(w) < -tolerance:
        raise ValueError("NEGATIVE_WEIGHT_VIOLATION")

    if np.max(w) > max_weight + tolerance:
        raise ValueError("MAX_WEIGHT_VIOLATION")


def validate_statistics(
    stats: PortfolioStatistics,
) -> np.ndarray:
    n = len(stats.assets)

    if n < 2 or len(set(stats.assets)) != n:
        raise ValueError("INVALID_ASSETS")

    cov = np.asarray(stats.covariance, dtype=float)
    expected = np.asarray(
        stats.expected_returns, dtype=float
    )

    if cov.shape != (n, n):
        raise ValueError("INVALID_COVARIANCE_SHAPE")

    if expected.shape != (n,):
        raise ValueError("INVALID_EXPECTED_RETURNS")

    if (
        not np.isfinite(cov).all()
        or not np.isfinite(expected).all()
    ):
        raise ValueError("INVALID_STATISTICS")

    if not np.allclose(
        cov, cov.T, atol=1e-12, rtol=1e-10
    ):
        raise ValueError("ASYMMETRIC_COVARIANCE")

    cov = (cov + cov.T) / 2

    try:
        np.linalg.cholesky(cov)
    except np.linalg.LinAlgError as exc:
        raise ValueError(
            "COVARIANCE_NOT_POSITIVE_DEFINITE"
        ) from exc

    return cov


def kkt_residual(
    weights: np.ndarray,
    gradient: np.ndarray,
    max_weight: float,
    active_tolerance: float = 1e-7,
) -> float:
    w = np.asarray(weights, dtype=float)
    g = np.asarray(gradient, dtype=float)

    # Feasible transfers move weight from an asset
    # above zero to an asset below its upper bound.
    donors = w > active_tolerance
    receivers = w < max_weight - active_tolerance

    if not donors.any() or not receivers.any():
        return 0.0

    return float(max(
        0.0,
        np.max(g[donors]) - np.min(g[receivers]),
    ))


def minimum_variance(
    stats: PortfolioStatistics,
    max_weight: float = 0.40,
    risk_free_rate: float = 0.0,
) -> OptimizationResult:
    cov = validate_statistics(stats)
    n = len(stats.assets)

    if (
        not np.isfinite(max_weight)
        or not 0 < max_weight <= 1
    ):
        raise ValueError("INVALID_MAX_WEIGHT")

    if n * max_weight < 1.0 - 1e-12:
        raise ValueError("INFEASIBLE_WEIGHT_LIMIT")

    if not np.isfinite(risk_free_rate):
        raise ValueError("INVALID_RISK_FREE_RATE")

    x0 = np.full(n, 1.0 / n)

    # Scale the objective without changing the optimum.
    scale = float(np.median(np.diag(cov)))
    scaled_cov = cov / scale

    def objective(w):
        return float(w @ scaled_cov @ w)

    def gradient(w):
        return 2.0 * scaled_cov @ w

    result = minimize(
        objective,
        x0,
        jac=gradient,
        method="SLSQP",
        bounds=[(0.0, max_weight)] * n,
        constraints=[{
            "type": "eq",
            "fun": lambda w: float(w.sum() - 1.0),
            "jac": lambda w: np.ones(n),
        }],
        options={
            "maxiter": 2000,
            "ftol": 1e-12,
            "disp": False,
        },
    )

    if not result.success:
        raise RuntimeError(
            f"OPTIMIZATION_FAILED: {result.message}"
        )

    w = np.asarray(result.x, dtype=float)

    validate_weights(w, max_weight)

    # Remove only numerical boundary violations.
    w = np.clip(w, 0.0, max_weight)
    w /= w.sum()

    validate_weights(w, max_weight)

    residual = kkt_residual(
        w, gradient(w), max_weight
    )

    if residual > 1e-4:
        raise RuntimeError(
            f"KKT_VALIDATION_FAILED: {residual}"
        )

    variance = float(w @ cov @ w)
    baseline_variance = float(x0 @ cov @ x0)

    if variance > baseline_variance * (1 + 1e-8):
        raise RuntimeError(
            "WORSE_THAN_FEASIBLE_BASELINE"
        )

    metrics = portfolio_metrics(
        w,
        stats,
        risk_free_rate=risk_free_rate,
    )

    return OptimizationResult(
        strategy="minimum_variance",
        assets=stats.assets,
        weights=w,
        metrics=metrics,
        diagnostics={
            "solver": "SLSQP",
            "success": True,
            "iterations": int(result.nit),
            "kkt_residual": residual,
            "weight_sum": float(w.sum()),
            "max_weight": float(w.max()),
            "positive_weights": int(
                np.sum(w > 1e-8)
            ),
            "objective_scale": scale,
            "variance": variance,
            "baseline_variance": baseline_variance,
            "variance_reduction": float(
                1 - variance / baseline_variance
            ),
        },
    )
