import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_engine.services.calendar_registry import (
    CalendarRegistry,
    load_calendar,
    entity_exchange,
)
from etf_engine.services.price_batch import PriceBatch
from etf_engine.services.provider_health import (
    ProviderCircuitBreaker,
)
from etf_engine.providers.yahoo import YahooPriceProvider


FIRST = date(2026, 12, 3)
LAST = date(2026, 12, 4)

NOW = datetime(
    2026, 12, 4, 8, 0,
    tzinfo=timezone.utc,
)


def entity(symbol, exchange, market):
    return SimpleNamespace(
        etf_id=f"{market}-{symbol}",
        quote_symbol=symbol,
        listing_exchange=exchange,
        listing_market=market,
    )


def document(exchange="TWSE"):
    tw = exchange in ("TWSE", "TPEX")

    close = (
        "13:30:00+08:00"
        if tw else "16:00:00-05:00"
    )

    return {
        "version": 1,
        "exchange": exchange,
        "source": "synthetic test fixture",
        "coverage_start": FIRST.isoformat(),
        "coverage_end": LAST.isoformat(),
        "days": [
            {
                "date": day.isoformat(),
                "status": "open",
                "closes_at": f"{day.isoformat()}T{close}",
            }
            for day in (FIRST, LAST)
        ],
    }


def write_calendar(directory, exchange, payload=None):
    path = directory / f"{exchange}.json"

    path.write_text(
        json.dumps(
            document(exchange)
            if payload is None else payload
        ),
        encoding="utf-8",
    )

    return path


def test_missing_calendar_preserves_requested_end(tmp_path):
    registry = CalendarRegistry(tmp_path)

    assert registry.end_for(
        entity("0050.TW", "TWSE", "TW"),
        LAST,
        NOW,
    ) == LAST

    assert "TWSE" in registry.status()["missing"]


def test_tw_us_have_independent_cutoffs(tmp_path):
    write_calendar(tmp_path, "TWSE")
    write_calendar(tmp_path, "NYSE")

    registry = CalendarRegistry(tmp_path)

    assert registry.end_for(
        entity("0050.TW", "TWSE", "TW"),
        LAST, NOW,
    ) == LAST

    assert registry.end_for(
        entity("SPY", "NYSE", "US"),
        LAST, NOW,
    ) == FIRST


def test_incomplete_coverage_rejected(tmp_path):
    payload = document()
    payload["days"].pop()

    path = write_calendar(
        tmp_path, "TWSE", payload
    )

    with pytest.raises(
        ValueError,
        match="INCOMPLETE_CALENDAR_COVERAGE",
    ):
        load_calendar(path, "TWSE")


def test_explicit_closed_day_accepted(tmp_path):
    payload = document()

    payload["days"][1] = {
        "date": LAST.isoformat(),
        "status": "closed",
    }

    path = write_calendar(
        tmp_path, "TWSE", payload
    )

    calendar = load_calendar(path, "TWSE")

    assert calendar.is_session(LAST) is False
    assert calendar.latest_completed(NOW) == FIRST


def test_invalid_calendar_fallback_is_reported(tmp_path):
    payload = document()
    payload["days"].pop()

    write_calendar(tmp_path, "TWSE", payload)

    registry = CalendarRegistry(tmp_path)

    assert "TWSE" in registry.status()["errors"]

    assert registry.end_for(
        entity("0050.TW", "TWSE", "TW"),
        LAST, NOW,
    ) == LAST


def test_unknown_us_exchange_not_guessed():
    assert entity_exchange(
        entity("SPY", "US", "US")
    ) is None


def test_tpex_symbol_resolution():
    assert entity_exchange(
        entity("1234.TWO", "", "TW")
    ) == "TPEX"


def test_duplicate_calendar_date_rejected(tmp_path):
    payload = document()
    payload["days"].append(payload["days"][0])

    path = write_calendar(
        tmp_path, "TWSE", payload
    )

    with pytest.raises(
        ValueError,
        match="DUPLICATE_CALENDAR_DATE",
    ):
        load_calendar(path, "TWSE")


def test_exchange_mismatch_rejected(tmp_path):
    path = write_calendar(
        tmp_path, "TWSE", document("NYSE")
    )

    with pytest.raises(
        ValueError,
        match="CALENDAR_EXCHANGE_MISMATCH",
    ):
        load_calendar(path, "TWSE")


def test_source_required(tmp_path):
    payload = document()
    payload["source"] = ""

    path = write_calendar(
        tmp_path, "TWSE", payload
    )

    with pytest.raises(
        ValueError,
        match="CALENDAR_SOURCE_REQUIRED",
    ):
        load_calendar(path, "TWSE")


class RecordingProvider:
    name = "yahoo"

    def __init__(self):
        self.calls = []

    def prepare(self, symbols, start, end):
        self.calls.append(
            (tuple(symbols), start, end)
        )
        return {}

    def has_prepared_success(
        self, symbol, start, end
    ):
        return any(
            symbol in symbols
            and first == start
            and last == end
            for symbols, first, last in self.calls
        )


def test_batch_separates_exchange_cutoffs(tmp_path):
    write_calendar(tmp_path, "TWSE")
    write_calendar(tmp_path, "NYSE")

    registry = CalendarRegistry(tmp_path)

    tw = entity("0050.TW", "TWSE", "TW")
    us = entity("SPY", "NYSE", "US")
    us2 = entity("QQQ", "NYSE", "US")

    provider = RecordingProvider()

    service = SimpleNamespace(
        providers=[provider],
        fetch_start_for=lambda entity, start: start,
    )

    batch = PriceBatch(
        service,
        [tw, us, us2],
        FIRST,
        LAST,
        ProviderCircuitBreaker(),
        end_for=lambda item: registry.end_for(
            item, LAST, NOW
        ),
    )

    batch.prepare_for(tw)
    batch.prepare_for(us)
    batch.prepare_for(us2)

    assert provider.calls == [
        (("0050.TW",), FIRST, LAST),
        (("SPY", "QQQ"), FIRST, FIRST),
    ]

    assert batch.has_prepared_success(tw)
    assert batch.has_prepared_success(us2)


def test_batch_never_requests_reversed_interval():
    provider = RecordingProvider()

    service = SimpleNamespace(
        providers=[provider],
        fetch_start_for=lambda entity, start: LAST,
    )

    target = entity("SPY", "NYSE", "US")

    batch = PriceBatch(
        service,
        [target],
        FIRST,
        LAST,
        ProviderCircuitBreaker(),
        end_for=lambda item: FIRST,
    )

    batch.prepare_for(target)

    assert provider.calls == [
        (("SPY",), FIRST, FIRST)
    ]


def test_yahoo_batch_excludes_future_rows(monkeypatch):
    provider = YahooPriceProvider()

    frame = pd.DataFrame(
        {
            "Close": [100.0, 101.0],
            "Adj Close": [100.0, 101.0],
        },
        index=pd.to_datetime([FIRST, LAST]),
    )

    monkeypatch.setattr(
        provider,
        "_download",
        lambda *args: frame,
    )

    result = provider.fetch_many(
        ["SPY"], FIRST, FIRST
    )["SPY"]

    assert list(result.index.date) == [FIRST]


def test_yahoo_reversed_interval_rejected():
    provider = YahooPriceProvider()

    with pytest.raises(
        ValueError,
        match="INVALID_YAHOO_DATE_RANGE",
    ):
        provider._download("SPY", LAST, FIRST)
