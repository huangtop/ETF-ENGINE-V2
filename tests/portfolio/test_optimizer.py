import numpy as np
import pytest

from etf_engine.portfolio.statistics import (
    PortfolioStatistics,
)
from etf_engine.portfolio.optimizer import (
    minimum_variance,
    validate_weights,
    kkt_residual,
)


def make_stats(cov, expected=None):
    cov = np.asarray(cov, dtype=float)
    n = len(cov)

    return PortfolioStatistics(
        assets=tuple(f"ETF-{i}" for i in range(n)),
        observations=252,
        expected_returns=np.asarray(
            expected if expected is not None
            else np.full(n, 0.08),
            dtype=float,
        ),
        covariance=cov,
    )


def test_equal_risk_assets():
    stats = make_stats(np.eye(4) * 0.04)

    result = minimum_variance(stats)

    np.testing.assert_allclose(
        result.weights,
        np.full(4, 0.25),
        atol=1e-6,
    )


def test_known_inverse_variance_solution():
    variances = np.array([0.01, 0.04, 0.09])

    stats = make_stats(np.diag(variances))

    result = minimum_variance(
        stats, max_weight=1.0
    )

    expected = 1 / variances
    expected /= expected.sum()

    np.testing.assert_allclose(
        result.weights,
        expected,
        atol=1e-5,
    )


def test_known_correlated_solution():
    cov = np.array([
        [0.04, 0.006, 0.004],
        [0.006, 0.03, 0.005],
        [0.004, 0.005, 0.02],
    ])

    expected = np.linalg.solve(
        cov, np.ones(3)
    )
    expected /= expected.sum()

    result = minimum_variance(
        make_stats(cov),
        max_weight=1.0,
    )

    np.testing.assert_allclose(
        result.weights, expected, atol=1e-5
    )


def test_maximum_weight_binding():
    stats = make_stats(
        np.diag([0.0001, 0.04, 0.04])
    )

    result = minimum_variance(
        stats, max_weight=0.40
    )

    np.testing.assert_allclose(
        result.weights,
        [0.4, 0.3, 0.3],
        atol=1e-5,
    )


def test_exact_capacity():
    stats = make_stats(
        np.diag([0.01, 0.02, 0.03, 0.04])
    )

    result = minimum_variance(
        stats, max_weight=0.25
    )

    np.testing.assert_allclose(
        result.weights,
        np.full(4, 0.25),
        atol=1e-8,
    )


def test_infeasible_weight_limit():
    with pytest.raises(
        ValueError,
        match="INFEASIBLE_WEIGHT_LIMIT",
    ):
        minimum_variance(
            make_stats(np.eye(2)),
            max_weight=0.4,
        )


@pytest.mark.parametrize("limit", [
    0, -0.1, 1.1, np.nan, np.inf
])
def test_invalid_weight_limit(limit):
    with pytest.raises(ValueError):
        minimum_variance(
            make_stats(np.eye(3)),
            max_weight=limit,
        )


@pytest.mark.parametrize("cov", [
    [[1.0, 2.0], [2.0, 1.0]],
    [[1.0, 1.0], [1.0, 1.0]],
    [[1.0, np.nan], [np.nan, 1.0]],
    [[1.0, 0.1], [0.2, 1.0]],
])
def test_invalid_covariance(cov):
    with pytest.raises(ValueError):
        minimum_variance(make_stats(cov))


def test_lower_variance_than_equal_weight():
    stats = make_stats(
        np.diag([0.001, 0.01, 0.03, 0.09])
    )

    result = minimum_variance(stats)

    assert result.diagnostics[
        "variance_reduction"
    ] > 0

    assert result.diagnostics[
        "kkt_residual"
    ] <= 1e-4


def test_low_volatility_asset_not_distorted():
    stats = make_stats(
        np.diag([1e-8, 0.02, 0.04])
    )

    result = minimum_variance(stats)

    assert result.weights[0] == pytest.approx(
        0.4, abs=1e-6
    )


def test_expected_returns_do_not_change_minimum_variance():
    cov = np.diag([0.01, 0.02, 0.04])

    a = minimum_variance(
        make_stats(cov, [0.1, 0.2, 0.3])
    )

    b = minimum_variance(
        make_stats(cov, [0.3, 0.2, 0.1])
    )

    np.testing.assert_allclose(
        a.weights, b.weights, atol=1e-8
    )


def test_kkt_detects_nonoptimal_weights():
    residual = kkt_residual(
        np.array([0.3, 0.3, 0.4]),
        np.array([0.1, 0.2, 0.8]),
        max_weight=0.4,
    )

    assert residual == pytest.approx(0.7)


@pytest.mark.parametrize("weights", [
    [0.4, 0.4, 0.4],
    [-0.1, 0.4, 0.4, 0.3],
    [0.5, 0.3, 0.2],
    [np.nan, 0.5, 0.5],
])
def test_weight_validation(weights):
    with pytest.raises(ValueError):
        validate_weights(
            np.array(weights), 0.4
        )
