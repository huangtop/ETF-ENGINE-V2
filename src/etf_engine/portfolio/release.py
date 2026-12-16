import hashlib
from copy import deepcopy
import os
from datetime import date
import json
from pathlib import Path

from .publisher import (
    generate,
    validate_payload,
    atomic_write_json,
)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify_identity(root):
    root = Path(root)
    public = root / "data/public"

    state = read_json(
        root / "data/state/last_run.json"
    )

    quality = read_json(
        public / "data_quality.json"
    )

    manifest = read_json(
        public / "manifest.json"
    )

    identity = (
        state["run_id"],
        state["run_date"],
    )

    if not all(
        isinstance(value, str) and value
        for value in identity
    ):
        raise ValueError("INVALID_RUN_IDENTITY")

    if (
        quality["run_id"],
        quality["run_date"],
    ) != identity:
        raise ValueError("PUBLIC_QUALITY_IDENTITY_MISMATCH")

    if (
        manifest["data_quality"]["run_id"],
        manifest["data_quality"]["run_date"],
    ) != identity:
        raise ValueError("PUBLIC_MANIFEST_IDENTITY_MISMATCH")

    return identity


def make_descriptor(public, payload):
    path = public / "portfolio/recommendations.json"

    raw = path.read_bytes()

    return {
        "path": path.relative_to(public).as_posix(),
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "schema_version": payload["schema_version"],
        "model_version": payload["model_version"],
        "run_id": payload["run_id"],
        "as_of": payload["as_of"],
    }


def snapshot_descriptor(public, payload):
    path = public / "portfolio/quarterly_snapshot.json"
    raw = path.read_bytes()

    return {
        "path": path.relative_to(public).as_posix(),
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "schema_version": payload["schema_version"],
        "model_version": payload["model_version"],
        "run_id": payload["run_id"],
        "as_of": payload["as_of"],
    }


def read_quarterly_snapshot(public, api):
    path = public / "portfolio/quarterly_snapshot.json"

    if not path.exists():
        if "portfolio_quarterly_snapshot" in api:
            raise ValueError("QUARTERLY_SNAPSHOT_MISSING")
        return None

    payload = read_json(path)
    validate_payload(payload)

    if api.get("portfolio_quarterly_snapshot") != snapshot_descriptor(
        public, payload
    ):
        raise ValueError("QUARTERLY_SNAPSHOT_DESCRIPTOR_MISMATCH")

    return payload


def verify_holdings(public, payload, api):
    details = api["etf_details"]

    for portfolio in payload["portfolios"]:
        if portfolio["status"] != "ready":
            continue

        for holding in portfolio["holdings"]:
            asset = holding["etf_id"]

            if asset not in details:
                raise ValueError(
                    "HOLDING_NOT_IN_PUBLIC_MANIFEST:" + asset
                )

            path = public / "etf" / (asset + ".json")

            raw = path.read_bytes()

            descriptor = details[asset]

            if descriptor["path"] != (
                path.relative_to(public).as_posix()
            ):
                raise ValueError("DETAIL_PATH_MISMATCH")

            if descriptor["bytes"] != len(raw):
                raise ValueError("DETAIL_SIZE_MISMATCH")

            if descriptor["content_sha256"] != (
                hashlib.sha256(raw).hexdigest()
            ):
                raise ValueError("DETAIL_HASH_MISMATCH")

            item = json.loads(raw)

            if item["etf_id"] != asset:
                raise ValueError("HOLDING_ID_MISMATCH")

            if item["listing_market"] != portfolio["market"]:
                raise ValueError("HOLDING_MARKET_MISMATCH")

            if item["currency"] != portfolio["currency"]:
                raise ValueError("HOLDING_CURRENCY_MISMATCH")

            if item.get("active") is not True:
                raise ValueError("INACTIVE_HOLDING")

            if item.get("product_status") != "active":
                raise ValueError("INVALID_HOLDING_STATUS")


def quarter_key(value):
    d = date.fromisoformat(value)
    return d.year, (d.month - 1) // 3 + 1


def should_refresh(payload, as_of, force=False):
    if force or payload is None:
        return True

    if date.fromisoformat(payload["as_of"]) > date.fromisoformat(as_of):
        raise ValueError("PORTFOLIO_FUTURE_DATE")

    return quarter_key(payload["as_of"]) != quarter_key(as_of)


