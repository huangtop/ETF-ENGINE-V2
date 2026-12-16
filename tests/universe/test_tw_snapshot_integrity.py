import pytest

from etf_engine.services.sync_tw_entities import (
    validate_official_snapshot,
)


def rows(count=200):
    return [
        {
            "etf_id": f"TW-{i:04d}",
            "ticker": f"{i:04d}",
            "listing_market": "TW",
            "active": True,
        }
        for i in range(count)
    ]


def test_complete_directory():
    current = rows()
    validate_official_snapshot(current, current, set())


def test_single_disappearance_allowed():
    current = rows()
    validate_official_snapshot(current, current[1:], set())


def test_mass_disappearance_rejected():
    current = rows()

    with pytest.raises(
        RuntimeError,
        match="INCOMPLETE_TW_OFFICIAL_DIRECTORY",
    ):
        validate_official_snapshot(
            current, current[10:], set()
        )


def test_explicit_retirement_not_counted_as_missing():
    current = rows()
    retired = {row["etf_id"] for row in current[:10]}

    validate_official_snapshot(
        current, current[10:], retired
    )


def test_duplicate_id_rejected():
    official = rows()
    official.append({
        **official[0],
        "ticker": "NEW",
    })

    with pytest.raises(
        RuntimeError,
        match="DUPLICATE_TW_ETF_ID",
    ):
        validate_official_snapshot([], official, set())


def test_duplicate_ticker_rejected():
    official = rows()
    official.append({
        **official[0],
        "etf_id": "TW-NEW",
    })

    with pytest.raises(
        RuntimeError,
        match="DUPLICATE_TW_TICKER",
    ):
        validate_official_snapshot([], official, set())


def test_new_listing_allowed():
    validate_official_snapshot(rows(), rows(201), set())


def test_inactive_entities_not_counted_as_missing():
    current = rows()

    for row in current[:10]:
        row["active"] = False

    validate_official_snapshot(
        current, current[10:], set()
    )
