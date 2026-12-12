from dataclasses import dataclass

import numpy as np
import pandas as pd


TRADING_DAYS = 252


@dataclass(frozen=True)
class PortfolioStatistics:
    assets: tuple[str, ...]
    observations: int
    expected_returns: np.ndarray
    covariance: np.ndarray


def build_returns(
    prices: pd.DataFrame,
    min_observations: int = 200,
) -> pd.DataFrame:
    if prices.empty or prices.shape[1] < 2:
        raise ValueError("INSUFFICIENT_ASSETS")

    if not isinstance(prices.index, pd.DatetimeIndex):
        raise ValueError("INVALID_DATE_INDEX")

    if (
        prices.index.has_duplicates
        or prices.index.hasnans
        or prices.columns.has_duplicates
        or not prices.index.is_monotonic_increasing
    ):
        raise ValueError("INVALID_PRICE_ALIGNMENT")

    values = prices.to_numpy(dtype=float)

    if np.isinf(values).any():
        raise ValueError("INVALID_PRICES")

    if np.any(values[np.isfinite(values)] <= 0):
        raise ValueError("NON_POSITIVE_PRICES")

    # Never forward-fill missing observations.
    returns = prices.pct_change(fill_method=None)
    returns = returns.dropna(how="any")

    if len(returns) < min_observations:
        raise ValueError("INSUFFICIENT_COMMON_HISTORY")

    if not np.isfinite(returns.to_numpy()).all():
        raise ValueError("INVALID_RETURNS")

    return returns


def estimate_statistics(
    returns: pd.DataFrame,
    covariance_shrinkage: float = 0.20,
    return_shrinkage: float = 0.0,
) -> PortfolioStatistics:
    if not 0 <= covariance_shrinkage <= 1:
        raise ValueError("INVALID_COVARIANCE_SHRINKAGE")

    if not 0 <= return_shrinkage <= 1:
        raise ValueError("INVALID_RETURN_SHRINKAGE")

    x = returns.to_numpy(dtype=float)

    if x.ndim != 2 or min(x.shape) < 2:
        raise ValueError("INSUFFICIENT_RETURN_MATRIX")

    if not np.isfinite(x).all():
        raise ValueError("INVALID_RETURN_MATRIX")

    if returns.columns.has_duplicates:
        raise ValueError("DUPLICATE_ASSETS")

    sample_mean = x.mean(axis=0) * TRADING_DAYS

    target_mean = np.median(sample_mean)

    expected = (
        (1 - return_shrinkage) * sample_mean
        + return_shrinkage * target_mean
    )

    sample_cov = np.cov(
        x,
        rowvar=False,
        ddof=1,
    ) * TRADING_DAYS

    diagonal = np.diag(np.diag(sample_cov))

    covariance = (
        (1 - covariance_shrinkage) * sample_cov
        + covariance_shrinkage * diagonal
    )

    covariance = (covariance + covariance.T) / 2

    if np.any(np.diag(covariance) <= 0):
        raise ValueError("ZERO_VARIANCE_ASSET")

    if np.linalg.eigvalsh(covariance).min() < -1e-10:
        raise ValueError("INVALID_COVARIANCE_MATRIX")

    return PortfolioStatistics(
        assets=tuple(returns.columns),
        observations=len(returns),
        expected_returns=expected,
        covariance=covariance,
    )


def portfolio_metrics(
    weights: np.ndarray,
    statistics: PortfolioStatistics,
    risk_free_rate: float = 0.0,
) -> dict[str, float]:
    w = np.asarray(weights, dtype=float)

    if w.shape != (len(statistics.assets),):
        raise ValueError("INVALID_WEIGHT_SHAPE")

    if not np.isfinite(w).all():
        raise ValueError("INVALID_WEIGHTS")

    if not np.isfinite(risk_free_rate):
        raise ValueError("INVALID_RISK_FREE_RATE")

    if np.any(w < 0):
        raise ValueError("SHORT_POSITION_NOT_ALLOWED")

    if not np.isclose(w.sum(), 1.0, atol=1e-8, rtol=0):
        raise ValueError("WEIGHTS_MUST_SUM_TO_ONE")

    expected_return = float(
        w @ statistics.expected_returns
    )

    variance = float(
        w @ statistics.covariance @ w
    )

    if not np.isfinite(variance) or variance <= 0:
        raise ValueError("INVALID_PORTFOLIO_VARIANCE")

    volatility = float(np.sqrt(variance))

    return {
        "expected_return": expected_return,
        "volatility": volatility,
        "sharpe": (
            expected_return - risk_free_rate
        ) / volatility,
    }
