import pytest

from etf_engine.services.tw_metadata import (
    normalize_tw_metadata,
)


@pytest.mark.parametrize(
    "ticker,name,asset_class,issuer",
    [
        (
            "00715L",
            "期街口布蘭特正2",
            "commodity",
            "街口投信",
        ),
        (
            "00683L",
            "期元大美元指正2",
            "currency",
            "元大投信",
        ),
        (
            "00840B",
            "凱基IG精選15+",
            "fixed_income",
            "凱基投信",
        ),
        (
            "00980D",
            "主動聯博投等入息",
            "fixed_income",
            "聯博投信",
        ),
        (
            "00663L",
            "國泰臺灣加權正2",
            "equity",
            "國泰投信",
        ),
    ],
)
def test_normalize_tw_metadata(
    ticker, name, asset_class, issuer
):
    row = {
        "ticker": ticker,
        "listing_market": "TW",
        "name": name,
        "asset_class": "equity",
        "issuer": None,
    }

    normalize_tw_metadata(row)

    assert row["asset_class"] == asset_class
    assert row["issuer"] == issuer


def test_us_metadata_is_unchanged():
    row = {
        "listing_market": "US",
        "ticker": "BND",
        "name": "Vanguard Total Bond Market ETF",
    }
    before = dict(row)
    normalize_tw_metadata(row)
    assert row == before
