import numpy as np
import pandas as pd
import pytest

from etf_engine.portfolio.statistics import (
    build_returns,
    estimate_statistics,
    portfolio_metrics,
)


def sample_returns():
    rng = np.random.default_rng(42)

    return pd.DataFrame(
        rng.normal(
            loc=[0.0005, 0.0002, 0.0003],
            scale=[0.012, 0.004, 0.008],
            size=(252, 3),
        ),
        columns=["A", "B", "C"],
        index=pd.bdate_range("2025-01-01", periods=252),
    )


def test_price_to_return():
    prices = pd.DataFrame(
        {"A": [100, 110, 121], "B": [100, 105, 110.25]},
        index=pd.date_range("2025-01-01", periods=3),
    )

    result = build_returns(prices, min_observations=2)

    np.testing.assert_allclose(
        result.to_numpy(),
        [[0.10, 0.05], [0.10, 0.05]],
    )


def test_missing_prices_not_filled():
    prices = pd.DataFrame(
        {"A": [100, np.nan, 110, 121],
         "B": [100, 102, 104, 106]},
        index=pd.date_range("2025-01-01", periods=4),
    )

    result = build_returns(prices, min_observations=1)

    assert len(result) == 1
    assert result.iloc[0]["A"] == pytest.approx(0.10)


def test_covariance_symmetric():
    stats = estimate_statistics(sample_returns())

    np.testing.assert_allclose(
        stats.covariance,
        stats.covariance.T,
    )


def test_covariance_positive_semidefinite():
    stats = estimate_statistics(sample_returns())

    assert np.linalg.eigvalsh(
        stats.covariance
    ).min() >= -1e-10


def test_unshrunk_covariance():
    returns = sample_returns()

    stats = estimate_statistics(
        returns,
        covariance_shrinkage=0,
        return_shrinkage=0,
    )

    np.testing.assert_allclose(
        stats.covariance,
        returns.cov().to_numpy() * 252,
    )

    np.testing.assert_allclose(
        stats.expected_returns,
        returns.mean().to_numpy() * 252,
    )


def test_full_covariance_shrinkage():
    stats = estimate_statistics(
        sample_returns(),
        covariance_shrinkage=1,
    )

    np.testing.assert_allclose(
        stats.covariance,
        np.diag(np.diag(stats.covariance)),
    )


def test_full_return_shrinkage():
    stats = estimate_statistics(
        sample_returns(),
        return_shrinkage=1,
    )

    assert np.ptp(stats.expected_returns) == pytest.approx(0)


def test_portfolio_formula():
    stats = estimate_statistics(sample_returns())

    weights = np.array([0.4, 0.3, 0.3])

    result = portfolio_metrics(weights, stats)

    assert result["expected_return"] == pytest.approx(
        weights @ stats.expected_returns
    )

    assert result["volatility"] == pytest.approx(
        np.sqrt(weights @ stats.covariance @ weights)
    )


@pytest.mark.parametrize("weights", [
    [0.4, 0.4, 0.4],
    [-0.1, 0.5, 0.6],
    [np.nan, 0.5, 0.5],
    [0.5, 0.5],
])
def test_invalid_weights(weights):
    stats = estimate_statistics(sample_returns())

    with pytest.raises(ValueError):
        portfolio_metrics(np.array(weights), stats)


def test_insufficient_history():
    prices = pd.DataFrame(
        {"A": [100, 101], "B": [100, 102]},
        index=pd.date_range("2025-01-01", periods=2),
    )

    with pytest.raises(
        ValueError,
        match="INSUFFICIENT_COMMON_HISTORY",
    ):
        build_returns(prices)


def test_zero_variance_rejected():
    returns = sample_returns()
    returns["A"] = 0.0

    with pytest.raises(
        ValueError,
        match="ZERO_VARIANCE_ASSET",
    ):
        estimate_statistics(returns)
