"""Recover interrupted local updates and block unsafe publication."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from uuid import uuid4


def atomic_json(path, value):
    payload = json.dumps(
        value,
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    ) + "\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(
        f".{path.name}.{uuid4().hex}.tmp"
    )

    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary, path)

        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def history_directory(config):
    return (
        config.normalized_dir.parent
        / "history"
        / "holdings"
    )


def checkpoint_path(config):
    return config.state_dir / ".pending_run_checkpoint.json"


def active_run_path(config):
    return config.state_dir / ".active_run.json"


def checkpoint_targets(config):
    return {
        "metrics": config.normalized_dir / "metrics" / "latest.json",
        "bootstrap": config.state_dir / "bootstrap.json",
        "coverage": config.state_dir / "holdings_coverage.json",
        "last_run": config.state_dir / "last_run.json",
    }


def pending_holdings_paths(config):
    directory = config.normalized_dir / "holdings"

    return sorted(
        directory.glob(".*.pending_update.json")
    )


def pending_transactions(config):
    paths = pending_holdings_paths(config)

    for path in (
        history_directory(config) / ".pending_transaction.json",
        checkpoint_path(config),
        active_run_path(config),
    ):
        if path.exists():
            paths.append(path)

    return paths


def assert_publication_ready(config):
    pending = pending_transactions(config)

    if pending:
        raise RuntimeError(
            "UNFINISHED_ENGINE_TRANSACTION: "
            + ", ".join(str(path) for path in pending)
        )


def recover_holdings(config):
    from etf_engine.services.holding_service import HoldingService
    from etf_engine.services.holdings_history import HoldingsHistoryService

    history = HoldingsHistoryService(
        history_dir=history_directory(config)
    )

    service = HoldingService(history=history)

    paths = pending_holdings_paths(config)
    ids = []

    # Validate all journal identities before replay.
    for path in paths:
        match = re.fullmatch(
            r"\.([A-Za-z0-9_-]+)\.pending_update\.json",
            path.name,
        )

        if not match:
            raise ValueError(
                f"INVALID_HOLDINGS_JOURNAL_NAME: {path.name}"
            )

        etf_id = match.group(1)

        if service._pending_path(etf_id) != path:
            raise RuntimeError("HOLDINGS_RECOVERY_PATH_MISMATCH")

        ids.append(etf_id)

    history.recover_pending_transaction()

    recovered = []

    for etf_id in ids:
        if service.recover_pending_update(etf_id):
            recovered.append(etf_id)

    return recovered


def validate_checkpoint(document):
    required = {
        "metrics": list,
        "bootstrap": dict,
        "coverage": dict,
        "last_run": dict,
    }

    if (
        not isinstance(document, dict)
        or set(document) not in (
            {"version", "documents"},
            {"version", "documents", "run_id"},
        )
        or document.get("version") != 1
    ):
        raise ValueError("INVALID_RUN_CHECKPOINT")

    if "run_id" in document and (
        not isinstance(document["run_id"], str)
        or not document["run_id"]
    ):
        raise ValueError("INVALID_CHECKPOINT_RUN_ID")

    documents = document["documents"]

    if (
        not isinstance(documents, dict)
        or set(documents) != set(required)
        or not all(
            isinstance(documents[key], kind)
            for key, kind in required.items()
        )
        or documents["last_run"].get("published") is not False
    ):
        raise ValueError("INVALID_RUN_CHECKPOINT_DOCUMENTS")

    if "run_id" in document and (
        documents["last_run"].get("run_id")
        != document["run_id"]
    ):
        raise ValueError("CHECKPOINT_STATE_RUN_ID_MISMATCH")

    json.dumps(documents, allow_nan=False)

    return documents


def recover_checkpoint(config):
    path = checkpoint_path(config)

    if not path.exists():
        return False

    document = json.loads(
        path.read_text(encoding="utf-8")
    )

    documents = validate_checkpoint(document)

    marker = active_run_path(config)

    if marker.exists():
        active = json.loads(
            marker.read_text(encoding="utf-8")
        )

        if (
            not isinstance(active, dict)
            or not isinstance(active.get("run_id"), str)
            or not active["run_id"]
        ):
            raise ValueError("INVALID_ACTIVE_RUN_MARKER")

        if "run_id" not in document:
            raise RuntimeError(
                "UNBOUND_LEGACY_CHECKPOINT"
            )

        if active["run_id"] != document["run_id"]:
            raise RuntimeError(
                "CHECKPOINT_ACTIVE_RUN_ID_MISMATCH"
            )

    for key, target in checkpoint_targets(config).items():
        atomic_json(target, documents[key])

    # Clear the run marker before the checkpoint.
    # A crash between these operations is safely replayable.
    active_run_path(config).unlink(missing_ok=True)
    path.unlink()

    return True


def commit_checkpoint(config, documents):
    path = checkpoint_path(config)

    if path.exists():
        raise RuntimeError("RUN_CHECKPOINT_ALREADY_PENDING")

    document = {
        "version": 1,
        "documents": documents,
    }

    marker = active_run_path(config)

    if marker.exists():
        active = json.loads(
            marker.read_text(encoding="utf-8")
        )

        if (
            not isinstance(active, dict)
            or not isinstance(active.get("run_id"), str)
            or not active["run_id"]
        ):
            raise ValueError("INVALID_ACTIVE_RUN_MARKER")

        run_id = active["run_id"]

        supplied_id = documents["last_run"].get("run_id")

        if supplied_id is not None and supplied_id != run_id:
            raise RuntimeError(
                "CHECKPOINT_COMMIT_RUN_ID_MISMATCH"
            )

        document["run_id"] = run_id
        documents["last_run"]["run_id"] = run_id

    validate_checkpoint(document)
    atomic_json(path, document)
    recover_checkpoint(config)


def begin_run(config, market, *, bootstrap_only=False):
    if market not in {"all", "TW", "US"}:
        raise ValueError("INVALID_RUN_MARKET")

    if not isinstance(bootstrap_only, bool):
        raise ValueError("INVALID_BOOTSTRAP_MODE")

    if checkpoint_path(config).exists():
        raise RuntimeError("RUN_CHECKPOINT_ALREADY_PENDING")

    marker = active_run_path(config)

    if marker.exists():
        previous = json.loads(
            marker.read_text(encoding="utf-8")
        )

        if (
            not isinstance(previous, dict)
            or previous.get("version") != 1
            or previous.get("status") != "running"
            or previous.get("market") not in {
                "all", "TW", "US"
            }
            or not isinstance(
                previous.get("run_id"), str
            )
            or not previous["run_id"]
            or not isinstance(
                previous.get("bootstrap_only", False),
                bool,
            )
        ):
            raise ValueError("INVALID_ACTIVE_RUN_MARKER")

        previous_market = previous["market"]

        if market != "all" and market != previous_market:
            raise RuntimeError(
                "INTERRUPTED_RUN_SCOPE_MISMATCH"
            )

        if (
            bootstrap_only
            and not previous.get("bootstrap_only", False)
        ):
            raise RuntimeError(
                "INTERRUPTED_RUN_BOOTSTRAP_MISMATCH"
            )

    run_id = uuid4().hex

    atomic_json(
        marker,
        {
            "version": 1,
            "run_id": run_id,
            "market": market,
            "bootstrap_only": bootstrap_only,
            "status": "running",
        },
    )

    return run_id


def recover_before_run(config):
    recovered_holdings = recover_holdings(config)
    recovered_checkpoint = recover_checkpoint(config)

    return {
        "holdings": recovered_holdings,
        "checkpoint": recovered_checkpoint,
        "interrupted_run": active_run_path(config).exists(),
    }
