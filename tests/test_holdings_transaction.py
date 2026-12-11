import json

import pytest

from etf_engine.services.holdings_history import (
    HoldingsHistoryService,
)


def holdings(weight=0.5):
    return [
        {
            "holding_symbol": "2330",
            "weight": weight,
            "source": "offline-test",
        }
    ]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "failed_filename",
    [
        "observations.json",
        "snapshot_index.json",
        "manifest.json",
    ],
)
def test_interrupted_transaction_can_be_recovered(
    tmp_path, monkeypatch, failed_filename
):
    service = HoldingsHistoryService(history_dir=tmp_path)
    service.record("TW-0050", holdings())

    original_write = service._write_atomic

    def fail_selected(path, data):
        if path.name == failed_filename:
            raise OSError("simulated interrupted transaction")
        original_write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(service, "_write_atomic", fail_selected)

        with pytest.raises(OSError, match="interrupted"):
            service.record("TW-0050", holdings(0.6))

    assert service.transaction_path.exists()

    recovered = HoldingsHistoryService(history_dir=tmp_path)

    assert recovered.recover_pending_transaction() is True
    assert recovered.recover_pending_transaction() is False

    observations = read(tmp_path / "observations.json")
    index = read(tmp_path / "snapshot_index.json")
    manifest = read(tmp_path / "manifest.json")

    rows = observations["observations"]
    entry = index["etfs"]["TW-0050"]

    assert len(rows) == 2
    assert len(entry["snapshots"]) == 2
    assert entry["current"] == rows[-1]["snapshot_id"]
    assert entry["previous"] == rows[0]["snapshot_id"]

    assert manifest["observation_count"] == 2
    assert manifest["snapshot_count"] == 2
    assert manifest["etf_count"] == 1

    assert not recovered.transaction_path.exists()

    for row in rows:
        snapshot = read(
            tmp_path / "snapshots" /
            f"{row['snapshot_id']}.json"
        )
        assert snapshot["content_sha256"] == row["content_sha256"]


def test_successful_transaction_leaves_no_journal(tmp_path):
    service = HoldingsHistoryService(history_dir=tmp_path)
    service.record("TW-0050", holdings())

    assert not service.transaction_path.exists()
    assert service.recover_pending_transaction() is False


def test_invalid_journal_does_not_overwrite_history(tmp_path):
    service = HoldingsHistoryService(history_dir=tmp_path)
    service.record("TW-0050", holdings())

    names = [
        "observations.json",
        "snapshot_index.json",
        "manifest.json",
    ]

    original = {
        name: (tmp_path / name).read_bytes()
        for name in names
    }

    service.transaction_path.write_text(
        json.dumps({
            "transaction_version": 1,
            "documents": {
                "observations.json": {},
                "unexpected.json": {},
            },
        }),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="INVALID_HOLDINGS_TRANSACTION_DOCUMENTS",
    ):
        service.recover_pending_transaction()

    assert service.transaction_path.exists()

    for name in names:
        assert (tmp_path / name).read_bytes() == original[name]


def test_replay_before_next_record_preserves_observations(
    tmp_path, monkeypatch
):
    service = HoldingsHistoryService(history_dir=tmp_path)
    service.record("TW-0050", holdings())

    original_write = service._write_atomic

    def fail_manifest(path, data):
        if path.name == "manifest.json":
            raise OSError("manifest interrupted")
        original_write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(service, "_write_atomic", fail_manifest)

        with pytest.raises(OSError):
            service.record("TW-0050", holdings(0.6))

    restarted = HoldingsHistoryService(history_dir=tmp_path)
    restarted.record("TW-0050", holdings(0.7))

    observations = read(tmp_path / "observations.json")
    manifest = read(tmp_path / "manifest.json")

    rows = observations["observations"]

    assert len(rows) == 3
    assert len({
        row["observation_id"] for row in rows
    }) == 3
    assert manifest["observation_count"] == 3
    assert manifest["snapshot_count"] == 3
    assert not restarted.transaction_path.exists()
