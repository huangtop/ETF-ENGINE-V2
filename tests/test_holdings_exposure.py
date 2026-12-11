import pytest

from etf_engine.providers.holdings import normalize


def test_leveraged_futures_exposure():
    rows = normalize(
        "TW-00715L",
        [
            {
                "symbol": "BRENT-TEST-01",
                "name": "Synthetic test contract",
                "weight": "162.99%",
                "weight_kind": "exposure",
                "instrument_type": "futures",
            },
            {
                "symbol": "BRENT-TEST-02",
                "weight": "41.17%",
                "weight_kind": "exposure",
                "instrument_type": "futures",
            },
        ],
        "test",
    )

    assert len(rows) == 2
    assert rows[0]["weight"] == pytest.approx(1.6299)
    assert rows[0]["instrument_type"] == "futures"
    assert rows[0]["weight_kind"] == "exposure"
    assert sum(r["weight"] for r in rows) == pytest.approx(2.0416)


@pytest.mark.parametrize(
    "value,unit",
    [
        (1.6299, "ratio"),
        (162.99, "percent"),
    ],
)
def test_explicit_exposure_units(value, unit):
    rows = normalize(
        "TEST",
        [{
            "symbol": "FUTURE",
            "weight": value,
            "weight_kind": "exposure",
            "weight_unit": unit,
        }],
        "test",
    )

    assert rows[0]["weight"] == pytest.approx(1.6299)


def test_allocation_above_one_hundred_percent_rejected():
    assert normalize(
        "TEST",
        [{"symbol": "STOCK", "weight": "162.99%"}],
        "test",
    ) == []


def test_ambiguous_exposure_rejected():
    assert normalize(
        "TEST",
        [{
            "symbol": "FUTURE",
            "weight": 1.6299,
            "weight_kind": "exposure",
        }],
        "test",
    ) == []


def test_zero_weight_preserved():
    rows = normalize(
        "TEST",
        [{"symbol": "STOCK", "weight": 0}],
        "test",
    )

    assert rows[0]["weight"] == 0


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), -1],
)
def test_invalid_weight_rejected(value):
    assert normalize(
        "TEST",
        [{"symbol": "STOCK", "weight": value}],
        "test",
    ) == []


def test_legacy_percentage_compatible():
    rows = normalize(
        "TEST",
        [{"symbol": "STOCK", "weight": 15}],
        "test",
    )

    assert rows[0]["weight"] == pytest.approx(0.15)
