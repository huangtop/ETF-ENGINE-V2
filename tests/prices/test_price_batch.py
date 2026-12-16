from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_engine.providers.yahoo import YahooPriceProvider
from etf_engine.services.price_batch import PriceBatch
from etf_engine.services.provider_health import ProviderCircuitBreaker

from tests.prices.test_engine_hardening_contract import (
    MemoryRepo,
    FakeProvider,
    entity,
    prices,
)
from etf_engine.services.price_service import PriceService


START = date(2026, 1, 1)
END = date(2026, 3, 1)


def frame(value):
    return pd.DataFrame(
        {
            "Close": [value, value + 1],
            "Adj Close": [value, value + 1],
            "Stock Splits": [0.0, 0.0],
            "Dividends": [0.0, 0.1],
        },
        index=pd.date_range(
            "2026-01-05", periods=2
        ),
    )


@pytest.mark.parametrize("ticker_first", [True, False])
def test_batch_keeps_symbols_isolated(
    monkeypatch, ticker_first
):
    provider = YahooPriceProvider()

    raw = pd.concat(
        {"AAA": frame(100), "BBB": frame(200)},
        axis=1,
    )

    if not ticker_first:
        raw = raw.swaplevel(0, 1, axis=1)

    monkeypatch.setattr(
        provider, "_download",
        lambda *args: raw,
    )

    results = provider.fetch_many(
        ["AAA", "BBB"], START, END
    )

    assert results["AAA"]["close"].iloc[0] == 100
    assert results["BBB"]["close"].iloc[0] == 200
    assert "dividends" in results["AAA"]


def test_partial_batch_does_not_cross_fill(monkeypatch):
    provider = YahooPriceProvider()

    raw = pd.concat(
        {"AAA": frame(100)}, axis=1
    )

    monkeypatch.setattr(
        provider, "_download",
        lambda *args: raw,
    )

    results = provider.fetch_many(
        ["AAA", "BBB"], START, END
    )

    assert not results["AAA"].empty
    assert isinstance(results["BBB"], Exception)


def test_ambiguous_batch_is_rejected(monkeypatch):
    provider = YahooPriceProvider()

    monkeypatch.setattr(
        provider, "_download",
        lambda *args: frame(100),
    )

    results = provider.fetch_many(
        ["AAA", "BBB"], START, END
    )

    assert all(
        isinstance(result, Exception)
        for result in results.values()
    )


def test_prepared_request_is_reused(monkeypatch):
    provider = YahooPriceProvider()
    calls = []

    def download(*args):
        calls.append(args)
        return frame(100)

    monkeypatch.setattr(
        provider, "_download", download
    )

    provider.prepare(["AAA"], START, END)

    target = SimpleNamespace(quote_symbol="AAA")

    first = provider.fetch(target, START, END)
    first.iloc[0, 0] = -1

    second = provider.fetch(target, START, END)

    assert second["close"].iloc[0] == 100
    assert len(calls) == 1


def test_failed_prepared_request_does_not_retry(
    monkeypatch
):
    provider = YahooPriceProvider()
    calls = []

    def download(*args):
        calls.append(args)
        raise RuntimeError("429 Too Many Requests")

    monkeypatch.setattr(
        provider, "_download", download
    )

    provider.prepare(["AAA"], START, END)

    with pytest.raises(
        RuntimeError, match="YAHOO_PREPARED_FAILURE"
    ):
        provider.fetch(
            SimpleNamespace(quote_symbol="AAA"),
            START, END,
        )

    assert len(calls) == 1


def test_batch_size_and_symbol_deduplication(monkeypatch):
    provider = YahooPriceProvider()
    calls = []

    def download(symbols, *args):
        calls.append(symbols)

        return pd.concat(
            {
                symbol: frame(100)
                for symbol in symbols
            },
            axis=1,
        )

    monkeypatch.setattr(
        provider, "_download", download
    )

    service = SimpleNamespace(
        providers=[provider],
        fetch_start_for=lambda entity, start: start,
    )

    entities = [
        SimpleNamespace(quote_symbol=symbol)
        for symbol in ["AAA", "BBB", "AAA", "CCC"]
    ]

    batch = PriceBatch(
        service, entities, START, END,
        ProviderCircuitBreaker(),
        batch_size=2,
    )

    batch.prepare_for(entities[0])
    batch.prepare_for(entities[1])

    assert calls == [["AAA", "BBB"]]


def test_rate_limited_batch_counts_once(monkeypatch):
    provider = YahooPriceProvider()

    def fail(*args):
        raise RuntimeError("429 Too Many Requests")

    monkeypatch.setattr(
        provider, "_download", fail
    )

    service = SimpleNamespace(
        providers=[provider],
        fetch_start_for=lambda entity, start: start,
    )

    entities = [
        SimpleNamespace(quote_symbol=symbol)
        for symbol in ["AAA", "BBB", "CCC"]
    ]

    circuit = ProviderCircuitBreaker()

    batch = PriceBatch(
        service, entities, START, END, circuit
    )

    batch.prepare_for(entities[0])

    assert circuit.limit_failures == 1
    assert not circuit.halted


@pytest.mark.parametrize(
    "invalid", [float("nan"), float("inf"), 0, -1]
)
def test_invalid_existing_cache_is_not_fallback(invalid):
    existing = prices()
    existing.iloc[0, existing.columns.get_loc(
        "adj_close"
    )] = invalid

    repo = MemoryRepo(existing)
    provider = FakeProvider([pd.DataFrame()])

    service = PriceService(
        repo=repo,
        providers=[provider],
    )

    with pytest.raises((RuntimeError, ValueError)):
        service.sync(entity(), START, END)

    assert not service.used_cached_fallback
