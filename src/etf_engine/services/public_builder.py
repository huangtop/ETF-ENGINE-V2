import json
import hashlib
import shutil
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import numpy as np
import pandas as pd

from etf_engine.repository import SeedRepository, PriceRepository
from etf_engine.services.display_translations import (
    load_holding_translations,
    localize_holding,
)
from etf_engine.services.holding_service import HoldingService
from etf_engine.services.holdings_change_export import HoldingsChangeExporter
from etf_engine.services.release_guard import (
    ReleaseRejectedError,
    promote_candidate,
    validate_candidate,
)
from etf_engine.settings import settings
from etf_engine.services.research_policy import research_entities


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)

    content = json.dumps(
        data,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ) + chr(10)

    if path.exists() and path.read_text(
        encoding="utf-8"
    ) == content:
        return

    path.write_text(content, encoding="utf-8")


from etf_engine.services.performance_public import build_close_history_1y
from etf_engine.services.performance_public import (
    build_public_performance,
    performance_summary,
)


def _market_summary(item: dict) -> dict:
    """Return only fields required to search, filter, and rank a market."""
    keys = (
        "etf_id",
        "ticker",
        "quote_symbol",
        "listing_market",
        "currency",
        "active",
        "product_status",
        "asset_class",
        "management_style",
        "name",
        "name_en",
        "name_zh",
        "short_name",
        "short_name_en",
        "short_name_zh",
        "display_name",
        "display_short_name",
        "display_label",
        "bilingual_name",
        "classifications",
        "metrics",
        "latest_price",
        "bootstrap_status",
    )
    summary = {key: item.get(key) for key in keys}
    metrics = dict(summary.get("metrics") or {})
    trend = [
        row
        for row in item.get("trend", [])
        if isinstance(row, dict) and row.get("date") and row.get("value") is not None
    ]
    if len(trend) >= 2:
        latest = trend[-1]
        latest_date = datetime.fromisoformat(str(latest["date"])).date()
        candidates = [
            row
            for row in trend[:-1]
            if (latest_date - datetime.fromisoformat(str(row["date"])).date()).days >= 26
        ]
        if candidates:
            base = candidates[-1]
            age = (latest_date - datetime.fromisoformat(str(base["date"])).date()).days
            base_value = float(base["value"])
            if age <= 40 and base_value:
                metrics["total_return_1m"] = {
                    "value": round((float(latest["value"]) / base_value - 1) * 100, 4),
                    "unit": "percent",
                }
    summary["metrics"] = metrics
    if "performance" in item:
        summary["performance"] = performance_summary(
            item["performance"]
        )
    return summary


def _file_descriptor(path: Path, root: Path) -> dict:
    content = path.read_bytes()
    return {
        "path": path.relative_to(root).as_posix(),
        "content_sha256": hashlib.sha256(content).hexdigest(),
        "bytes": len(content),
    }


def _write_api_manifest(target_dir: Path, generated_at: str, payload: list[dict]) -> None:
    summaries = {
        market: _file_descriptor(target_dir / "summaries" / f"{market}.json", target_dir)
        for market in ("TW", "US")
    }
    details = {
        item["etf_id"]: _file_descriptor(
            target_dir / "etf" / f"{item['etf_id']}.json", target_dir
        )
        for item in payload
    }
    history_files = {
        path.stem: _file_descriptor(path, target_dir)
        for path in sorted((target_dir / "history" / "holdings").glob("*.json"))
        if path.stem not in {"manifest", "latest_changes"}
    }
    write_json(
        target_dir / "api_manifest.json",
        {
            "schema_version": "1.0",
            "generated_at": generated_at,
            "cache_strategy": "content_sha256",
            "market_summaries": summaries,
            "etf_details": details,
            "holdings_history": history_files,
        },
    )


def load_translations() -> dict[str, dict]:
    """Support either [{etf_id, name_zh}] or {etf_id: name_zh/dict} formats."""
    path = settings.seed_dir / "translations_zh.json"

    if not path.exists():
        return {}

    raw = json.loads(path.read_text(encoding="utf-8"))
    result = {}

    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict) or not row.get("etf_id"):
                continue
            result[row["etf_id"]] = {
                "name_zh": row.get("name_zh"),
                "short_name_zh": row.get("short_name_zh"),
            }
    elif isinstance(raw, dict):
        for etf_id, value in raw.items():
            if isinstance(value, str):
                result[etf_id] = {"name_zh": value}
            elif isinstance(value, dict):
                result[etf_id] = {
                    "name_zh": value.get("name_zh"),
                    "short_name_zh": value.get("short_name_zh"),
                }

    return result


