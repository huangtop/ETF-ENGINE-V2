from datetime import date

import pytest

from etf_engine.services.lifecycle_registry import (
    validate_retirements,
)


TODAY = date(2026, 12, 11)


def legacy():
    return {
        "etf_id": "TW-TEST",
        "reason": "delisted",
        "removed_from_universe_at": "2026-12-10",
    }


def event(**overrides):
    row = {
        **legacy(),
        "event_type": "merger",
        "effective_date": "2026-12-09",
        "successor_etf_id": "TW-NEW",
        "source_url": "https://example.org/notice",
    }
    row.update(overrides)
    return row


def test_legacy_compatible():
    rows = [legacy()]
    assert validate_retirements(rows, TODAY) == rows


@pytest.mark.parametrize(
    "kind", ["merger", "ticker_change"]
)
def test_successor_event(kind):
    rows = [event(event_type=kind)]
    assert validate_retirements(rows, TODAY) == rows


@pytest.mark.parametrize(
    "kind", ["liquidation", "delisting"]
)
def test_terminal_event(kind):
    row = event(event_type=kind)
    row.pop("successor_etf_id")

    assert validate_retirements([row], TODAY) == [row]


@pytest.mark.parametrize(
    "changes,error",
    [
        (
            {"successor_etf_id": None},
            "MISSING_SUCCESSOR_ID",
        ),
        (
            {"successor_etf_id": "TW-TEST"},
            "SELF_SUCCESSOR",
        ),
        (
            {"source_url": ""},
            "MISSING_EVENT_SOURCE",
        ),
        (
            {"effective_date": "2026-12-11"},
            "PREMATURE_RETIREMENT",
        ),
        (
            {"removed_from_universe_at": "2027-01-01"},
            "FUTURE_RETIREMENT",
        ),
        (
            {"event_type": "unknown"},
            "INVALID_LIFECYCLE_EVENT",
        ),
    ],
)
def test_invalid_event(changes, error):
    with pytest.raises(ValueError, match=error):
        validate_retirements([event(**changes)], TODAY)


def test_duplicate_retirement():
    with pytest.raises(
        ValueError, match="DUPLICATE_RETIREMENT_ID"
    ):
        validate_retirements(
            [legacy(), legacy()], TODAY
        )


def test_successor_cycle():
    first = event()

    second = event(
        etf_id="TW-NEW",
        successor_etf_id="TW-TEST",
    )

    with pytest.raises(
        ValueError, match="LIFECYCLE_SUCCESSOR_CYCLE"
    ):
        validate_retirements(
            [first, second], TODAY
        )


def test_legacy_without_retirement_date():
    row = legacy()
    row.pop("removed_from_universe_at")

    assert validate_retirements([row], TODAY) == [row]


def test_explicit_event_requires_retirement_date():
    row = event()
    row.pop("removed_from_universe_at")

    with pytest.raises(
        ValueError,
        match="MISSING_RETIREMENT_DATE",
    ):
        validate_retirements([row], TODAY)
