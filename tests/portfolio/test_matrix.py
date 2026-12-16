import numpy as np
import pandas as pd
import pytest

from etf_engine.portfolio import matrix
from etf_engine.portfolio.matrix import (
    stabilize_covariance,
    build_market_matrix,
)


def test_well_conditioned_matrix_unchanged():
    cov = np.array([[0.04, 0.01], [0.01, 0.02]])

    stable, info = stabilize_covariance(cov)

    np.testing.assert_allclose(stable, cov)
    assert info["adjusted_eigenvalues"] == 0
    assert info["relative_adjustment"] == 0


def test_ill_conditioned_matrix_stabilized():
    cov = np.diag([1.0, 1e-12])

    stable, info = stabilize_covariance(cov)

    assert np.linalg.cond(stable) <= 1e6 * 1.000001
    assert info["adjusted_eigenvalues"] == 1
    assert info["relative_adjustment"] > 0


def test_singular_matrix_stabilized():
    cov = np.array([[1.0, 1.0], [1.0, 1.0]])

    stable, info = stabilize_covariance(cov)

    assert np.linalg.eigvalsh(stable).min() > 0
    assert info["adjusted_eigenvalues"] == 1


@pytest.mark.parametrize("cov", [
    np.array([[1.0, 2.0], [2.0, 1.0]]),
    np.array([[1.0, 0.1], [0.2, 1.0]]),
    np.array([[1.0, np.nan], [np.nan, 1.0]]),
    np.zeros((2, 2)),
    np.ones((2, 3)),
])
def test_invalid_covariance_rejected(cov):
    with pytest.raises(ValueError):
        stabilize_covariance(cov)


@pytest.mark.parametrize("limit", [0, 1, np.inf, np.nan])
def test_invalid_condition_limit(limit):
    with pytest.raises(ValueError):
        stabilize_covariance(np.eye(2), limit)


def test_unsupported_market(tmp_path):
    with pytest.raises(ValueError, match="UNSUPPORTED_MARKET"):
        build_market_matrix(tmp_path, "ALL", "2026-12-11")


def test_unsupported_history(tmp_path):
    with pytest.raises(
        ValueError,
        match="UNSUPPORTED_HISTORY_WINDOW",
    ):
        build_market_matrix(tmp_path, "TW", "2026-12-11", 5)


def test_matrix_integration(tmp_path, monkeypatch):
    cache = tmp_path / "data/normalized/prices"
    cache.mkdir(parents=True)

    rng = np.random.default_rng(42)

    dates = pd.bdate_range(
        end="2026-12-11",
        periods=250,
    )

    assets = ["TW-A", "TW-B"]

    import json

    public = tmp_path / "data/public/etf"
    public.mkdir(parents=True)

    for asset in assets:
        (public / f"{asset}.json").write_text(
            json.dumps({
                "etf_id": asset,
                "ticker": asset.removeprefix("TW-"),
                "listing_market": "TW",
                "name": f"Standard ETF {asset}",
            })
        )

    for asset in assets:
        prices = 100 * np.cumprod(
            1 + rng.normal(0.0003, 0.01, len(dates))
        )

        pd.DataFrame(
            {"adj_close": prices},
            index=dates,
        ).to_parquet(cache / f"{asset}.parquet")

    monkeypatch.setattr(
        matrix,
        "audit_universe",
        lambda *args, **kwargs: {
            "eligible": {"TW": assets},
            "errors": [],
        },
    )

    result = build_market_matrix(
        tmp_path,
        "TW",
        "2026-12-11",
    )

    assert result.returns.shape == (249, 2)
    assert result.statistics.assets == tuple(assets)
    assert result.diagnostics["common_coverage"] == 1.0
    assert result.diagnostics["correlation_condition_after"] <= 1e6 * 1.000001
    assert result.diagnostics["max_relative_variance_change"] <= 1e-10


def test_audit_errors_block_matrix(tmp_path, monkeypatch):
    monkeypatch.setattr(
        matrix,
        "audit_universe",
        lambda *args, **kwargs: {
            "eligible": {"TW": []},
            "errors": ["corrupt parquet"],
        },
    )

    with pytest.raises(ValueError, match="UNIVERSE_AUDIT_ERRORS"):
        build_market_matrix(tmp_path, "TW", "2026-12-11")
