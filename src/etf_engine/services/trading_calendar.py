"""Explicit exchange sessions with conservative coverage checks."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


EXCHANGE_TIMEZONES = {
    "TWSE": "Asia/Taipei",
    "TPEX": "Asia/Taipei",
    "NYSE": "America/New_York",
    "NASDAQ": "America/New_York",
}


@dataclass(frozen=True)
class TradingSession:
    day: date
    closes_at: datetime


class TradingCalendar:
    def __init__(
        self,
        exchange,
        coverage_start,
        coverage_end,
        sessions,
        *,
        publication_delay_minutes=60,
    ):
        exchange = exchange.upper()

        if exchange not in EXCHANGE_TIMEZONES:
            raise ValueError("UNSUPPORTED_EXCHANGE")

        if coverage_start > coverage_end:
            raise ValueError("INVALID_CALENDAR_COVERAGE")

        if publication_delay_minutes < 0:
            raise ValueError("INVALID_PUBLICATION_DELAY")

        self.exchange = exchange
        self.timezone = ZoneInfo(
            EXCHANGE_TIMEZONES[exchange]
        )

        self.coverage_start = coverage_start
        self.coverage_end = coverage_end

        self.delay = timedelta(
            minutes=publication_delay_minutes
        )

        self.sessions = {}

        for session in sessions:
            if not (
                coverage_start
                <= session.day
                <= coverage_end
            ):
                raise ValueError("SESSION_OUTSIDE_COVERAGE")

            if (
                session.closes_at.tzinfo is None
                or session.closes_at.utcoffset() is None
            ):
                raise ValueError("NAIVE_SESSION_CLOSE")

            local_close = session.closes_at.astimezone(
                self.timezone
            )

            if local_close.date() != session.day:
                raise ValueError("SESSION_DATE_MISMATCH")

            if session.day in self.sessions:
                raise ValueError("DUPLICATE_TRADING_SESSION")

            self.sessions[session.day] = session

    def latest_completed(self, now):
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("NAIVE_CALENDAR_CLOCK")

        local_day = now.astimezone(
            self.timezone
        ).date()

        if not (
            self.coverage_start
            <= local_day
            <= self.coverage_end
        ):
            return None

        completed = [
            day
            for day, session in self.sessions.items()
            if day <= local_day
            and now >= session.closes_at + self.delay
        ]

        return max(completed, default=None)

    def is_session(self, day):
        if not (
            self.coverage_start
            <= day
            <= self.coverage_end
        ):
            return None

        return day in self.sessions


def safe_download_end(requested_end, calendar, now):
    """Never shorten requests using an unknown calendar."""
    if calendar is None:
        return requested_end

    completed = calendar.latest_completed(now)

    if completed is None:
        return requested_end

    return min(requested_end, completed)
