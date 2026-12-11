from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from etf_engine.services.trading_calendar import (
    TradingCalendar,
    TradingSession,
    safe_download_end,
)


def session(day, hour, minute, zone):
    return TradingSession(
        day,
        datetime(
            day.year, day.month, day.day,
            hour, minute,
            tzinfo=ZoneInfo(zone),
        ),
    )


def tw_calendar():
    return TradingCalendar(
        "TWSE",
        date(2026, 12, 1),
        date(2026, 12, 7),
        [
            session(
                date(2026, 12, day),
                13, 30, "Asia/Taipei",
            )
            for day in (1, 2, 3, 4, 7)
        ],
    )


def test_tw_before_close():
    now = datetime(
        2026, 12, 4, 12, 0,
        tzinfo=ZoneInfo("Asia/Taipei"),
    )

    assert tw_calendar().latest_completed(
        now
    ) == date(2026, 12, 3)


def test_tw_publication_delay():
    now = datetime(
        2026, 12, 4, 14, 0,
        tzinfo=ZoneInfo("Asia/Taipei"),
    )

    assert tw_calendar().latest_completed(
        now
    ) == date(2026, 12, 3)


def test_tw_after_publication_delay():
    now = datetime(
        2026, 12, 4, 14, 30,
        tzinfo=ZoneInfo("Asia/Taipei"),
    )

    assert tw_calendar().latest_completed(
        now
    ) == date(2026, 12, 4)


def test_weekend_returns_previous_session():
    now = datetime(
        2026, 12, 6, 12, 0,
        tzinfo=ZoneInfo("Asia/Taipei"),
    )

    assert tw_calendar().latest_completed(
        now
    ) == date(2026, 12, 4)


def test_explicit_weekday_holiday():
    calendar = TradingCalendar(
        "TWSE",
        date(2026, 12, 1),
        date(2026, 12, 4),
        [
            session(
                date(2026, 12, 1),
                13, 30, "Asia/Taipei",
            ),
        ],
    )

    assert calendar.is_session(
        date(2026, 12, 2)
    ) is False


def test_unknown_date_is_not_holiday():
    assert tw_calendar().is_session(
        date(2027, 1, 1)
    ) is None


def test_expired_calendar_falls_back():
    now = datetime(
        2027, 1, 1, 12, 0,
        tzinfo=timezone.utc,
    )

    assert safe_download_end(
        date(2027, 1, 1),
        tw_calendar(),
        now,
    ) == date(2027, 1, 1)


def test_missing_calendar_falls_back():
    now = datetime(
        2026, 12, 4,
        tzinfo=timezone.utc,
    )

    assert safe_download_end(
        date(2026, 12, 4),
        None,
        now,
    ) == date(2026, 12, 4)


@pytest.mark.parametrize(
    "day,completed_hour",
    [
        (date(2026, 1, 5), 22),
        (date(2026, 7, 6), 21),
    ],
)
def test_us_daylight_saving(day, completed_hour):
    calendar = TradingCalendar(
        "NYSE", day, day,
        [
            session(
                day, 16, 0,
                "America/New_York",
            )
        ],
    )

    before = datetime(
        day.year, day.month, day.day,
        completed_hour - 1, 59,
        tzinfo=timezone.utc,
    )

    after = datetime(
        day.year, day.month, day.day,
        completed_hour, 0,
        tzinfo=timezone.utc,
    )

    assert calendar.latest_completed(before) is None
    assert calendar.latest_completed(after) == day


def test_us_early_close():
    day = date(2026, 11, 27)

    calendar = TradingCalendar(
        "NASDAQ", day, day,
        [
            session(
                day, 13, 0,
                "America/New_York",
            )
        ],
    )

    now = datetime(
        2026, 11, 27, 19, 0,
        tzinfo=timezone.utc,
    )

    assert calendar.latest_completed(now) == day


def test_naive_clock_rejected():
    with pytest.raises(
        ValueError,
        match="NAIVE_CALENDAR_CLOCK",
    ):
        tw_calendar().latest_completed(
            datetime(2026, 12, 4)
        )


def test_duplicate_session_rejected():
    day = date(2026, 12, 4)

    item = session(
        day, 13, 30, "Asia/Taipei"
    )

    with pytest.raises(
        ValueError,
        match="DUPLICATE_TRADING_SESSION",
    ):
        TradingCalendar(
            "TWSE", day, day,
            [item, item],
        )


def test_download_end_never_extended():
    now = datetime(
        2026, 12, 4, 16, 0,
        tzinfo=ZoneInfo("Asia/Taipei"),
    )

    assert safe_download_end(
        date(2026, 12, 2),
        tw_calendar(),
        now,
    ) == date(2026, 12, 2)


def test_tpex_supported():
    day = date(2026, 12, 4)

    calendar = TradingCalendar(
        "TPEX", day, day,
        [
            session(
                day, 13, 30, "Asia/Taipei"
            )
        ],
    )

    assert calendar.is_session(day) is True


def test_invalid_coverage_rejected():
    with pytest.raises(
        ValueError,
        match="INVALID_CALENDAR_COVERAGE",
    ):
        TradingCalendar(
            "TWSE",
            date(2026, 12, 5),
            date(2026, 12, 1),
            [],
        )
