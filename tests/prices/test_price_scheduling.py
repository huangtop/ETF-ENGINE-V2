from datetime import date, timedelta
import json

import pandas as pd
import pytest

from etf_engine.providers.yahoo import YahooPriceProvider
from etf_engine.services.price_cooldown import PriceCooldown


TODAY = date(2026, 12, 1)
EMPTY = ["yahoo: YAHOO_EMPTY_RESPONSE: AAA"]


def activate(cooldown):
    for offset in range(3):
        cooldown.observe(
            "US-AAA",
            TODAY + timedelta(days=offset),
            EMPTY,
        )


def test_three_empty_days_activate_cooldown():
    cooldown = PriceCooldown()
    activate(cooldown)

    assert cooldown.active(
        "US-AAA", TODAY + timedelta(days=2)
    )


def test_same_day_does_not_increment():
    cooldown = PriceCooldown()

    for _ in range(10):
        cooldown.observe("US-AAA", TODAY, EMPTY)

    assert cooldown.state["US-AAA"]["count"] == 1
    assert not cooldown.active("US-AAA", TODAY)


def test_cooldown_expires():
    cooldown = PriceCooldown()
    activate(cooldown)

    assert not cooldown.active(
        "US-AAA", TODAY + timedelta(days=5)
    )


def test_success_clears_cooldown():
    cooldown = PriceCooldown()
    activate(cooldown)
    cooldown.clear("US-AAA")

    assert "US-AAA" not in cooldown.state


def test_cooldown_survives_json_restart():
    cooldown = PriceCooldown()
    activate(cooldown)

    restored = PriceCooldown(
        json.loads(json.dumps(cooldown.state))
    )

    assert restored.active(
        "US-AAA", TODAY + timedelta(days=3)
    )


@pytest.mark.parametrize("error", [
    "yahoo: 429 Too Many Requests",
    "yahoo: download timeout",
    "yahoo: ADJUSTED_PRICE_UNAVAILABLE",
    "CORPORATE_ACTION_REPAIR: YAHOO_EMPTY_RESPONSE: AAA",
])
def test_non_empty_failures_do_not_activate(error):
    cooldown = PriceCooldown()

    for offset in range(5):
        cooldown.observe(
            "US-AAA",
            TODAY + timedelta(days=offset),
            [error],
        )

    assert cooldown.state == {}


def test_corrupt_cooldown_record_is_ignored():
    cooldown = PriceCooldown({
        "US-AAA": {"count": 3, "last_empty": "invalid"}
    })

    assert cooldown.state == {}


def prepared_provider():
    provider = YahooPriceProvider()
    start = date(2026, 1, 1)
    end = date(2026, 1, 31)

    index = pd.bdate_range(start, end)

    data = pd.DataFrame({
        "close": 100.0,
        "adj_close": 100.0,
        "source": "yahoo",
    }, index=index)

    provider._prepared[
        provider.request_key("AAA", start, end)
    ] = data

    return provider, start, end


def test_covering_interval_reused(monkeypatch):
    provider, start, end = prepared_provider()

    def forbidden(*args):
        pytest.fail("Unexpected Yahoo download")

    monkeypatch.setattr(provider, "_download", forbidden)

    assert provider.has_prepared_success(
        "AAA", start + timedelta(days=10), end
    )

    assert provider.prepare(
        ["AAA"], start + timedelta(days=10), end
    ) == {}


def test_short_interval_cannot_cover_longer():
    provider, start, end = prepared_provider()

    assert not provider.has_prepared(
        "AAA", start - timedelta(days=1), end
    )


def test_covering_interval_isolated_by_symbol():
    provider, start, end = prepared_provider()

    assert not provider.has_prepared("BBB", start, end)


def test_covering_interval_does_not_propagate_failure():
    provider = YahooPriceProvider()
    start = date(2026, 1, 1)
    end = date(2026, 1, 31)

    provider._prepared[
        provider.request_key("AAA", start, end)
    ] = RuntimeError("429")

    assert not provider.has_prepared(
        "AAA", start + timedelta(days=1), end
    )


def test_reused_frame_is_isolated():
    provider, start, end = prepared_provider()
    first = start + timedelta(days=10)

    result = provider._prepared_result("AAA", first, end)
    result.loc[:, "close"] = 999.0

    again = provider._prepared_result("AAA", first, end)

    assert again["close"].eq(100.0).all()


def test_old_empty_streak_expires():
    cooldown = PriceCooldown()

    cooldown.observe("US-AAA", TODAY, EMPTY)

    cooldown.observe(
        "US-AAA",
        TODAY + timedelta(days=30),
        EMPTY,
    )

    assert cooldown.state["US-AAA"]["count"] == 1


def test_backward_clock_does_not_increment():
    cooldown = PriceCooldown()

    cooldown.observe("US-AAA", TODAY, EMPTY)

    before = dict(cooldown.state["US-AAA"])

    cooldown.observe(
        "US-AAA",
        TODAY - timedelta(days=1),
        EMPTY,
    )

    assert cooldown.state["US-AAA"] == before


def test_expired_cooldown_restarts_at_one():
    cooldown = PriceCooldown()
    activate(cooldown)

    retry_day = TODAY + timedelta(days=5)

    cooldown.observe(
        "US-AAA", retry_day, EMPTY
    )

    assert cooldown.state["US-AAA"]["count"] == 1
    assert not cooldown.active("US-AAA", retry_day)
