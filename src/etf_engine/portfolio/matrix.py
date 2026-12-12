from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

from .statistics import (
    PortfolioStatistics,
    build_returns,
    estimate_statistics,
)
from .universe import audit_universe
from .eligibility import product_exclusion_reason
import json


@dataclass(frozen=True)
class PortfolioMatrix:
    market: str
    years: int
    as_of: str
    returns: pd.DataFrame
    statistics: PortfolioStatistics
    diagnostics: dict


def stabilize_covariance(
    covariance: np.ndarray,
    max_condition: float = 1e6,
) -> tuple[np.ndarray, dict]:
    cov = np.asarray(covariance, dtype=float)

    if (
        cov.ndim != 2
        or cov.shape[0] != cov.shape[1]
        or cov.shape[0] < 2
    ):
        raise ValueError("INVALID_COVARIANCE_SHAPE")

    if not np.isfinite(cov).all():
        raise ValueError("INVALID_COVARIANCE_VALUES")

    if not np.isfinite(max_condition) or max_condition <= 1:
        raise ValueError("INVALID_CONDITION_LIMIT")

    if not np.allclose(cov, cov.T, atol=1e-12, rtol=1e-10):
        raise ValueError("ASYMMETRIC_COVARIANCE")

    cov = (cov + cov.T) / 2

    values, vectors = np.linalg.eigh(cov)

    largest = float(values[-1])
    smallest = float(values[0])

    if largest <= 0 or smallest < -largest * 1e-10:
        raise ValueError("INVALID_COVARIANCE_SPECTRUM")

    floor = largest / max_condition

    clipped = np.maximum(values, floor)

    adjusted_count = int(np.sum(values < floor))

    if adjusted_count:
        stable = (vectors * clipped) @ vectors.T
        stable = (stable + stable.T) / 2
    else:
        stable = cov.copy()

    diagnostics = {
        "condition_before": (
            largest / smallest if smallest > 0 else None
        ),
        "condition_after": float(clipped[-1] / clipped[0]),
        "min_eigenvalue_before": smallest,
        "min_eigenvalue_after": float(clipped[0]),
        "eigenvalue_floor": floor,
        "adjusted_eigenvalues": adjusted_count,
        "relative_adjustment": float(
            np.linalg.norm(stable - cov, ord="fro")
            / np.linalg.norm(cov, ord="fro")
        ),
        "max_relative_variance_change": float(
            np.max(
                np.abs(np.diag(stable) - np.diag(cov))
                / np.maximum(np.diag(cov), 1e-15)
            )
        ),
    }

    return stable, diagnostics


def stabilize_financial_covariance(
    covariance: np.ndarray,
    max_condition: float = 1e6,
) -> tuple[np.ndarray, dict]:
    cov = np.asarray(covariance, dtype=float)

    if (
        cov.ndim != 2
        or cov.shape[0] != cov.shape[1]
        or cov.shape[0] < 2
    ):
        raise ValueError("INVALID_COVARIANCE_SHAPE")

    if not np.isfinite(cov).all():
        raise ValueError("INVALID_COVARIANCE_VALUES")

    if not np.allclose(
        cov, cov.T, atol=1e-12, rtol=1e-10
    ):
        raise ValueError("ASYMMETRIC_COVARIANCE")

    variances = np.diag(cov).copy()

    if np.any(variances <= 0):
        raise ValueError("INVALID_ASSET_VARIANCE")

    vol = np.sqrt(variances)
    scale = np.outer(vol, vol)

    correlation = cov / scale
    correlation = (correlation + correlation.T) / 2

    np.fill_diagonal(correlation, 1.0)

    stable_corr, info = stabilize_covariance(
        correlation,
        max_condition=max_condition,
    )

    if info["adjusted_eigenvalues"] == 0:
        stable = cov.copy()
        final_corr = correlation
    else:
        norm = np.sqrt(np.diag(stable_corr))

        final_corr = stable_corr / np.outer(norm, norm)

        final_corr = (final_corr + final_corr.T) / 2
        np.fill_diagonal(final_corr, 1.0)

        # Renormalization can change the condition number.
        # Apply additional identity shrinkage if necessary.
        eig = np.linalg.eigvalsh(final_corr)

        lo = float(eig[0])
        hi = float(eig[-1])

        if hi / lo > max_condition:
            excess = hi - max_condition * lo

            alpha = excess / (
                excess + max_condition - 1
            )

            alpha = min(
                1.0,
                max(0.0, alpha + 1e-12),
            )

            final_corr = (
                (1 - alpha) * final_corr
                + alpha * np.eye(len(vol))
            )

        stable = final_corr * scale
        stable = (stable + stable.T) / 2

        np.fill_diagonal(stable, variances)

    corr_eig = np.linalg.eigvalsh(final_corr)
    cov_eig = np.linalg.eigvalsh(stable)

    if corr_eig[0] <= 0 or cov_eig[0] <= 0:
        raise ValueError("UNSTABLE_FINANCIAL_COVARIANCE")

    corr_condition = float(corr_eig[-1] / corr_eig[0])

    if corr_condition > max_condition * 1.000001:
        raise ValueError("CORRELATION_CONDITION_EXCEEDED")

    variance_change = float(
        np.max(
            np.abs(np.diag(stable) - variances)
            / variances
        )
    )

    if variance_change > 1e-10:
        raise ValueError("ASSET_VARIANCE_CHANGED")

    before = np.linalg.eigvalsh(cov)

    diagnostics = {
        "stability_method": "correlation_preserving_variance",
        "condition_before": (
            float(before[-1] / before[0])
            if before[0] > 0 else None
        ),
        "condition_after": float(
            cov_eig[-1] / cov_eig[0]
        ),
        "correlation_condition_before": (
            info["condition_before"]
        ),
        "correlation_condition_after": corr_condition,
        "min_eigenvalue_before": float(before[0]),
        "min_eigenvalue_after": float(cov_eig[0]),
        "adjusted_eigenvalues": info["adjusted_eigenvalues"],
        "relative_adjustment": float(
            np.linalg.norm(stable - cov, ord="fro")
            / np.linalg.norm(cov, ord="fro")
        ),
        "max_relative_variance_change": variance_change,
        "max_absolute_correlation_change": float(
            np.max(np.abs(final_corr - correlation))
        ),
    }

    return stable, diagnostics


