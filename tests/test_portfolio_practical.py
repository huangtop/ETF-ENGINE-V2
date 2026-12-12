import numpy as np
import pytest

from etf_engine.portfolio.practical import (
    PROFILES,
    optimize_practical,
    bond_quality_eligible,
)
from etf_engine.portfolio.validation import (
    realized_metrics,
)


def sample_matrix():
    groups = [
        "core", "core",
        "dividend", "dividend",
        "bond", "bond", "bond",
        "gold",
        "satellite", "satellite",
    ]

    roles = [
        "core_equity", "core_equity",
        "dividend_equity", "dividend_equity",
        "short_bond", "other_bond", "long_bond",
        "gold",
        "growth_equity", "sector_equity",
    ]

    assets = tuple(
        f"ETF-{i}" for i in range(len(groups))
    )

    mean = np.array([
        .14, .12, .10, .09,
        .045, .06, .07, .10,
        .18, .20,
    ])

    volatility = np.array([
        .18, .16, .14, .13,
        .02, .05, .12, .15,
        .25, .30,
    ])

    return {
        "market": "US",
        "assets": assets,
        "metadata": {
            asset: {
                "etf_id": asset,
                "name": asset,
                "group": groups[i],
                "role": roles[i],
            }
            for i, asset in enumerate(assets)
        },
        "mean": mean,
        "covariance": np.diag(volatility ** 2),
        "observations": 750,
        "coverage": 1.0,
    }


@pytest.mark.parametrize("profile", [
    "defensive", "balanced", "growth",
])
def test_practical_constraints(profile):
    result = optimize_practical(
        sample_matrix(),
        profile=profile,
        max_assets=8,
    )

    holdings = result["holdings"]

    assert len(holdings) <= 8

    assert sum(
        h["weight"] for h in holdings
    ) == pytest.approx(1.0, abs=1e-7)

    for group, (lower, upper) in PROFILES[profile].items():
        weight = result["allocation"][group]

        assert lower - 1e-7 <= weight <= upper + 1e-7

    for h in holdings:
        cap = .10 if h["group"] == "satellite" else .40
        assert 0 < h["weight"] <= cap + 1e-7

    assert result["conservative_return"] <= (
        result["expected_return"]
    )

    assert result["adjusted_sharpe"] <= result["sharpe"]


def test_uncertainty_changes_weights():
    matrix = sample_matrix()

    a = optimize_practical(
        matrix,
        uncertainty_penalty=0,
    )

    b = optimize_practical(
        matrix,
        uncertainty_penalty=2,
    )

    wa = {
        h["etf_id"]: h["weight"]
        for h in a["holdings"]
    }

    wb = {
        h["etf_id"]: h["weight"]
        for h in b["holdings"]
    }

    difference = sum(
        abs(wa.get(k, 0) - wb.get(k, 0))
        for k in set(wa) | set(wb)
    )

    assert difference > 1e-5


@pytest.mark.parametrize("asset,name", [
    ("US-HYEM", "Emerging Markets High Yield Bond ETF"),
    ("TW-00849B", "中信EM主權債0-5"),
    ("UNKNOWN", "Unknown Bond ETF"),
])
def test_unsafe_or_unknown_bonds(asset, name):
    assert not bond_quality_eligible(
        asset, {"name": name}
    )


def test_known_treasury():
    assert bond_quality_eligible(
        "US-SGOV",
        {"name": "iShares Treasury Bond ETF"},
    )


def test_realized_metrics():
    result = realized_metrics(
        [.10, -.20, .05]
    )

    assert result["total_return"] == pytest.approx(-.076)
    assert result["max_drawdown"] == pytest.approx(-.20)


def test_initial_drawdown():
    result = realized_metrics(
        [-.10, .05]
    )

    assert result["max_drawdown"] == pytest.approx(-.10)


def test_nonpositive_excess_fallback():
    matrix = sample_matrix()

    matrix["mean"] = np.zeros(
        len(matrix["assets"])
    )

    result = optimize_practical(
        matrix,
        profile="balanced",
    )

    assert result["fallback_used"] is True

    assert result["optimization_method"] == (
        "minimum_variance_fallback"
    )

    assert result["adjusted_sharpe"] < 0

    assert len(result["holdings"]) <= 8

    assert sum(
        h["weight"] for h in result["holdings"]
    ) == pytest.approx(1.0, abs=1e-7)


def test_positive_excess_uses_sharpe():
    result = optimize_practical(
        sample_matrix(),
        profile="balanced",
        uncertainty_penalty=0,
    )

    assert result["fallback_used"] is False

    assert result["optimization_method"] == (
        "conservative_maximum_sharpe"
    )

    assert result["adjusted_sharpe"] > 0
