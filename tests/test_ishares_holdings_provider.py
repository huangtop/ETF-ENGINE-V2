import pytest

from datetime import date
from etf_engine.providers.ishares_holdings import (
    IsharesHoldingsProvider,
)


def sample():
    lines = [
        "iShares Treasury ETF",
        'Fund Holdings as of,"Dec 09, 2026"',
        "Name,Asset Class,Weight (%),ISIN,CUSIP,Maturity,Coupon (%)",
    ]

    for i in range(5):
        lines.append(
            f'TREASURY BOND,Fixed Income,20,'
            f'US9128100{i:02d}0,9128100{i:02d},'
            '"May 15, 2056",5.00'
        )

    return ("\n".join(lines)).encode()


def parse(content):
    return IsharesHoldingsProvider().parse(
        "US-TLT",
        content,
        today=date(2026, 12, 10),
    )


def test_distinct_bonds_with_same_name():
    rows = parse(sample())

    assert len(rows) == 5
    assert len({
        r["holding_symbol"] for r in rows
    }) == 5

    assert sum(
        r["weight"] for r in rows
    ) == pytest.approx(1.0)

    assert rows[0]["instrument_type"] == "bond"
    assert rows[0]["maturity"] == "2056-05-15"
    assert rows[0]["coupon_pct"] == 5.0


def test_reject_stale_data():
    with pytest.raises(ValueError):
        parse(sample().replace(
            b"Dec 09, 2026", b"Nov 01, 2026"
        ))


def test_reject_negative_allocation():
    with pytest.raises(ValueError):
        parse(sample().replace(
            b"Fixed Income,20,",
            b"Fixed Income,-20,",
            1,
        ))


def test_reject_incomplete_allocation():
    with pytest.raises(ValueError):
        parse(sample().replace(
            b"Fixed Income,20,",
            b"Fixed Income,1,",
            1,
        ))


def test_reject_html():
    with pytest.raises(ValueError):
        parse(b"<html>Error</html>")


def test_money_market_allocation():
    content = sample().replace(
        b"Fixed Income,20,",
        b"Fixed Income,15,",
        1,
    )

    content += bytes([10]) + (
        b"Liquidity Fund,Money Market,5,-,-,-,-"
    )

    rows = parse(content)

    assert len(rows) == 5
    assert sum(
        r["weight"] for r in rows
    ) == pytest.approx(0.95)


def test_negative_cash_balance():
    content = sample().replace(
        b"Fixed Income,20,",
        b"Fixed Income,21,",
        1,
    )

    content += bytes([10]) + (
        b"USD Cash,Cash,-1,-,-,-,-"
    )

    rows = parse(content)

    assert len(rows) == 5
    assert sum(
        r["weight"] for r in rows
    ) == pytest.approx(1.01)
