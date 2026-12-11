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


def documents(run_id=None):
    state = {"published": False}

    if run_id is not None:
        state["run_id"] = run_id

    return {
        "metrics": [],
        "bootstrap": {},
        "coverage": {},
        "last_run": state,
    }


def journal(config, run_id):
    path = integrity.checkpoint_path(config)

    integrity.atomic_json(
        path,
        {
            "version": 1,
            "run_id": run_id,
            "documents": documents(run_id),
        },
    )

    return path


def test_begin_run_returns_marker_identity(config):
    run_id = integrity.begin_run(config, "all")

    marker = json.loads(
        integrity.active_run_path(config).read_text()
    )

    assert run_id == marker["run_id"]
    assert run_id


def test_restart_generates_new_identity(config):
    first = integrity.begin_run(config, "all")
    second = integrity.begin_run(config, "all")

    assert first != second


def test_matching_checkpoint_recovery(config):
    run_id = integrity.begin_run(config, "all")
    path = journal(config, run_id)

    assert integrity.recover_checkpoint(config)

    assert not path.exists()
    assert not integrity.active_run_path(config).exists()

    saved = json.loads(
        integrity.checkpoint_targets(config)[
            "last_run"
        ].read_text()
    )

    assert saved["run_id"] == run_id

    integrity.assert_publication_ready(config)


def test_mismatched_checkpoint_preserves_files(config):
    active_id = integrity.begin_run(config, "all")
    path = journal(config, "old-run")

    marker = integrity.active_run_path(config)
    before = marker.read_bytes()
    journal_before = path.read_bytes()

    targets = integrity.checkpoint_targets(config)

    for target in targets.values():
        integrity.atomic_json(
            target, {"original": True}
        )

    with pytest.raises(
        RuntimeError,
        match="CHECKPOINT_ACTIVE_RUN_ID_MISMATCH",
    ):
        integrity.recover_checkpoint(config)

    assert marker.read_bytes() == before
    assert path.read_bytes() == journal_before

    for target in targets.values():
        assert json.loads(target.read_text()) == {
            "original": True
        }

    assert active_id != "old-run"

    with pytest.raises(RuntimeError):
        integrity.assert_publication_ready(config)


def test_old_pipeline_cannot_commit_new_run(config):
    first = integrity.begin_run(config, "all")
    second = integrity.begin_run(config, "all")

    assert first != second

    with pytest.raises(
        RuntimeError,
        match="CHECKPOINT_COMMIT_RUN_ID_MISMATCH",
    ):
        integrity.commit_checkpoint(
            config, documents(first)
        )

    assert not integrity.checkpoint_path(config).exists()

    marker = json.loads(
        integrity.active_run_path(config).read_text()
    )

    assert marker["run_id"] == second


def test_checkpoint_can_replay_after_marker_removed(config):
    run_id = integrity.begin_run(config, "all")
    path = journal(config, run_id)

    integrity.active_run_path(config).unlink()

    assert integrity.recover_checkpoint(config)
    assert not path.exists()

    assert not integrity.recover_checkpoint(config)


def test_legacy_checkpoint_with_marker_rejected(config):
    integrity.begin_run(config, "all")

    path = integrity.checkpoint_path(config)

    integrity.atomic_json(
        path,
        {
            "version": 1,
            "documents": documents(),
        },
    )

    with pytest.raises(
        RuntimeError,
        match="UNBOUND_LEGACY_CHECKPOINT",
    ):
        integrity.recover_checkpoint(config)

    assert path.exists()
    assert integrity.active_run_path(config).exists()


def test_legacy_checkpoint_without_marker_recovers(config):
    path = integrity.checkpoint_path(config)

    integrity.atomic_json(
        path,
        {
            "version": 1,
            "documents": documents(),
        },
    )

    assert integrity.recover_checkpoint(config)
    assert not path.exists()


def test_checkpoint_state_identity_mismatch(config):
    run_id = integrity.begin_run(config, "all")

    path = integrity.checkpoint_path(config)

    integrity.atomic_json(
        path,
        {
            "version": 1,
            "run_id": run_id,
            "documents": documents("different-run"),
        },
    )

    with pytest.raises(
        ValueError,
        match="CHECKPOINT_STATE_RUN_ID_MISMATCH",
    ):
        integrity.recover_checkpoint(config)

    assert path.exists()
    assert integrity.active_run_path(config).exists()


def test_commit_persists_run_identity(config):
    run_id = integrity.begin_run(config, "all")

    integrity.commit_checkpoint(
        config, documents(run_id)
    )

    state = json.loads(
        integrity.checkpoint_targets(config)[
            "last_run"
        ].read_text()
    )

    assert state["run_id"] == run_id
    assert state["published"] is False

    integrity.assert_publication_ready(config)
