import json
from copy import deepcopy

import pytest

from etf_engine.portfolio import release
from etf_engine.portfolio import publisher


def fixture_payload():
    portfolios = []

    for market, currency in publisher.MARKETS.items():
        for years in publisher.PERIODS:
            for profile in publisher.PROFILES:
                portfolios.append({
                    "market": market,
                    "currency": currency,
                    "years": years,
                    "profile": profile,
                    "as_of": "2026-12-15",
                    "status": "unavailable",
                    "reason": "TEST_UNAVAILABLE",
                    "holdings": [],
                })

    return {
        "schema_version": publisher.SCHEMA_VERSION,
        "model_version": "1.0.0",
        "run_id": "quarter-original",
        "as_of": "2026-12-15",
        "status": "unavailable",
        "ready_count": 0,
        "unavailable_count": 18,
        "portfolios": portfolios,
    }


def prepare_public(tmp_path, run_date="2026-12-16"):
    public = tmp_path / "data/public"
    state = tmp_path / "data/state"

    public.mkdir(parents=True)
    state.mkdir(parents=True)

    identity = {
        "run_id": "daily-current",
        "run_date": run_date,
    }

    release.atomic_write_json(
        state / "last_run.json", identity
    )

    release.atomic_write_json(
        public / "data_quality.json",
        {**identity, "entities": {}},
    )

    release.atomic_write_json(
        public / "manifest.json",
        {"data_quality": identity},
    )

    release.atomic_write_json(
        public / "api_manifest.json",
        {
            "cache_strategy": "content_sha256",
            "etf_details": {},
        },
    )

    return public


def install_previous(public, payload):
    path = public / "portfolio/recommendations.json"

    release.atomic_write_json(path, payload)

    api_path = public / "api_manifest.json"
    api = release.read_json(api_path)

    api["portfolio_recommendations"] = (
        release.make_descriptor(public, payload)
    )

    release.atomic_write_json(api_path, api)


def test_same_quarter_migration_and_retention(
    tmp_path, monkeypatch
):
    public = prepare_public(tmp_path)
    original = fixture_payload()

    publisher.validate_payload(original)
    install_previous(public, original)

    def forbidden(*args, **kwargs):
        pytest.fail("Optimizer must not run in same quarter")

    monkeypatch.setattr(release, "generate", forbidden)

    result = release.publish(tmp_path)

    assert result == original

    snapshot_path = (
        public / "portfolio/quarterly_snapshot.json"
    )

    assert snapshot_path.exists()

    original_bytes = snapshot_path.read_bytes()

    assert release.publish(tmp_path) == original
    assert snapshot_path.read_bytes() == original_bytes

    assert release.verify_release(tmp_path) == original


def test_snapshot_hash_tampering_rejected(
    tmp_path, monkeypatch
):
    public = prepare_public(tmp_path)
    install_previous(public, fixture_payload())

    release.publish(tmp_path)

    path = public / "portfolio/quarterly_snapshot.json"

    path.write_bytes(path.read_bytes() + b" ")

    with pytest.raises(
        ValueError,
        match="QUARTERLY_SNAPSHOT_DESCRIPTOR_MISMATCH",
    ):
        release.publish(tmp_path)


@pytest.mark.parametrize(
    "run_date,force",
    [
        ("2027-01-04", False),
        ("2026-12-16", True),
    ],
)
def test_reoptimization(
    tmp_path, monkeypatch, run_date, force
):
    public = prepare_public(tmp_path, run_date)
    install_previous(public, fixture_payload())

    calls = []

    def generate(root):
        calls.append(root)
        payload = fixture_payload()
        payload["run_id"] = "daily-current"
        payload["as_of"] = run_date

        for item in payload["portfolios"]:
            item["as_of"] = run_date

        return payload

    monkeypatch.setattr(release, "generate", generate)

    result = release.publish(tmp_path, force=force)

    assert len(calls) == 1
    assert result["as_of"] == run_date
    assert result["run_id"] == "daily-current"


def test_quarantine_does_not_destroy_original(
    tmp_path, monkeypatch
):
    public = prepare_public(tmp_path)

    payload = fixture_payload()
    item = payload["portfolios"][0]
    asset = item["market"] + "-TEST"

    item["status"] = "ready"
    item["holdings"] = [{"etf_id": asset}]

    payload["ready_count"] = 1
    payload["unavailable_count"] = 17
    payload["status"] = "partial"

    original = deepcopy(payload)

    # Isolate the quarantine mechanism from financial
    # constraints; full payload validation is tested
    # separately using the actual schema.
    monkeypatch.setattr(
        release, "validate_payload", lambda p: None
    )

    monkeypatch.setattr(
        release, "verify_holdings", lambda *args: None
    )

    quality_path = public / "data_quality.json"
    quality = release.read_json(quality_path)

    quality["entities"][asset] = {
        "status": "failed",
        "reason": "prices_failed",
    }

    release.atomic_write_json(quality_path, quality)

    blocked = release.quarantine_invalid_portfolios(
        public, payload, {}
    )

    assert blocked["portfolios"][0]["status"] == "unavailable"
    assert blocked["ready_count"] == 0
    assert payload == original

    quality["entities"][asset] = {
        "status": "refreshed",
        "reason": "ok",
    }

    release.atomic_write_json(quality_path, quality)

    restored = release.quarantine_invalid_portfolios(
        public, payload, {}
    )

    assert restored["portfolios"][0]["status"] == "ready"
    assert restored["portfolios"][0]["holdings"] == (
        original["portfolios"][0]["holdings"]
    )
    assert restored["ready_count"] == 1
    assert payload == original


from etf_engine.portfolio.release import (
    quarter_key,
    should_refresh,
)


@pytest.mark.parametrize("value,expected", [
    ("2026-01-01", (2026, 1)),
    ("2026-03-31", (2026, 1)),
    ("2026-04-01", (2026, 2)),
    ("2026-07-01", (2026, 3)),
    ("2026-10-01", (2026, 4)),
    ("2026-12-31", (2026, 4)),
    ("2027-01-01", (2027, 1)),
])
def test_quarter_key(value, expected):
    assert quarter_key(value) == expected


def test_initial_publication():
    assert should_refresh(None, "2026-12-16")


def test_same_quarter_retains_snapshot():
    assert not should_refresh(
        {"as_of": "2026-10-01"}, "2026-12-31"
    )






def test_future_snapshot_rejected():
    with pytest.raises(ValueError, match="PORTFOLIO_FUTURE_DATE"):
        should_refresh(
            {"as_of": "2027-01-04"}, "2026-12-16"
        )
