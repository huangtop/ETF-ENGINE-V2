import json
from datetime import date
from types import SimpleNamespace

import pytest

from etf_engine.services import sync_us_entities as service


def write(path, value):
    path.write_text(
        json.dumps(value),
        encoding="utf-8",
    )


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def official(ticker):
    return {
        "ticker": ticker,
        "name": f"{ticker} ETF",
        "listing_exchange": "NASDAQ",
    }


@pytest.fixture
def environment(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    state = tmp_path / "state"
    seed.mkdir()
    state.mkdir()

    monkeypatch.setattr(
        service,
        "settings",
        SimpleNamespace(
            seed_dir=seed,
            state_dir=state,
        ),
    )

    write(seed / "entities.json", [])
    write(seed / "translations_zh.json", [])
    write(seed / "retired_entities.json", [])
    write(seed / "research_universe.json", {
        "enforce": False,
        "us_auto_include_tickers": ["NEW", "IGN"],
    })

    rows = [
        official(f"BASE{i:04d}")
        for i in range(1000)
    ]

    return seed, state, rows


def sync(rows, day, apply=True):
    return service.sync(
        official_rows=rows,
        today=date(2026, 12, day),
        apply_new=apply,
    )


def get_entity(seed, ticker):
    return next(
        row for row in read(seed / "entities.json")
        if row["ticker"] == ticker
    )


def enroll(seed, rows):
    sync(rows, 1)
    sync(rows + [official("NEW")], 2)
    assert get_entity(seed, "NEW")["active"] is True


def test_initial_baseline_does_not_enroll_legacy_etfs(environment):
    seed, state, rows = environment

    result = sync(rows + [official("NEW")], 1)

    assert result["baseline_created"] is True
    assert result["added"] == []
    assert read(seed / "entities.json") == []


def test_new_listing_is_enrolled_once(environment):
    seed, state, rows = environment

    enroll(seed, rows)

    result = sync(rows + [official("NEW")], 3)

    assert result["added"] == []
    assert len(read(seed / "entities.json")) == 1


def test_unapproved_candidate_survives_snapshot_update(environment):
    seed, state, rows = environment

    sync(rows, 1)

    result = sync(
        rows + [official("NEW")], 2, apply=False
    )

    assert result["added"] == []

    candidates = read(state / "us_etf_candidates.json")
    assert "NEW" in candidates["pending_enrollment"]

    result = sync(rows + [official("NEW")], 3)

    assert result["added"] == ["NEW"]
    assert get_entity(seed, "NEW")["active"] is True


def test_first_missing_day_does_not_deactivate(environment):
    seed, state, rows = environment

    enroll(seed, rows)
    sync(rows, 3)

    entity = get_entity(seed, "NEW")

    assert entity["active"] is True
    assert entity["official_missing_since"] == "2026-12-03"


def test_same_day_missing_does_not_deactivate(environment):
    seed, state, rows = environment

    enroll(seed, rows)
    sync(rows, 3)
    sync(rows, 3)

    assert get_entity(seed, "NEW")["active"] is True


def test_later_missing_day_deactivates_without_deleting(environment):
    seed, state, rows = environment

    enroll(seed, rows)
    sync(rows, 3)
    sync(rows, 4)

    entity = get_entity(seed, "NEW")

    assert entity["active"] is False
    assert entity["product_status"] == "directory_inactive"


def test_directory_inactive_entity_can_reappear(environment):
    seed, state, rows = environment

    enroll(seed, rows)
    sync(rows, 3)
    sync(rows, 4)
    sync(rows + [official("NEW")], 5)

    entity = get_entity(seed, "NEW")

    assert entity["active"] is True
    assert entity["product_status"] == "active"
    assert "official_missing_since" not in entity


def test_explicit_retirement_prevents_reactivation(environment):
    seed, state, rows = environment

    enroll(seed, rows)

    write(seed / "retired_entities.json", [{
        "etf_id": "US-NEW",
        "reason": "delisted",
        "removed_from_universe_at": "2026-12-03",
    }])

    sync(rows + [official("NEW")], 3)
    sync(rows + [official("NEW")], 4)

    entity = get_entity(seed, "NEW")

    assert entity["active"] is False
    assert entity["product_status"] == "delisted"


def test_retired_ticker_cannot_be_auto_enrolled(environment):
    seed, state, rows = environment

    write(seed / "retired_entities.json", [{
        "etf_id": "US-IGN",
        "reason": "delisted",
    }])

    sync(rows, 1)
    result = sync(rows + [official("IGN")], 2)

    assert result["added"] == []
    assert read(seed / "entities.json") == []


def test_incomplete_directory_preserves_previous_snapshot(environment):
    seed, state, rows = environment

    sync(rows, 1)

    snapshot = state / "us_etf_universe.json"
    original = snapshot.read_bytes()

    with pytest.raises(RuntimeError):
        sync(rows[:900], 2)

    assert snapshot.read_bytes() == original