def load_research_profiles() -> dict[str, dict]:
    path = settings.seed_dir / "research_profiles.json"
    if not path.exists():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {
        row["etf_id"]: {key: value for key, value in row.items() if key != "etf_id"}
        for row in rows
        if isinstance(row, dict) and row.get("etf_id")
    }


def _price_metadata(frame: pd.DataFrame, currency: str) -> tuple[dict, dict | None]:
    price_column = "adj_close" if "adj_close" in frame else "close"
    prices = frame[price_column].dropna()
    history = {
        "first_date": str(prices.index[0].date()),
        "last_date": str(prices.index[-1].date()),
        "observations": len(prices),
        "one_year_eligible": len(prices) >= 252,
        "status": "complete_1y" if len(prices) >= 252 else "insufficient_history",
    }
    if "volume" not in frame:
        return history, None

    volume = pd.to_numeric(frame["volume"], errors="coerce").dropna()
    if volume.empty:
        return history, None
    recent_volume = volume.iloc[-20:]
    aligned_prices = prices.reindex(recent_volume.index).dropna()
    aligned_volume = recent_volume.reindex(aligned_prices.index)
    average_volume = float(recent_volume.mean())
    latest_volume = float(volume.iloc[-1])
    average_dollar_volume = (
        float((aligned_prices * aligned_volume).mean()) if len(aligned_prices) else None
    )
    return history, {
        "as_of": str(volume.index[-1].date()),
        "latest_volume": round(latest_volume, 4),
        "average_volume_20d": round(average_volume, 4),
        "average_dollar_volume_20d": (
            round(average_dollar_volume, 4) if average_dollar_volume is not None else None
        ),
        "relative_volume_20d": (
            round(latest_volume / average_volume, 4) if average_volume else None
        ),
        "currency": currency,
        "volume_unit": "shares",
        "observation_count": len(recent_volume),
    }


