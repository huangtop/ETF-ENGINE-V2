from datetime import date

import pandas as pd
import pytest

from etf_engine.models import ETFEntity
from etf_engine.services.price_service import PriceService


START = date(2026, 1, 1)
END = date(2026, 3, 1)


def entity():
    return ETFEntity(
        etf_id="US-TEST",
        ticker="TEST",
        quote_symbol="TEST",
        name="Offline ETF",
        listing_market="US",
        listing_exchange="NASDAQ",
        currency="USD",
        benchmark_symbol="SPY",
    )


class Repository:
    def __init__(self, frame):
        self.frame = frame.copy()
        self.save_count = 0

    def load(self, etf_id):
        return self.frame.copy()

    def save(self, etf_id, frame):
        self.frame = frame.copy()
        self.save_count += 1


class Provider:
    name = "yahoo"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def supports(self, entity):
        return True

    def fetch(self, entity, start, end):
        self.calls.append((start, end))

        if not self.responses:
            raise AssertionError("Unexpected provider request")

        return self.responses.pop(0).copy()


def history():
    index = pd.bdate_range("2026-01-01", periods=40)

    return pd.DataFrame({
        "close": 100.0,
        "adj_close": 100.0,
        "stock_splits": 0.0,
        "source": "yahoo",
    }, index=index)


@pytest.mark.parametrize("ratio", [2.0, 4.0, 0.2, 0.1])
def test_split_and_reverse_split_rebuild_history(ratio):
    old = history()
    repaired = old.copy()

    repaired["close"] = 100.0 / ratio
    repaired["adj_close"] = 100.0 / ratio
    repaired.loc[repaired.index[-1], "stock_splits"] = ratio

    recent = repaired.iloc[-10:].copy()

    repo = Repository(old)
    provider = Provider([recent, repaired])

    service = PriceService(repo=repo, providers=[provider])
    result = service.sync(entity(), START, END)

    assert len(provider.calls) == 2
    assert provider.calls[-1][0] == START
    assert repo.save_count == 1
    assert service.used_cached_fallback is False

    pd.testing.assert_frame_equal(repo.frame, repaired)
    pd.testing.assert_frame_equal(result, repaired)


def test_known_split_does_not_trigger_repeated_full_repair():
    old = history()
    old.loc[old.index[-1], "stock_splits"] = 2.0

    repo = Repository(old)
    provider = Provider([old.iloc[-10:]])

    service = PriceService(repo=repo, providers=[provider])
    service.sync(entity(), START, END)

    assert len(provider.calls) == 1
    assert repo.save_count == 1


def test_small_dividend_rebases_complete_history():
    old = history()
    repaired = old.copy()

    repaired["adj_close"] = 99.95

    repo = Repository(old)
    provider = Provider([
        repaired.iloc[-10:],
        repaired,
    ])

    service = PriceService(repo=repo, providers=[provider])
    service.sync(entity(), START, END)

    assert len(provider.calls) == 2
    assert repo.save_count == 1

    pd.testing.assert_frame_equal(repo.frame, repaired)


def test_ordinary_price_correction_does_not_rebuild_history():
    old = history()
    recent = old.iloc[-10:].copy()

    recent.loc[recent.index[-1], "close"] = 100.5
    recent.loc[recent.index[-1], "adj_close"] = 100.5

    repo = Repository(old)
    provider = Provider([recent])

    service = PriceService(repo=repo, providers=[provider])
    service.sync(entity(), START, END)

    assert len(provider.calls) == 1
    assert repo.save_count == 1
    assert repo.frame["adj_close"].iloc[-1] == 100.5


@pytest.mark.parametrize("ratio", [2.0, 0.2])
def test_incomplete_split_repair_preserves_original_cache(ratio):
    old = history()
    recent = old.iloc[-10:].copy()

    recent.loc[recent.index[-1], "stock_splits"] = ratio

    repo = Repository(old)
    provider = Provider([recent, recent])

    service = PriceService(repo=repo, providers=[provider])
    result = service.sync(entity(), START, END)

    assert len(provider.calls) == 2
    assert repo.save_count == 0
    assert service.used_cached_fallback is True

    pd.testing.assert_frame_equal(repo.frame, old)
    pd.testing.assert_frame_equal(result, old)
