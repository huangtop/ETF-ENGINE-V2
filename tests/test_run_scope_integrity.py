import json
from types import SimpleNamespace

import pytest

from etf_engine.services import run_integrity as integrity


@pytest.fixture
def config(tmp_path):
    return SimpleNamespace(
        state_dir=tmp_path / "state",
        normalized_dir=tmp_path / "normalized",
        public_dir=tmp_path / "public",
    )


@pytest.mark.parametrize(
    "previous,current",
    [
        ("all", "TW"),
        ("all", "US"),
        ("TW", "US"),
        ("US", "TW"),
    ],
)
def test_narrower_or_different_market_rejected(
    config, previous, current
):
    integrity.begin_run(config, previous)

    marker = integrity.active_run_path(config)
    before = marker.read_bytes()

    with pytest.raises(
        RuntimeError,
        match="INTERRUPTED_RUN_SCOPE_MISMATCH",
    ):
        integrity.begin_run(config, current)

    assert marker.read_bytes() == before

    with pytest.raises(
        RuntimeError,
        match="UNFINISHED_ENGINE_TRANSACTION",
    ):
        integrity.assert_publication_ready(config)


@pytest.mark.parametrize(
    "previous,current",
    [
        ("all", "all"),
        ("TW", "TW"),
        ("US", "US"),
        ("TW", "all"),
        ("US", "all"),
    ],
)
def test_same_or_broader_market_can_restart(
    config, previous, current
):
    integrity.begin_run(config, previous)
    integrity.begin_run(config, current)

    marker = json.loads(
        integrity.active_run_path(config).read_text()
    )

    assert marker["market"] == current
    assert marker["status"] == "running"

    with pytest.raises(RuntimeError):
        integrity.assert_publication_ready(config)


def test_full_run_cannot_resume_as_bootstrap(config):
    integrity.begin_run(config, "all")

    marker = integrity.active_run_path(config)
    before = marker.read_bytes()

    with pytest.raises(
        RuntimeError,
        match="INTERRUPTED_RUN_BOOTSTRAP_MISMATCH",
    ):
        integrity.begin_run(
            config, "all", bootstrap_only=True
        )

    assert marker.read_bytes() == before


def test_bootstrap_can_resume_as_full_run(config):
    integrity.begin_run(
        config, "TW", bootstrap_only=True
    )

    integrity.begin_run(
        config, "all", bootstrap_only=False
    )

    marker = json.loads(
        integrity.active_run_path(config).read_text()
    )

    assert marker["market"] == "all"
    assert marker["bootstrap_only"] is False


def test_legacy_marker_is_treated_as_full_run(config):
    marker = integrity.active_run_path(config)

    integrity.atomic_json(
        marker,
        {
            "version": 1,
            "run_id": "legacy",
            "market": "all",
            "status": "running",
        },
    )

    before = marker.read_bytes()

    with pytest.raises(
        RuntimeError,
        match="INTERRUPTED_RUN_BOOTSTRAP_MISMATCH",
    ):
        integrity.begin_run(
            config, "all", bootstrap_only=True
        )

    assert marker.read_bytes() == before


def test_corrupt_marker_is_not_overwritten(config):
    marker = integrity.active_run_path(config)

    integrity.atomic_json(
        marker,
        {"version": 1, "market": "all"},
    )

    before = marker.read_bytes()

    with pytest.raises(
        ValueError,
        match="INVALID_ACTIVE_RUN_MARKER",
    ):
        integrity.begin_run(config, "all")

    assert marker.read_bytes() == before


def test_invalid_market_creates_no_marker(config):
    with pytest.raises(
        ValueError,
        match="INVALID_RUN_MARKET",
    ):
        integrity.begin_run(config, "UNKNOWN")

    assert not integrity.active_run_path(config).exists()