def build_market_matrix(
    root: Path,
    market: str,
    as_of: str,
    years: int = 1,
    min_coverage: float = 0.90,
    max_condition: float = 1e6,
) -> PortfolioMatrix:
    root = Path(root)

    if market not in {"TW", "US"}:
        raise ValueError("UNSUPPORTED_MARKET")

    if years not in {1, 2, 3}:
        raise ValueError("UNSUPPORTED_HISTORY_WINDOW")

    if not 0 < min_coverage <= 1:
        raise ValueError("INVALID_COVERAGE_THRESHOLD")

    end = pd.Timestamp(as_of)

    if pd.isna(end) or end.tzinfo is not None:
        raise ValueError("INVALID_AS_OF_DATE")

    start = end - pd.DateOffset(years=years)

    audit = audit_universe(
        root,
        as_of=str(end.date()),
        years=years,
    )

    if audit["errors"]:
        raise ValueError("UNIVERSE_AUDIT_ERRORS")

    candidates = sorted(audit["eligible"][market])

    assets = []
    product_exclusions = {}

    for asset in candidates:
        path = root / "data/public/etf" / f"{asset}.json"

        if not path.is_file():
            raise ValueError(
                f"MISSING_PRODUCT_METADATA: {asset}"
            )

        item = json.loads(path.read_text())

        if item.get("etf_id") != asset:
            raise ValueError(
                f"PRODUCT_ID_MISMATCH: {asset}"
            )

        reason = product_exclusion_reason(item)

        if reason:
            product_exclusions[asset] = reason
        else:
            assets.append(asset)

    if len(assets) < 2:
        raise ValueError("INSUFFICIENT_ELIGIBLE_ASSETS")

    cache = root / "data/normalized/prices"

    series = []

    for asset in assets:
        frame = pd.read_parquet(
            cache / f"{asset}.parquet"
        )

        price = frame["adj_close"].astype(float)

        price = price.loc[
            (price.index >= start)
            & (price.index <= end)
        ]

        series.append(price.rename(asset))

    prices = pd.concat(
        series,
        axis=1,
        join="outer",
    ).sort_index()

    returns = build_returns(
        prices,
        min_observations=200 * years,
    )

    coverage = len(returns) / max(len(prices) - 1, 1)

    if coverage < min_coverage:
        raise ValueError("INSUFFICIENT_COMMON_COVERAGE")

    stats = estimate_statistics(
        returns,
        covariance_shrinkage=0.20,
        return_shrinkage=0.0,
    )

    covariance, stability = stabilize_financial_covariance(
        stats.covariance,
        max_condition=max_condition,
    )

    stats = replace(
        stats,
        covariance=covariance,
    )

    diagnostics = {
        "assets": len(assets),
        "original_candidates": len(candidates),
        "product_exclusions": product_exclusions,
        "return_estimation_method": "historical_arithmetic_mean",
        "return_shrinkage": 0.0,
        "covariance_shrinkage": 0.20,
        "price_days": len(prices),
        "return_days": len(returns),
        "common_coverage": float(coverage),
        "missing_price_cells": int(
            prices.isna().sum().sum()
        ),
        "first_price_date": str(prices.index.min().date()),
        "last_price_date": str(prices.index.max().date()),
        "first_return_date": str(returns.index.min().date()),
        "last_return_date": str(returns.index.max().date()),
        **stability,
    }

    return PortfolioMatrix(
        market=market,
        years=years,
        as_of=str(end.date()),
        returns=returns,
        statistics=stats,
        diagnostics=diagnostics,
    )
