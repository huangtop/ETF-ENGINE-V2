"""Load explicitly classified exchange calendar dates."""

import json
from datetime import date, datetime, timedelta

from etf_engine.services.trading_calendar import (
    EXCHANGE_TIMEZONES,
    TradingCalendar,
    TradingSession,
    safe_download_end,
)


def load_calendar(path, exchange):
    document = json.loads(
        path.read_text(encoding="utf-8")
    )

    if document.get("version") != 1:
        raise ValueError("INVALID_CALENDAR_VERSION")

    if document.get("exchange") != exchange:
        raise ValueError("CALENDAR_EXCHANGE_MISMATCH")

    source = document.get("source")

    if not isinstance(source, str) or not source.strip():
        raise ValueError("CALENDAR_SOURCE_REQUIRED")

    first = date.fromisoformat(
        document["coverage_start"]
    )

    last = date.fromisoformat(
        document["coverage_end"]
    )

    if first > last:
        raise ValueError("INVALID_CALENDAR_COVERAGE")

    if (last - first).days > 3660:
        raise ValueError("CALENDAR_COVERAGE_TOO_LARGE")

    classified = set()
    sessions = []

    for row in document["days"]:
        day = date.fromisoformat(row["date"])

        if day in classified:
            raise ValueError("DUPLICATE_CALENDAR_DATE")

        if not first <= day <= last:
            raise ValueError("DATE_OUTSIDE_COVERAGE")

        classified.add(day)

        if row["status"] == "closed":
            if row.get("closes_at") is not None:
                raise ValueError("CLOSED_DAY_HAS_SESSION")
            continue

        if row["status"] != "open":
            raise ValueError("UNKNOWN_SESSION_STATUS")

        sessions.append(
            TradingSession(
                day,
                datetime.fromisoformat(row["closes_at"]),
            )
        )

    expected = {
        first + timedelta(days=offset)
        for offset in range((last - first).days + 1)
    }

    if classified != expected:
        raise ValueError("INCOMPLETE_CALENDAR_COVERAGE")

    return TradingCalendar(
        exchange,
        first,
        last,
        sessions,
    )


def entity_exchange(entity):
    exchange = str(
        entity.listing_exchange
    ).strip().upper()

    aliases = {
        "TPEx".upper(): "TPEX",
        "OTC": "TPEX",
    }

    exchange = aliases.get(exchange, exchange)

    if exchange in EXCHANGE_TIMEZONES:
        return exchange

    if entity.listing_market == "TW":
        symbol = entity.quote_symbol.upper()

        if symbol.endswith(".TWO"):
            return "TPEX"

        if symbol.endswith(".TW"):
            return "TWSE"

    return None


class CalendarRegistry:
    def __init__(self, directory):
        self.calendars = {}
        self.errors = {}
        self.missing = []

        for exchange in EXCHANGE_TIMEZONES:
            path = directory / f"{exchange}.json"

            if not path.exists():
                self.missing.append(exchange)
                continue

            try:
                self.calendars[exchange] = load_calendar(
                    path, exchange
                )
            except (
                OSError, ValueError, TypeError,
                KeyError, AttributeError,
            ) as exc:
                self.errors[exchange] = str(exc)

    def end_for(self, entity, requested_end, now):
        exchange = entity_exchange(entity)

        return safe_download_end(
            requested_end,
            self.calendars.get(exchange),
            now,
        )

    def status(self):
        return {
            "loaded": sorted(self.calendars),
            "missing": sorted(self.missing),
            "errors": dict(self.errors),
        }
