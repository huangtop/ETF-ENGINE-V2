from types import SimpleNamespace

import pandas as pd
import pytest

from etf_engine.providers.yahoo import YahooPriceProvider
from etf_engine.services.price_batch import (
    PriceBatch,
    observe_price_errors,
)
from etf_engine.services.price_service import PriceService

from tests.prices.test_price_batch import START, END, frame


class CircuitSpy:
    def __init__(self, halted=False):
        self.halted = halted
        self.calls = []

    def observe(self, errors):
        self.calls.append(list(errors))


def test_prepared_failure_not_counted_again():
    circuit = CircuitSpy()

    observe_price_errors(
        circuit,
        ["yahoo: YAHOO_PREPARED_FAILURE: 429"],
    )

    assert circuit.calls == []


def test_open_circuit_not_counted_as_new_failure():
    circuit = CircuitSpy(halted=True)

    observe_price_errors(
        circuit,
        ["provider_rate_limit_circuit_open"],
    )

    assert circuit.calls == []


def test_direct_limit_error_still_counted():
    circuit = CircuitSpy()

    observe_price_errors(
        circuit,
        [
            "YAHOO_PREPARED_FAILURE: 429",
            "yahoo: 429 Too Many Requests",
        ],
    )

    assert circuit.calls == [
        ["yahoo: 429 Too Many Requests"]
    ]


def test_prepared_success_usable_after_halt(monkeypatch):
    provider = YahooPriceProvider()
    calls = []

    def download(*args):
        calls.append(args)
        return frame(100)

    monkeypatch.setattr(
        provider, "_download", download
    )

    provider.prepare(["AAA"], START, END)

    service = PriceService(providers=[provider])
    service.circuit = CircuitSpy(halted=True)

    target = SimpleNamespace(quote_symbol="AAA")

    result = service._fetch(
        provider, target, START, END
    )

    assert result["close"].iloc[0] == 100
    assert len(calls) == 1


def test_unprepared_history_blocked_after_halt(monkeypatch):
    provider = YahooPriceProvider()

    def forbidden(*args):
        pytest.fail("Unexpected Yahoo download")

    monkeypatch.setattr(
        provider, "_download", forbidden
    )

    service = PriceService(providers=[provider])
    service.circuit = CircuitSpy(halted=True)

    with pytest.raises(
        RuntimeError,
        match="provider_rate_limit_circuit_open",
    ):
        service._fetch(
            provider,
            SimpleNamespace(quote_symbol="AAA"),
            START,
            END,
        )


def test_batch_distinguishes_success_and_failure(monkeypatch):
    provider = YahooPriceProvider()

    raw = pd.concat(
        {"AAA": frame(100)}, axis=1
    )

    monkeypatch.setattr(
        provider, "_download",
        lambda *args: raw,
    )

    entities = [
        SimpleNamespace(quote_symbol="AAA"),
        SimpleNamespace(quote_symbol="BBB"),
    ]

    service = SimpleNamespace(
        providers=[provider],
        fetch_start_for=lambda entity, start: start,
    )

    circuit = CircuitSpy()

    batch = PriceBatch(
        service, entities, START, END,
        circuit, batch_size=2,
    )

    batch.prepare_for(entities[0])
    circuit.halted = True

    assert batch.has_prepared_success(entities[0])
    assert not batch.has_prepared_success(entities[1])