def _render_public(
    target_dir: Path,
    baseline_dir: Path,
    holdings_updated_ids_override: set[str] | None = None,
    preserve_existing_prices: bool = False,
) -> None:
    repo = SeedRepository()
    selected_entities = research_entities(
        repo.entities(),
        settings.seed_dir,
    )
    entities = [
        x.model_dump(mode="json")
        for x in selected_entities
    ]
    selected_ids = {
        entity["etf_id"] for entity in entities
    }

    classifications = [
        x.model_dump(mode="json")
        for x in repo.classifications()
        if x.etf_id in selected_ids
    ]
    translations = load_translations()
    holding_translations = load_holding_translations()
    research_profiles = load_research_profiles()

    metrics_path = settings.normalized_dir / "metrics" / "latest.json"
    metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.exists() else []
    last_run_path = settings.state_dir / "last_run.json"
    last_run = (
        json.loads(last_run_path.read_text(encoding="utf-8")) if last_run_path.exists() else {}
    )
    failed_price_ids = {
        row.get("etf_id") for row in last_run.get("errors", []) if row.get("stage") == "prices"
    }
    holdings_updated_ids = (
        holdings_updated_ids_override
        if holdings_updated_ids_override is not None
        else set(last_run.get("holdings_updated", []))
    )
    existing_index_path = baseline_dir / "etfs.json"
    existing_index = (
        json.loads(existing_index_path.read_text(encoding="utf-8"))
        if existing_index_path.exists()
        else []
    )
    existing_market_items = [
        row
        for listing_market in ("TW", "US")
        for row in (
            json.loads(
                (baseline_dir / "markets" / f"{listing_market}.json").read_text(
                    encoding="utf-8"
                )
            )
            if (baseline_dir / "markets" / f"{listing_market}.json").exists()
            else []
        )
    ]
    existing_by_id = {
        row["etf_id"]: row
        for row in existing_index + existing_market_items
        if isinstance(row, dict) and row.get("etf_id")
    }

    metric_map = {}
    for row in metrics:
        metric_map.setdefault(row["etf_id"], {})[row["metric_code"]] = {
            "value": row["value"],
            "unit": row.get("unit", "ratio"),
        }

    class_map = {}
    for row in classifications:
        class_map.setdefault(row["etf_id"], []).append(
            {
                "dimension": row["dimension"],
                "code": row["code"],
            }
        )

    payload = []
    price_repo = PriceRepository()
    holding_service = HoldingService()
    holdings_map = {}
    reverse_holdings = {}

    for entity in entities:
        etf_id = entity["etf_id"]
        existing_path = baseline_dir / "etf" / f"{etf_id}.json"
        existing_file = (
            json.loads(existing_path.read_text(encoding="utf-8"))
            if existing_path.exists()
            else {}
        )
        existing = existing_by_id.get(etf_id) or existing_file
        translated = translations.get(etf_id, {})

        # Translation is applied here, rather than overwriting the canonical English name.
        name_zh = translated.get("name_zh")
        short_name_zh = translated.get("short_name_zh")
        display_name = name_zh or entity.get("name") or entity.get("ticker")
        display_short_name = (
            short_name_zh or name_zh or entity.get("short_name") or entity.get("ticker")
        )

        frame = pd.DataFrame() if preserve_existing_prices else price_repo.load(etf_id)

        from etf_engine.services.public_quality import (
            filter_public_prices,
        )

        frame = filter_public_prices(
            frame,
            last_run.get("price_end_by_id", {}).get(etf_id),
        )
        latest_price = None
        trend = []
        price_history = existing.get("price_history")
        liquidity = existing.get("liquidity")
        prefer_existing_metrics = False
        bootstrap_status = "ready" if not frame.empty else "pending"
        if frame.empty and etf_id in failed_price_ids:
            bootstrap_status = "failed"

        if not frame.empty:
            series = frame["adj_close"] if "adj_close" in frame else frame["close"]
            series = series.dropna()

            if len(series):
                quote = frame["close"].reindex(series.index)
                quote_value = float(quote.iloc[-1])

                if not np.isfinite(quote_value) or quote_value <= 0:
                    raise ValueError(f"INVALID_LATEST_CLOSE:{etf_id}")

                fresh_latest_price = {
                    "date": str(series.index[-1].date()),
                    "value": round(quote_value, 4),
                    "currency": entity["currency"],
                }

                sample = series.iloc[-756:]
                norm = sample / sample.iloc[0] * 100
                fresh_trend = [
                    {
                        "date": str(date.date()),
                        "value": round(float(value), 2),
                    }
                    for date, value in norm.items()
                ]
                existing_latest_price = existing.get("latest_price") or {}
                existing_latest_date = str(existing_latest_price.get("date") or "")
                if existing_latest_date > fresh_latest_price["date"]:
                    latest_price = existing_latest_price
                    trend = existing.get("trend", [])
                    prefer_existing_metrics = True
                else:
                    latest_price = fresh_latest_price
                    trend_by_date = {
                        row["date"]: row
                        for row in existing.get("trend", []) + fresh_trend
                        if isinstance(row, dict) and row.get("date")
                    }
                    trend = [trend_by_date[key] for key in sorted(trend_by_date)][-756:]
                    price_history, liquidity = _price_metadata(frame, entity["currency"])
        elif existing.get("latest_price") or existing.get("trend") or existing.get("metrics"):
            # A partial/bootstrap run must not erase the last-known-good public record.
            latest_price = existing.get("latest_price")
            trend = existing.get("trend", [])
            bootstrap_status = "ready"

        cached_holdings = [
            localize_holding(row, holding_translations) for row in holding_service.load(etf_id)
        ]
        existing_holdings = [
            localize_holding(row, holding_translations)
            for row in existing.get("top_holdings", [])
            if isinstance(row, dict) and row.get("holding_symbol")
        ]
        holdings = (
            cached_holdings
            if etf_id in holdings_updated_ids or not existing_holdings
            else existing_holdings
        )
        if not holdings and isinstance(existing.get("top_holdings"), list):
            holdings = existing["top_holdings"]
        holdings_map[etf_id] = holdings

        for row in holdings:
            reverse_holdings.setdefault(row["holding_symbol"], []).append(
                {
                    "holding_symbol": row["holding_symbol"],
                    "holding_name_en": row["holding_name_en"],
                    "holding_name_zh": row["holding_name_zh"],
                    "holding_display_name": row["display_name"],
                    "holding_display_label": row["display_label"],
                    "holding_bilingual_name": row["bilingual_name"],
                    "etf_id": etf_id,
                    "ticker": entity["ticker"],
                    "name": display_name,
                    "name_en": entity.get("name"),
                    "weight": row["weight"],
                    "source": row.get("source"),
                    "as_of": (
                        None
                        if row.get("as_of_carried_forward")
                        else row.get("as_of")
                    ),
                    "provider_generated_at": (
                        None
                        if row.get("provider_generated_at_carried_forward")
                        else row.get("provider_generated_at")
                    ),
                    "shares": row.get("shares"),
                }
            )

        holding_summary = {
            "holding_count": len(holdings),
            "top_10_weight": round(
                sum(float(x["weight"]) for x in holdings[:10]),
                6,
            ),
            "top_3_weight": round(
                sum(float(x["weight"]) for x in holdings[:3]),
                6,
            ),
        }

        item = {
            **entity,
            "name_en": entity.get("name"),
            "short_name_en": entity.get("short_name"),
            "name_zh": name_zh,
            "short_name_zh": short_name_zh,
            "display_name": display_name,
            "display_short_name": display_short_name,
            "display_label": f"({entity['ticker']}){display_name}",
            "bilingual_name": (
                f"{entity.get('name')}（{name_zh}）"
                if entity.get("name") and name_zh
                else display_name
            ),
            "classifications": class_map.get(etf_id, []),
            "metrics": (
                existing.get("metrics", {})
                if prefer_existing_metrics
                else metric_map.get(etf_id) or existing.get("metrics", {})
            ),
            "bootstrap_status": bootstrap_status,
            "latest_price": latest_price,
            "trend": trend,
            "price_history": price_history,
            "liquidity": liquidity,
            "top_holdings": holdings[:20],
            "holdings_summary": holding_summary,
            "research": research_profiles.get(
                etf_id,
                {
                    "tier": "context",
                    "nodes": [],
                    "roles": [],
                },
            ),
        }

        item["performance"] = build_public_performance(
            frame,
            latest_price,
            last_run,
            etf_id,
        )

        item["close_history_1y"] = build_close_history_1y(
            frame, latest_price, item["performance"]
        )
        payload.append(item)
        write_json(target_dir / "etf" / f"{etf_id}.json", item)

    for symbol, rows in reverse_holdings.items():
        rows.sort(key=lambda x: x["weight"], reverse=True)
        write_json(target_dir / "holdings" / f"{symbol}.json", rows)

    write_json(target_dir / "holdings_index.json", reverse_holdings)


    generated = datetime.now(timezone.utc).isoformat()
    bootstrap_counts = {
        status: sum(item["bootstrap_status"] == status for item in payload)
        for status in ("ready", "pending", "failed")
    }

    public_metrics = [
        {
            "etf_id": item["etf_id"],
            "metric_code": metric_code,
            "value": metric["value"],
            "unit": metric.get("unit", "ratio"),
        }
        for item in payload
        for metric_code, metric in item.get("metrics", {}).items()
    ]
    public_metrics.sort(key=lambda row: (row["etf_id"], row["metric_code"]))

    from etf_engine.services.public_quality import (
        build_quality,
    )

    quality = build_quality(payload, last_run)

    write_json(
        target_dir / "data_quality.json",
        quality,
    )

    write_json(target_dir / "etfs.json", payload)
    write_json(target_dir / "classifications.json", classifications)
    write_json(target_dir / "latest_metrics.json", public_metrics)
    retired_entities_path = settings.seed_dir / "retired_entities.json"
    write_json(
        target_dir / "retired_entities.json",
        json.loads(retired_entities_path.read_text(encoding="utf-8"))
        if retired_entities_path.exists()
        else [],
    )

    for market in ("TW", "US"):
        market_items = [item for item in payload if item["listing_market"] == market]
        write_json(
            target_dir / "markets" / f"{market}.json",
            market_items,
        )
        write_json(
            target_dir / "summaries" / f"{market}.json",
            [_market_summary(item) for item in market_items],
        )

    HoldingsChangeExporter(public_dir=target_dir / "history" / "holdings").build()
    _write_api_manifest(target_dir, generated, payload)

    write_json(
        target_dir / "manifest.json",
        {
            "schema_version": "2.2",
            "generated_at": generated,
            "etf_count": len(payload),
            "holding_symbols": len(reverse_holdings),
            "overlap_pairs": 0,
            "bootstrap": bootstrap_counts,
            "data_quality": {
                "schema_version": "1.0",
                "path": "data_quality.json",
                "run_id": quality["run_id"],
                "run_date": quality["run_date"],
                "counts": quality["counts"],
            },
            "translations": {
                "locale": "zh-TW",
                "etf_count": len(translations),
                "holding_symbol_count": len(holding_translations),
                "fallback": "canonical_name",
            },
            "markets": {
                "TW": sum(x["listing_market"] == "TW" for x in payload),
                "US": sum(x["listing_market"] == "US" for x in payload),
            },
            "lightweight_api": {
                "schema_version": "1.0",
                "manifest": "api_manifest.json",
                "market_summaries": {
                    "TW": "summaries/TW.json",
                    "US": "summaries/US.json",
                },
                "detail_template": "etf/{etf_id}.json",
                "holdings_history_template": "history/holdings/{etf_id}.json",
            },
        },
    )


