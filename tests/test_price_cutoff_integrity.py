from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_engine.services.price_service import PriceService


START = date(2026, 12, 1)
END = date(2026, 12, 4)

ENTITY = SimpleNamespace(
    etf_id="US-TEST",
    quote_symbol="TEST",
)


def frame(days, values):
    return pd.DataFrame(
        {
            "close": values,
            "adj_close": values,
            "source": "yahoo",
        },
        index=pd.to_datetime(days),
    )


class Repository:
    def __init__(self, existing=None):
        self.existing = (
            pd.DataFrame()
            if existing is None
            else existing.copy()
        )
        self.saves = 0

    def load(self, etf_id):
        return self.existing.copy()

    def save(self, etf_id, value):
        self.existing = value.copy()
        self.saves += 1


class Provider:
    name = "yahoo"

    def __init__(self, response):
        self.response = response
        self.calls = []

    def supports(self, entity):
        return True

    def fetch(self, entity, start, end):
        self.calls.append((start, end))
        return self.response.copy()


def test_provider_rows_after_cutoff_are_not_saved():
    repo = Repository()

    provider = Provider(
        frame(
            ["2026-12-03", "2026-12-04", "2026-12-07"],
            [100.0, 101.0, 102.0],
        )
    )

    result = PriceService(
        repo=repo,
        providers=[provider],
    ).sync(ENTITY, START, END)

    assert list(result.index.date) == [
        date(2026, 12, 3),
        END,
    ]

    assert repo.existing.index.max().date() == END


def test_provider_rows_before_request_are_excluded():
    repo = Repository()

    provider = Provider(
        frame(
            ["2026-11-30", "2026-12-01"],
            [99.0, 100.0],
        )
    )

    result = PriceService(
        repo=repo,
        providers=[provider],
    ).sync(ENTITY, START, END)

    assert list(result.index.date) == [START]
    assert list(repo.existing.index.date) == [START]


def test_future_existing_cache_is_preserved():
    existing = frame(
        ["2026-12-03", "2026-12-04", "2026-12-07"],
        [100.0, 101.0, 102.0],
    )

    repo = Repository(existing)

    provider = Provider(
        frame(
            ["2026-12-03", "2026-12-04"],
            [100.0, 101.0],
        )
    )

    result = PriceService(
        repo=repo,
        providers=[provider],
    ).sync(ENTITY, START, END)

    assert result.index.max().date() == END

    pd.testing.assert_frame_equal(
        repo.existing, existing
    )


def test_cached_fallback_respects_cutoff():
    existing = frame(
        ["2026-12-03", "2026-12-04", "2026-12-07"],
        [100.0, 101.0, 102.0],
    )

    repo = Repository(existing)

    service = PriceService(
        repo=repo,
        providers=[Provider(pd.DataFrame())],
    )

    result = service.sync(ENTITY, START, END)

    assert service.used_cached_fallback
    assert result.index.max().date() == END
    assert repo.saves == 0

    pd.testing.assert_frame_equal(
        repo.existing, existing
    )


def test_repair_with_future_cache_is_deferred():
    existing = frame(
        ["2026-12-03", "2026-12-04", "2026-12-07"],
        [100.0, 101.0, 102.0],
    )

    fresh = frame(
        ["2026-12-03", "2026-12-04"],
        [100.0, 101.0],
    )

    fresh["adj_close"] *= 0.99

    repo = Repository(existing)
    provider = Provider(fresh)

    service = PriceService(
        repo=repo,
        providers=[provider],
    )

    result = service.sync(ENTITY, START, END)

    assert service.used_cached_fallback
    assert len(provider.calls) == 1
    assert repo.saves == 0

    assert any(
        "REPAIR_DEFERRED_FUTURE_CACHE" in error
        for error in service.last_fetch_errors
    )

    assert result.index.max().date() == END

    pd.testing.assert_frame_equal(
        repo.existing, existing
    )


def test_invalid_provider_date_rejected():
    repo = Repository()

    provider = Provider(
        frame(
            ["2026-12-03", None],
            [100.0, 101.0],
        )
    )

    service = PriceService(
        repo=repo,
        providers=[provider],
    )

    with pytest.raises(
        RuntimeError,
        match="INVALID_PROVIDER_DATE",
    ):
        service.sync(ENTITY, START, END)

    assert repo.saves == 0


def test_invalid_cache_date_not_trusted():
    existing = frame(
        ["2026-12-03", None],
        [100.0, 101.0],
    )

    service = PriceService(
        repo=Repository(existing),
        providers=[Provider(pd.DataFrame())],
    )

    assert not service._trusted_cache(existing)


def test_reversed_interval_never_reaches_provider():
    repo = Repository()
    provider = Provider(pd.DataFrame())

    service = PriceService(
        repo=repo,
        providers=[provider],
    )

    with pytest.raises(
        ValueError,
        match="INVALID_PRICE_DATE_RANGE",
    ):
        service.sync(ENTITY, END, START)

    assert provider.calls == []
    assert repo.saves == 0
