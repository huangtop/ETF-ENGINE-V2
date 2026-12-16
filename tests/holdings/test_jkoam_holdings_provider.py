import copy
import json
from datetime import date
from pathlib import Path

import pytest

from etf_engine.providers.holdings import (
    JkoamHoldingsProvider,
)
from etf_engine.services.holding_service import overlap


@pytest.fixture
def payload():
    path = (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "jkoam_00715l.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def provider():
    return JkoamHoldingsProvider(
        today=lambda: date(2026, 12, 11)
    )


def test_official_futures(provider, payload):
    rows = provider.parse("TW-00715L", payload)

    assert len(rows) == 2
    assert rows[0]["holding_symbol"] == "B_202703"
    assert rows[0]["weight"] == pytest.approx(1.5948)
    assert rows[0]["contracts"] == 1483
    assert rows[0]["contract_month"] == "202703"
    assert rows[0]["as_of"] == "2026-12-10"
    assert rows[0]["source"] == "jkoam"
    assert rows[0]["weight_kind"] == "exposure"
    assert rows[0]["instrument_type"] == "futures"

    assert rows[1]["contracts"] == 359
    assert sum(r["weight"] for r in rows) == pytest.approx(
        1.9897
    )


def test_stale_date(provider, payload):
    bad = copy.deepcopy(payload)
    bad["Entries"]["FundConstituentData"]["Date"] = (
        "2026/11/01"
    )

    with pytest.raises(ValueError):
        provider.parse("TW-00715L", bad)


def test_incomplete_exposure(provider, payload):
    bad = copy.deepcopy(payload)
    data = bad["Entries"]["FundConstituentData"]
    data["Tables"][0]["RowDetails"].pop()

    with pytest.raises(ValueError):
        provider.parse("TW-00715L", bad)


def test_api_failure(provider):
    with pytest.raises(ValueError):
        provider.parse(
            "TW-00715L",
            {"StatusCode": 1}
        )


def test_exposure_not_stock_overlap(provider, payload):
    rows = provider.parse("TW-00715L", payload)

    result = overlap(rows, rows)

    assert result["overlap_ratio"] == 0
    assert result["shared_holdings_count"] == 0


def test_empty_portfolio_rejected(provider, payload):
    bad = copy.deepcopy(payload)
    bad["Entries"]["FundConstituentData"]["Tables"] = []

    with pytest.raises(ValueError):
        provider.parse("TW-00715L", bad)