def quarantine_invalid_portfolios(public, payload, api):
    payload = deepcopy(payload)
    quality = read_json(public / "data_quality.json")
    entities = quality["entities"]

    for portfolio in payload["portfolios"]:
        if portfolio["status"] != "ready":
            continue

        reason = None

        for holding in portfolio["holdings"]:
            asset = holding["etf_id"]
            record = entities.get(asset)

            if not isinstance(record, dict):
                reason = "HOLDING_QUALITY_MISSING:" + asset
                break

            if record.get("status") == "failed":
                reason = "HOLDING_QUALITY_FAILED:" + asset
                break

            quality_reason = str(record.get("reason", "")).lower()

            if any(flag in quality_reason for flag in (
                "discontinuity",
                "corporate_action",
                "split",
                "untrusted",
            )):
                reason = "HOLDING_PRICE_REVIEW:" + asset
                break

            try:
                verify_holdings(
                    public,
                    {"portfolios": [{
                        **portfolio,
                        "holdings": [holding],
                    }]},
                    api,
                )
            except ValueError as exc:
                message = str(exc)

                if message.startswith((
                    "HOLDING_NOT_IN_PUBLIC_MANIFEST:",
                    "INACTIVE_HOLDING",
                    "INVALID_HOLDING_STATUS",
                )):
                    reason = "HOLDING_UNAVAILABLE:" + asset
                    break

                raise

        if reason:
            market = portfolio["market"]
            currency = portfolio["currency"]
            years = portfolio["years"]
            profile = portfolio["profile"]
            as_of = portfolio["as_of"]

            portfolio.clear()
            portfolio.update({
                "market": market,
                "currency": currency,
                "years": years,
                "profile": profile,
                "as_of": as_of,
                "status": "unavailable",
                "reason": reason,
                "holdings": [],
            })

    ready = sum(
        p["status"] == "ready"
        for p in payload["portfolios"]
    )

    payload["ready_count"] = ready
    payload["unavailable_count"] = 18 - ready
    payload["status"] = (
        "ready" if ready == 18
        else "partial" if ready
        else "unavailable"
    )

    validate_payload(payload)
    return payload


def verify_release(root):
    root = Path(root)
    public = root / "data/public"

    run_id, as_of = verify_identity(root)

    payload = read_json(
        public / "portfolio/recommendations.json"
    )

    validate_payload(payload)

    if date.fromisoformat(payload["as_of"]) > date.fromisoformat(as_of):
        raise ValueError("PORTFOLIO_FUTURE_DATE")

    if quarter_key(payload["as_of"]) != quarter_key(as_of):
        raise ValueError("PORTFOLIO_QUARTER_MISMATCH")

    api = read_json(
        public / "api_manifest.json"
    )

    expected = make_descriptor(public, payload)

    if api.get("portfolio_recommendations") != expected:
        raise ValueError("PORTFOLIO_DESCRIPTOR_MISMATCH")

    snapshot = read_quarterly_snapshot(public, api)

    if snapshot is None:
        raise ValueError("QUARTERLY_SNAPSHOT_MISSING")

    if (
        snapshot["run_id"],
        snapshot["as_of"],
    ) != (
        payload["run_id"],
        payload["as_of"],
    ):
        raise ValueError("QUARTERLY_IDENTITY_MISMATCH")

    expected_payload = quarantine_invalid_portfolios(
        public, snapshot, api
    )

    if payload != expected_payload:
        raise ValueError("QUARTERLY_PUBLIC_PAYLOAD_MISMATCH")

    verify_holdings(public, payload, api)

    return payload


def publish(root, force=False):
    root = Path(root)
    public = root / "data/public"

    identity = verify_identity(root)

    api_path = public / "api_manifest.json"

    api_raw = api_path.read_bytes()
    api = json.loads(api_raw)

    if api.get("cache_strategy") != "content_sha256":
        raise ValueError("UNSUPPORTED_CACHE_STRATEGY")

    path = public / "portfolio/recommendations.json"
    snapshot_path = public / "portfolio/quarterly_snapshot.json"

    previous = read_json(path) if path.exists() else None

    if previous is not None:
        validate_payload(previous)

        if api.get("portfolio_recommendations") != make_descriptor(
            public, previous
        ):
            raise ValueError("RETAINED_PORTFOLIO_DESCRIPTOR_MISMATCH")

    snapshot = read_quarterly_snapshot(public, api)

    # Migration from the original daily publication.
    if snapshot is None and previous is not None:
        snapshot = deepcopy(previous)

    refresh = should_refresh(snapshot, identity[1], force)

    if refresh:
        print("PORTFOLIO MODE: REOPTIMIZE")
        snapshot = generate(root)

        validate_payload(snapshot)

        if (
            snapshot["run_id"],
            snapshot["as_of"],
        ) != identity:
            raise ValueError("GENERATED_IDENTITY_MISMATCH")
    else:
        print("PORTFOLIO MODE: RETAIN QUARTERLY SNAPSHOT")

    payload = quarantine_invalid_portfolios(
        public, snapshot, api
    )

    verify_holdings(public, payload, api)

    if verify_identity(root) != identity:
        raise RuntimeError("PUBLIC_IDENTITY_CHANGED")

    if api_path.read_bytes() != api_raw:
        raise RuntimeError("API_MANIFEST_CHANGED")

    if refresh or not snapshot_path.exists():
        atomic_write_json(snapshot_path, snapshot)

    api["portfolio_quarterly_snapshot"] = snapshot_descriptor(
        public, snapshot
    )

    atomic_write_json(path, payload)

    api["portfolio_recommendations"] = (
        make_descriptor(public, payload)
    )

    atomic_write_json(api_path, api)

    return verify_release(root)


if __name__ == "__main__":
    from etf_engine.settings import settings
    from etf_engine.services.run_integrity import (
        assert_publication_ready,
    )

    assert_publication_ready(settings)

    payload = publish(
        Path.cwd(),
        force=os.environ.get("ETF_PORTFOLIO_FORCE_REFRESH") == "1",
    )

    print("PORTFOLIO RELEASE: PASS")
    print("RUN ID:", payload["run_id"])
    print("AS OF:", payload["as_of"])
    print("READY:", payload["ready_count"], "/ 18")
    print("UNAVAILABLE:", payload["unavailable_count"])
