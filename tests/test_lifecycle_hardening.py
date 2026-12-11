import json

import pytest

from etf_engine.services.holdings_history import HoldingsHistoryService
from etf_engine.services.sync_tw_entities import write_json


def test_tw_seed_invalid_payload_preserves_previous_file(tmp_path):
    path = tmp_path / "entities.json"
    original = [{"etf_id": "TW-0050"}]

    write_json(path, original)

    with pytest.raises(ValueError):
        write_json(path, [{"weight": float("nan")}])

    assert json.loads(path.read_text()) == original
    assert not list(tmp_path.glob("*.tmp"))


def test_immutable_snapshot_conflict_preserves_original(tmp_path):
    path = tmp_path / "snapshot.json"

    original = {
        "snapshot_id": "snapshot-1",
        "content_sha256": "original",
        "etf_id": "TW-0050",
        "holdings": [{"holding_symbol": "2330", "weight": 0.5}],
    }

    HoldingsHistoryService._write_immutable(path, original)
    HoldingsHistoryService._write_immutable(path, original)

    conflicting = dict(original)
    conflicting["holdings"] = [
        {"holding_symbol": "2330", "weight": 0.9}
    ]

    with pytest.raises(ValueError, match="IMMUTABLE_SNAPSHOT_CONFLICT"):
        HoldingsHistoryService._write_immutable(path, conflicting)

    assert json.loads(path.read_text()) == original
    assert not list(tmp_path.glob("*.tmp"))


def test_immutable_snapshot_invalid_payload_creates_no_file(tmp_path):
    path = tmp_path / "snapshot.json"

    with pytest.raises(ValueError):
        HoldingsHistoryService._write_immutable(
            path, {"weight": float("nan")}
        )

    assert not path.exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_immutable_snapshot_corruption_is_not_silently_ignored(tmp_path):
    path = tmp_path / "snapshot.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        HoldingsHistoryService._write_immutable(
            path,
            {"snapshot_id": "snapshot-1"},
        )

    assert path.read_text(encoding="utf-8") == "{"
