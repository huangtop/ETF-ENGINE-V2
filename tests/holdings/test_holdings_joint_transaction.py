import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from etf_engine.services import holding_service
from etf_engine.services.holding_service import HoldingService
from etf_engine.services.holdings_history import HoldingsHistoryService


ETF_ID = "TW-0050"


def rows(weight=0.5):
    return [{
        "holding_symbol": "2330",
        "weight": weight,
        "source": "offline-test",
    }]


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(
        holding_service,
        "settings",
        SimpleNamespace(
            normalized_dir=tmp_path / "normalized",
        ),
    )

    return HoldingService(
        history=HoldingsHistoryService(
            history_dir=tmp_path / "history",
        )
    )


def commit(service, weight=0.5):
    service._commit_update(
        ETF_ID,
        rows(weight),
        provider_generated_at=None,
        provider_as_of="2026-12-01",
        coverage="top_holdings_only",
    )


def observations(service):
    path = service.history.history_dir / "observations.json"

    if not path.exists():
        return []

    return json.loads(
        path.read_text(encoding="utf-8")
    )["observations"]


def test_joint_transaction_success(service):
    commit(service)

    assert service.load(ETF_ID) == rows()
    assert len(observations(service)) == 1
    assert not service._pending_path(ETF_ID).exists()


def test_cache_failure_does_not_append_history(
    service, monkeypatch
):
    commit(service)

    def fail(*args, **kwargs):
        raise OSError("cache interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_write_cache_atomic", fail)

        with pytest.raises(OSError, match="cache interrupted"):
            commit(service, 0.6)

    assert service.load(ETF_ID) == rows()
    assert len(observations(service)) == 1
    assert service._pending_path(ETF_ID).exists()

    assert service.recover_pending_update(ETF_ID) is True
    assert service.load(ETF_ID) == rows(0.6)
    assert len(observations(service)) == 2


def test_history_failure_after_cache_write(
    service, monkeypatch
):
    commit(service)

    def fail(*args, **kwargs):
        raise OSError("history interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(service.history, "record", fail)

        with pytest.raises(OSError, match="history interrupted"):
            commit(service, 0.6)

    assert service.load(ETF_ID) == rows(0.6)
    assert len(observations(service)) == 1
    assert service._pending_path(ETF_ID).exists()

    assert service.recover_pending_update(ETF_ID) is True
    assert len(observations(service)) == 2
    assert service.recover_pending_update(ETF_ID) is False


def test_interrupted_inner_history_transaction(
    service, monkeypatch
):
    commit(service)

    original = service.history._write_atomic

    def fail_manifest(path, document):
        if path.name == "manifest.json":
            raise OSError("manifest interrupted")

        original(path, document)

    with monkeypatch.context() as patch:
        patch.setattr(
            service.history,
            "_write_atomic",
            fail_manifest,
        )

        with pytest.raises(OSError, match="manifest interrupted"):
            commit(service, 0.6)

    assert service.history.transaction_path.exists()
    assert service._pending_path(ETF_ID).exists()

    assert service.recover_pending_update(ETF_ID) is True

    assert len(observations(service)) == 2
    assert service.load(ETF_ID) == rows(0.6)
    assert not service.history.transaction_path.exists()
    assert not service._pending_path(ETF_ID).exists()


def test_replay_after_journal_cleanup_failure(
    service, monkeypatch
):
    pending = service._pending_path(ETF_ID)
    original = Path.unlink

    def fail_cleanup(path, *args, **kwargs):
        if path == pending:
            raise OSError("cleanup interrupted")

        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_cleanup)

        with pytest.raises(OSError, match="cleanup interrupted"):
            commit(service)

    assert len(observations(service)) == 1
    assert pending.exists()

    assert service.recover_pending_update(ETF_ID) is True
    assert len(observations(service)) == 1
    assert not pending.exists()


def test_observation_id_conflict_is_rejected(service):
    history = service.history

    history.record(
        ETF_ID,
        rows(),
        observation_id="fixed-transaction",
    )

    with pytest.raises(
        ValueError,
        match="HOLDINGS_OBSERVATION_ID_CONFLICT",
    ):
        history.record(
            ETF_ID,
            rows(0.6),
            observation_id="fixed-transaction",
        )

    assert len(observations(service)) == 1


def test_invalid_update_journal_preserves_cache(service):
    commit(service)

    pending = service._pending_path(ETF_ID)
    pending.write_text(
        json.dumps({
            "transaction_version": 1,
            "etf_id": "WRONG-ID",
            "rows": rows(0.9),
        }),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="INVALID_HOLDINGS_UPDATE_JOURNAL",
    ):
        service.recover_pending_update(ETF_ID)

    assert service.load(ETF_ID) == rows()
    assert len(observations(service)) == 1
    assert pending.exists()
