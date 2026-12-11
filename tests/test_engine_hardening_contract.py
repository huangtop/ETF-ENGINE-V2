
from datetime import date

import pandas as pd
import pytest

from etf_engine.models import ETFEntity
from etf_engine.providers.twse import TWSEPriceProvider
from etf_engine.services.price_service import PriceService
from etf_engine.services.holding_service import HoldingService
from etf_engine.services.provider_health import ProviderCircuitBreaker


def entity(market="US"):
    ticker = "SPY" if market == "US" else "0050"
    return ETFEntity(
        etf_id=f"{market}-{ticker}",
        ticker=ticker,
        quote_symbol=ticker if market == "US" else "0050.TW",
        name=ticker,
        listing_market=market,
        listing_exchange="US" if market == "US" else "TWSE",
        currency="USD" if market == "US" else "TWD",
        benchmark_symbol=ticker,
    )


def prices(source="yahoo", adjusted=100.0):
    index = pd.date_range("2026-01-01", periods=40, freq="B")
    return pd.DataFrame(
        {
            "close": 100.0,
            "adj_close": adjusted,
            "source": source,
        },
        index=index,
    )


class MemoryRepo:
    def __init__(self, initial=None):
        self.frame = initial if initial is not None else pd.DataFrame()
        self.saved = None

    def load(self, etf_id):
        return self.frame.copy()

    def save(self, etf_id, frame):
        self.saved = frame.copy()
        self.frame = frame.copy()


class FakeProvider:
    name = "yahoo"

    def __init__(self, frames):
        self.frames = list(frames)
        self.calls = []

    def supports(self, entity):
        return True

    def fetch(self, entity, start, end):
        self.calls.append((start, end))
        return self.frames.pop(0).copy()


def test_twse_does_not_fabricate_adjusted_close(monkeypatch):
    provider = TWSEPriceProvider(request_interval=0, jitter=0)

    monkeypatch.setattr(
        provider,
        "_month",
        lambda *args: {
            "data": [[
                "115/07/01", "1,000", "10",
                "10", "11", "9", "10.5",
            ]]
        },
    )

    frame = provider.fetch(
        entity("TW"), date(2026, 7, 1), date(2026, 7, 1)
    )

    assert not frame.empty
    assert "adj_close" not in frame
    assert frame["adjustment_status"].eq("unadjusted").all()


def test_legacy_twse_cache_is_not_silently_reused():
    old = prices(source="twse")
    repo = MemoryRepo(old)
    provider = FakeProvider([pd.DataFrame()])

    service = PriceService(repo=repo, providers=[provider])

    with pytest.raises(RuntimeError, match="UNTRUSTED_TWSE_CACHE"):
        service.sync(
            entity(), date(2026, 1, 1), date(2026, 3, 1)
        )

    assert repo.saved is None
    pd.testing.assert_frame_equal(repo.frame, old)


def test_legacy_twse_history_is_fully_replaced():
    old = prices(source="twse")
    corrected = prices(source="yahoo", adjusted=98.5)
    repo = MemoryRepo(old)
    provider = FakeProvider([corrected])
    service = PriceService(repo=repo, providers=[provider])

    service.sync(
        entity(), date(2026, 1, 1), date(2026, 3, 1)
    )

    assert repo.saved is not None
    assert repo.saved["source"].eq("yahoo").all()
    assert provider.calls[0][0] <= old.index.min().date()


def test_small_dividend_rebasing_triggers_full_repair():
    old = prices(adjusted=100.0)
    recent = prices(adjusted=99.95).iloc[-20:]
    repaired = prices(adjusted=99.95)

    repo = MemoryRepo(old)
    provider = FakeProvider([recent, repaired])
    service = PriceService(repo=repo, providers=[provider])

    service.sync(
        entity(), date(2026, 1, 1), date(2026, 3, 1)
    )

    assert len(provider.calls) == 2
    assert repo.saved is not None
    assert repo.saved["adj_close"].eq(99.95).all()


def test_yahoo_circuit_does_not_block_official_holdings():
    breaker = ProviderCircuitBreaker(threshold=1)
    breaker.observe(["HTTP 429"])

    class Official:
        name = "manual"

        def fetch(self, entity):
            return []

    class Yahoo:
        name = "yahoo"

        def fetch(self, entity):
            raise AssertionError("Yahoo should not be called")

    service = HoldingService(
        providers=[Official(), Yahoo()],
        yahoo_circuit=breaker,
    )

    result = service.sync_with_status(entity())

    assert not result.fetched
    assert any(
        "provider_rate_limit_circuit_open" in error
        for error in result.errors
    )
