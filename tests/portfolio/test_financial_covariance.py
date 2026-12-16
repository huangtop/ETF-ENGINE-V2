import numpy as np
import pytest

from etf_engine.portfolio.matrix import (
    stabilize_financial_covariance,
)


def test_low_volatility_asset_preserved():
    cov = np.diag([0.25, 1e-10])

    stable, info = stabilize_financial_covariance(cov)

    np.testing.assert_array_equal(
        np.diag(stable),
        np.diag(cov),
    )

    assert info["max_relative_variance_change"] == 0
    assert info["correlation_condition_after"] == 1


def test_singular_correlation_stabilized():
    cov = np.array([
        [0.04, 0.002],
        [0.002, 0.0001],
    ])

    stable, info = stabilize_financial_covariance(cov)

    assert np.linalg.eigvalsh(stable).min() > 0

    np.testing.assert_array_equal(
        np.diag(stable),
        np.diag(cov),
    )

    assert info["correlation_condition_after"] <= 1e6 * 1.000001


def test_different_asset_scales_preserved():
    vol = np.array([0.30, 0.10, 0.001])

    corr = np.full((3, 3), 0.9999999999)
    np.fill_diagonal(corr, 1.0)

    cov = corr * np.outer(vol, vol)

    stable, info = stabilize_financial_covariance(cov)

    np.testing.assert_array_equal(
        np.diag(stable),
        np.diag(cov),
    )

    assert info["max_relative_variance_change"] == 0
    assert info["correlation_condition_after"] <= 1e6 * 1.000001


def test_well_conditioned_correlation_unchanged():
    cov = np.array([
        [0.04, 0.002],
        [0.002, 0.01],
    ])

    stable, info = stabilize_financial_covariance(cov)

    np.testing.assert_array_equal(stable, cov)
    assert info["relative_adjustment"] == 0


@pytest.mark.parametrize("cov", [
    np.diag([1.0, 0.0]),
    np.diag([1.0, -0.1]),
    np.array([[1.0, 2.0], [2.0, 1.0]]),
    np.array([[1.0, 0.1], [0.2, 1.0]]),
    np.array([[1.0, np.nan], [np.nan, 1.0]]),
])
def test_invalid_financial_covariance(cov):
    with pytest.raises(ValueError):
        stabilize_financial_covariance(cov)
