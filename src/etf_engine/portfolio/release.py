import hashlib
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


def verify_release(root):
    root = Path(root)
    public = root / "data/public"

    run_id, as_of = verify_identity(root)

    payload = read_json(
        public / "portfolio/recommendations.json"
    )

    validate_payload(payload)

    if (
        payload["run_id"],
        payload["as_of"],
    ) != (run_id, as_of):
        raise ValueError("PORTFOLIO_IDENTITY_MISMATCH")

    api = read_json(
        public / "api_manifest.json"
    )

    expected = make_descriptor(public, payload)

    if api.get("portfolio_recommendations") != expected:
        raise ValueError("PORTFOLIO_DESCRIPTOR_MISMATCH")

    verify_holdings(public, payload, api)

    return payload


def publish(root):
    root = Path(root)
    public = root / "data/public"

    identity = verify_identity(root)

    api_path = public / "api_manifest.json"

    api_raw = api_path.read_bytes()
    api = json.loads(api_raw)

    if api.get("cache_strategy") != "content_sha256":
        raise ValueError("UNSUPPORTED_CACHE_STRATEGY")

    payload = generate(root)

    validate_payload(payload)

    if (
        payload["run_id"],
        payload["as_of"],
    ) != identity:
        raise ValueError("GENERATED_IDENTITY_MISMATCH")

    verify_holdings(public, payload, api)

    if verify_identity(root) != identity:
        raise RuntimeError("PUBLIC_IDENTITY_CHANGED")

    if api_path.read_bytes() != api_raw:
        raise RuntimeError("API_MANIFEST_CHANGED")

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

    payload = publish(Path.cwd())

    print("PORTFOLIO RELEASE: PASS")
    print("RUN ID:", payload["run_id"])
    print("AS OF:", payload["as_of"])
    print("READY:", payload["ready_count"], "/ 18")
    print("UNAVAILABLE:", payload["unavailable_count"])
