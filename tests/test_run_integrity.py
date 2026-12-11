import json
from types import SimpleNamespace

import pytest

from etf_engine.services import run_integrity as integrity
from etf_engine.services import holding_service
from etf_engine.services.holding_service import HoldingService
from etf_engine.services.holdings_history import HoldingsHistoryService


@pytest.fixture
def config(tmp_path, monkeypatch):
    config = SimpleNamespace(
        normalized_dir=tmp_path / "normalized",
        state_dir=tmp_path / "state",
        public_dir=tmp_path / "public",
    )

    monkeypatch.setattr(
        holding_service, "settings", config
    )

    return config


def documents():
    return {
        "metrics": [{
            "etf_id": "US-SPY",
            "metric_code": "return_1y",
            "value": 0.1,
        }],
        "bootstrap": {"cursor_by_market": {"US": "US-SPY"}},
        "coverage": {"US": {"total": 1}},
        "last_run": {"published": False, "processed": 1},
    }


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_clean_state_allows_publication(config):
    integrity.assert_publication_ready(config)


def test_active_run_blocks_publication(config):
    integrity.begin_run(config, "all")

    with pytest.raises(
        RuntimeError, match="UNFINISHED_ENGINE_TRANSACTION"
    ):
        integrity.assert_publication_ready(config)


def test_checkpoint_success(config):
    run_id = integrity.begin_run(config, "all")
    assert isinstance(run_id, str)
    assert run_id
    integrity.commit_checkpoint(config, documents())

    expected = documents()
    expected["last_run"]["run_id"] = run_id

    for key, path in integrity.checkpoint_targets(config).items():
        assert read(path) == expected[key]

    assert not integrity.checkpoint_path(config).exists()
    assert not integrity.active_run_path(config).exists()
    integrity.assert_publication_ready(config)


@pytest.mark.parametrize(
    "filename",
    ["latest.json", "bootstrap.json",
     "holdings_coverage.json", "last_run.json"],
)
def test_checkpoint_interruption_and_replay(
    config, monkeypatch, filename
):
    run_id = integrity.begin_run(config, "all")
    assert isinstance(run_id, str)
    assert run_id

    original = integrity.atomic_json

    def fail(path, value):
        if path.name == filename:
            raise OSError("simulated interruption")
        original(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(integrity, "atomic_json", fail)

        with pytest.raises(OSError):
            integrity.commit_checkpoint(config, documents())

    assert integrity.checkpoint_path(config).exists()

    with pytest.raises(RuntimeError):
        integrity.assert_publication_ready(config)

    assert integrity.recover_checkpoint(config) is True

    expected = documents()
    expected["last_run"]["run_id"] = run_id

    for key, path in integrity.checkpoint_targets(config).items():
        assert read(path) == expected[key]

    assert integrity.recover_checkpoint(config) is False
    integrity.assert_publication_ready(config)


def test_invalid_checkpoint_preserves_previous_metrics(config):
    target = integrity.checkpoint_targets(config)["metrics"]
    integrity.atomic_json(target, [{"old": True}])
    before = target.read_bytes()

    integrity.atomic_json(
        integrity.checkpoint_path(config),
        {
            "version": 1,
            "documents": {
                "../../unexpected.json": {},
            },
        },
    )

    with pytest.raises(ValueError):
        integrity.recover_checkpoint(config)

    assert target.read_bytes() == before
    assert integrity.checkpoint_path(config).exists()


def test_checkpoint_rejects_published_state(config):
    payload = documents()
    payload["last_run"]["published"] = True

    with pytest.raises(ValueError):
        integrity.commit_checkpoint(config, payload)

    assert not integrity.checkpoint_path(config).exists()


def test_interrupted_run_without_checkpoint_remains_blocked(config):
    integrity.begin_run(config, "TW")

    result = integrity.recover_before_run(config)

    assert result["interrupted_run"] is True
    assert result["checkpoint"] is False

    with pytest.raises(RuntimeError):
        integrity.assert_publication_ready(config)


def test_global_recovery_includes_unscheduled_etf(
    config, monkeypatch
):
    history = HoldingsHistoryService(
        history_dir=integrity.history_directory(config)
    )
    service = HoldingService(history=history)

    etf_id = "US-UNSCHEDULED"
    rows = [{
        "holding_symbol": "TEST",
        "weight": 0.5,
        "source": "offline",
    }]

    def fail(*args, **kwargs):
        raise OSError("interrupted cache")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_write_cache_atomic", fail)

        with pytest.raises(OSError):
            service._commit_update(
                etf_id,
                rows,
                provider_generated_at=None,
                provider_as_of="2026-12-01",
                coverage="top_holdings_only",
            )

    with pytest.raises(RuntimeError):
        integrity.assert_publication_ready(config)

    assert integrity.recover_holdings(config) == [etf_id]
    assert service.load(etf_id) == rows
    assert integrity.recover_holdings(config) == []

    observations = read(
        history.history_dir / "observations.json"
    )["observations"]

    assert len(observations) == 1
    integrity.assert_publication_ready(config)


def test_corrupt_holdings_journal_blocks_publication(config):
    directory = config.normalized_dir / "holdings"
    directory.mkdir(parents=True)

    pending = directory / ".US-SPY.pending_update.json"
    pending.write_text("{invalid", encoding="utf-8")

    with pytest.raises(RuntimeError):
        integrity.assert_publication_ready(config)

    with pytest.raises(ValueError):
        integrity.recover_holdings(config)

    assert pending.exists()