def build_public(
    *,
    holdings_updated_ids_override: set[str] | None = None,
    preserve_existing_prices: bool = False,
):
    """Render, validate, and atomically publish a complete public dataset."""
    from etf_engine.services.run_integrity import (
        assert_publication_ready,
    )

    assert_publication_ready(settings)
    public_dir = settings.public_dir
    public_dir.parent.mkdir(parents=True, exist_ok=True)
    candidate_dir = public_dir.with_name(f".{public_dir.name}-candidate-{uuid4().hex}")
    try:
        _render_public(
            candidate_dir,
            public_dir,
            holdings_updated_ids_override,
            preserve_existing_prices,
        )
        history_dir = (
            settings.root / "data" / "history" / "holdings"
            if hasattr(settings, "root")
            else None
        )
        from etf_engine.services.research_policy import (
            load_policy,
            validate_policy,
        )

        release_manager = load_policy(
            settings.seed_dir
        )

        release_entities = SeedRepository().entities()

        validate_policy(
            release_manager,
            release_entities,
        )

        release_expected = None
        release_removals = set()

        if release_manager.enforce:
            release_expected = {
                entity.etf_id
                for entity in release_manager.select(
                    release_entities,
                )
            }

            release_removals = {
                entity.etf_id
                for entity in release_entities
            } - release_expected

        validation = validate_candidate(
            public_dir,
            candidate_dir,
            history_dir,
            approved_research_removals=release_removals,
            expected_research_ids=release_expected,
        )
        if not validation.passed:
            raise ReleaseRejectedError(validation)
        from etf_engine.services.public_quality import (
            validate_public_quality,
        )

        validate_public_quality(candidate_dir)

        # Preserve the independent quarterly portfolio snapshot.
        from etf_engine.portfolio.publisher import validate_payload
        from etf_engine.portfolio.release import (
            make_descriptor,
            read_json,
            read_quarterly_snapshot,
            snapshot_descriptor,
        )
        from etf_engine.portfolio.publisher import atomic_write_json

        old_portfolio = (
            public_dir / "portfolio/recommendations.json"
        )

        if old_portfolio.exists():
            old_api = read_json(public_dir / "api_manifest.json")
            old_payload = read_json(old_portfolio)

            validate_payload(old_payload)

            old_descriptor = make_descriptor(
                public_dir, old_payload
            )

            if old_api.get("portfolio_recommendations") != old_descriptor:
                raise ValueError("INVALID_BASELINE_PORTFOLIO_DESCRIPTOR")

            new_portfolio = (
                candidate_dir / "portfolio/recommendations.json"
            )

            new_portfolio.parent.mkdir(
                parents=True, exist_ok=True
            )

            shutil.copy2(old_portfolio, new_portfolio)

            candidate_api_path = candidate_dir / "api_manifest.json"
            candidate_api = read_json(candidate_api_path)

            candidate_api["portfolio_recommendations"] = (
                make_descriptor(candidate_dir, old_payload)
            )

            snapshot = read_quarterly_snapshot(
                public_dir, old_api
            )

            if snapshot is not None:
                old_snapshot = (
                    public_dir / "portfolio/quarterly_snapshot.json"
                )
                new_snapshot = (
                    candidate_dir / "portfolio/quarterly_snapshot.json"
                )

                shutil.copy2(old_snapshot, new_snapshot)

                candidate_api["portfolio_quarterly_snapshot"] = (
                    snapshot_descriptor(candidate_dir, snapshot)
                )

            atomic_write_json(candidate_api_path, candidate_api)

        promote_candidate(public_dir, candidate_dir)
        return validation
    finally:
        if candidate_dir.exists():
            shutil.rmtree(candidate_dir)


if __name__ == "__main__":
    build_public()
