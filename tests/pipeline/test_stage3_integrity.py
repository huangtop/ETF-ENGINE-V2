from datetime import date

import pandas as pd
import pytest

from etf_engine.pipeline import benchmark_cache_id
from etf_engine.services.price_service import PriceService

from tests.prices.test_engine_hardening_contract import (
    MemoryRepo,
    FakeProvider,
    entity,
    prices,
)


def test_distinct_benchmarks_have_distinct_cache_ids():
    symbols = [
        "^GSPC", "^NDX", "^DJI",
        "SPY", "QQQ", "0050.TW", "00679B.TWO",
    ]

    ids = [benchmark_cache_id(symbol) for symbol in symbols]

    assert len(ids) == len(set(ids))


def test_benchmark_identity_is_stable():
    assert benchmark_cache_id("SPY") == benchmark_cache_id(" spy ")


def test_tw_otc_benchmark_uses_tw_market():
    assert benchmark_cache_id("00679B.TWO").startswith("TW-BENCH-")


@pytest.mark.parametrize(
    "invalid",
    [float("nan"), float("inf"), float("-inf"), 0.0, -1.0],
)
def test_invalid_adjusted_history_is_rejected(invalid):
    frame = prices()
    frame.iloc[0, frame.columns.get_loc("adj_close")] = invalid

    with pytest.raises(ValueError, match="INVALID_ADJUSTED_HISTORY"):
        PriceService._validate_adjusted_history(frame)


def test_invalid_full_repair_preserves_trusted_cache():
    old = prices(adjusted=100.0)
    recent = prices(adjusted=99.95).iloc[-20:]
    repaired = prices(adjusted=99.95)

    repaired.iloc[
        0, repaired.columns.get_loc("adj_close")
    ] = float("nan")

    repo = MemoryRepo(old)
    provider = FakeProvider([recent, repaired])
    service = PriceService(repo=repo, providers=[provider])

    result = service.sync(
        entity(), date(2026, 1, 1), date(2026, 3, 1)
    )

    assert len(provider.calls) == 2
    assert service.used_cached_fallback is True
    assert repo.saved is None
    pd.testing.assert_frame_equal(repo.frame, old)
    pd.testing.assert_frame_equal(result, old)


def test_incomplete_twse_rebuild_cannot_return_old_cache():
    old = prices(source="twse")
    incomplete = prices(source="yahoo").iloc[-10:]

    repo = MemoryRepo(old)
    provider = FakeProvider([incomplete])
    service = PriceService(repo=repo, providers=[provider])

    with pytest.raises(ValueError, match="historical dates"):
        service.sync(
            entity(), date(2026, 1, 1), date(2026, 3, 1)
        )

    assert repo.saved is None
    assert service.used_cached_fallback is False
    pd.testing.assert_frame_equal(repo.frame, old)
