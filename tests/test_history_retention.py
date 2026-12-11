import json
from datetime import datetime, timedelta, timezone

from etf_engine.services.holdings_history import HoldingsHistoryService
from etf_engine.services.history_retention import prune_history


def test_history_retention(tmp_path):
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    clock = [now]

    service = HoldingsHistoryService(
        history_dir=tmp_path,
        clock=lambda: clock[0],
    )

    def record(etf_id, age, weight):
        clock[0] = now - timedelta(days=age)
        return service.record(etf_id, [{
            "holding_symbol": "TEST",
            "weight": weight,
            "source": "test",
        }])

    old = record("US-TEST", 180, 0.1)
    record("US-TEST", 150, 0.2)
    baseline = record("US-TEST", 100, 0.3)
    record("US-TEST", 60, 0.4)
    latest = record("US-TEST", 10, 0.5)
    record("US-TEST", 1, 0.5)

    record("TW-TEST", 200, 0.1)
    record("TW-TEST", 150, 0.2)

    record("US-STATIC", 200, 0.8)
    record("US-STATIC", 1, 0.8)

    def read(name):
        return json.loads(
            (tmp_path / name).read_text()
        )

    before = read("observations.json")
    index_before = read("snapshot_index.json")

    preview = prune_history(tmp_path, now=now)

    assert preview["applied"] is False
    assert preview["snapshots_removed"] == 2
    assert read("observations.json") == before

    result = prune_history(
        tmp_path, now=now, apply=True
    )

    assert result["snapshots_removed"] == 2

    index = read("snapshot_index.json")
    observations = read("observations.json")
    manifest = read("manifest.json")

    for etf_id, entry in index["etfs"].items():
        original = index_before["etfs"][etf_id]

        assert entry["current"] == original["current"]
        assert entry["previous"] == original["previous"]

        for snapshot in entry["snapshots"]:
            assert (
                tmp_path / snapshot["path"]
            ).is_file()

    for row in observations["observations"]:
        assert (
            tmp_path / "snapshots"
            / (row["snapshot_id"] + ".json")
        ).is_file()

    assert not (
        tmp_path / "snapshots"
        / (old["snapshot_id"] + ".json")
    ).exists()

    for item in (baseline, latest):
        assert (
            tmp_path / "snapshots"
            / (item["snapshot_id"] + ".json")
        ).is_file()

    assert manifest["observation_count"] == len(
        observations["observations"]
    )

    assert manifest["snapshot_count"] == sum(
        len(e["snapshots"])
        for e in index["etfs"].values()
    )

    second = prune_history(
        tmp_path, now=now, apply=True
    )

    assert second["observations_removed"] == 0
    assert second["snapshots_removed"] == 0
