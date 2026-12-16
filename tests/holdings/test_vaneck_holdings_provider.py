import pytest

from datetime import date
from etf_engine.providers.vaneck_holdings import (
    VaneckHoldingsProvider,
)


def sample():
    rows = [
        ("Daily Holdings (%) 12/09/2026",),
        (),
        (
            "Number", "Ticker", "Holding Name",
            "Identifier (FIGI)", "Asset Class",
            "% of Net Assets",
        ),
    ]

    for i in range(5):
        rows.append((
            i + 1,
            f"TEST{i}",
            f"Company {i}",
            f"BBG00000000{i}",
            "Stock",
            "20%",
        ))

    return {"SMH_asof_20261209": rows}


def parse(sheets):
    return VaneckHoldingsProvider().parse(
        "US-SMH",
        sheets,
        today=date(2026, 12, 11),
    )


def test_stock_holdings():
    rows = parse(sample())

    assert len(rows) == 5
    assert rows[0]["holding_symbol"] == "TEST0"
    assert rows[0]["instrument_type"] == "stock"
    assert sum(
        r["weight"] for r in rows
    ) == pytest.approx(1.0)


def test_wrong_fund():
    with pytest.raises(ValueError):
        parse({
            "OTHER_asof_20261209":
                next(iter(sample().values()))
        })


def test_stale_workbook():
    with pytest.raises(ValueError):
        parse({
            "SMH_asof_20261101":
                next(iter(sample().values()))
        })


def test_incomplete_allocation():
    sheets = sample()
    next(iter(sheets.values())).pop()

    with pytest.raises(ValueError):
        parse(sheets)


def test_bond_identifiers():
    rows = [
        (
            "Number", "Holding Name", "Maturity",
            "Identifier (FIGI)", "Coupon",
            "Asset Class", "% of Net Assets",
        )
    ]

    for i in range(5):
        rows.append((
            i + 1,
            "Same Bond Issuer",
            "09/01/2037",
            f"BBG00000000{i}",
            "6.375",
            "Bond",
            "20%",
        ))

    result = VaneckHoldingsProvider().parse(
        "US-HYEM",
        {"HYEM_asof_20261209": rows},
        today=date(2026, 12, 11),
    )

    assert len(result) == 5
    assert len({
        r["holding_symbol"] for r in result
    }) == 5

    assert result[0]["maturity"] == "2037-09-01"
    assert result[0]["coupon_pct"] == 6.375


def test_cash_bal():
    sheets = sample()
    rows = next(iter(sheets.values()))

    rows.append((
        6, "USD", "Cash Balance",
        "", "Cash Bal", "-0.1%",
    ))

    result = parse(sheets)

    assert len(result) == 5
    assert sum(
        r["weight"] for r in result
    ) == pytest.approx(1.0)
