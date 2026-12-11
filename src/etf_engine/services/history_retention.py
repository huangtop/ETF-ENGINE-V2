from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from etf_engine.services.holdings_history import (
    HoldingsHistoryService,
    isoformat_z,
)
from etf_engine.settings import settings


def prune_history(
    history_dir: Path | None = None,
    *,
    days: int = 90,
    apply: bool = False,
    now: datetime | None = None,
) -> dict:
    if days < 1:
        raise ValueError("days must be positive")

    root = history_dir or settings.root / "data/history/holdings"
    service = HoldingsHistoryService(history_dir=root)
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)

    obs_path = root / "observations.json"
    idx_path = root / "snapshot_index.json"
    manifest_path = root / "manifest.json"

    if not obs_path.exists():
        return {"status": "no_history"}

    document = json.loads(obs_path.read_text())
    index = json.loads(idx_path.read_text())
    manifest = json.loads(manifest_path.read_text())

    observations = document["observations"]
    grouped = defaultdict(list)

    def timestamp(row):
        return datetime.fromisoformat(
            row["observed_at"].replace("Z", "+00:00")
        )

    for row in observations:
        grouped[row["etf_id"]].append(row)

    keep_ids = set()

    for rows in grouped.values():
        recent = [r for r in rows if timestamp(r) >= cutoff]
        changes = [r for r in rows if r.get("content_changed")]
        old_changes = [
            r for r in changes if timestamp(r) < cutoff
        ]

        retained = (
            recent
            + rows[-1:]
            + changes[-2:]
            + old_changes[-1:]
        )

        keep_ids.update(
            r["observation_id"] for r in retained
        )

    retained = [
        r for r in observations
        if r["observation_id"] in keep_ids
    ]

    references = defaultdict(set)

    for row in retained:
        references[row["etf_id"]].add(row["snapshot_id"])

    removed = set()
    protected = set()

    for etf_id, entry in index["etfs"].items():
        required = references[etf_id].copy()

        required.update(
            entry[k] for k in ("current", "previous")
            if entry.get(k)
        )

        known = {
            s["snapshot_id"] for s in entry["snapshots"]
        }

        if not required <= known:
            raise ValueError(f"{etf_id}: missing snapshot index")

        kept = []

        for snapshot in entry["snapshots"]:
            sid = snapshot["snapshot_id"]

            if sid in required:
                kept.append(snapshot)
                protected.add(sid)
            else:
                removed.add(sid)

        entry["snapshots"] = kept

    if not set(references) <= set(index["etfs"]):
        raise ValueError("Missing ETF index")

    for sid in protected:
        if not (root / "snapshots" / f"{sid}.json").is_file():
            raise ValueError(f"Missing retained snapshot: {sid}")

    removed -= protected

    paths = [
        root / "snapshots" / f"{sid}.json"
        for sid in sorted(removed)
    ]

    result = {
        "retention_days": days,
        "cutoff": isoformat_z(cutoff),
        "observations_before": len(observations),
        "observations_after": len(retained),
        "observations_removed": len(observations) - len(retained),
        "snapshots_removed": len(paths),
        "snapshot_mib_removed": round(
            sum(p.stat().st_size for p in paths if p.exists())
            / 1048576, 2
        ),
        "applied": apply,
    }

    if apply and (
        result["observations_removed"] or paths
    ):
        document["observations"] = retained
        index["updated_at"] = isoformat_z(now)

        manifest.update({
            "updated_at": isoformat_z(now),
            "observation_count": len(retained),
            "snapshot_count": sum(
                len(e["snapshots"])
                for e in index["etfs"].values()
            ),
            "etf_count": len(index["etfs"]),
        })

        service._write_atomic(obs_path, document)
        service._write_atomic(idx_path, index)
        service._write_atomic(manifest_path, manifest)

        for path in paths:
            path.unlink(missing_ok=True)

    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    print(json.dumps(
        prune_history(days=args.days, apply=args.apply),
        indent=2,
    ))
