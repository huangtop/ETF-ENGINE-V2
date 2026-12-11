from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from etf_engine.models import ETFEntity
from etf_engine.services.universe_manager import UniverseManager
from etf_engine.repository import SeedRepository
from etf_engine.services.holding_service import HoldingService
from etf_engine.services.metric_service import calculate_metrics
from etf_engine.services.price_service import PriceService
from etf_engine.services.price_cooldown import PriceCooldown
from etf_engine.services.calendar_registry import CalendarRegistry
from etf_engine.services.price_batch import (
    PriceBatch,
    observe_price_errors,
)
from etf_engine.services.provider_health import ProviderCircuitBreaker
from etf_engine.services.public_builder import build_public
from etf_engine.services.run_integrity import (
    atomic_json,
    begin_run,
    commit_checkpoint,
    recover_before_run,
    recover_holdings,
    assert_publication_ready,
)
from etf_engine.settings import settings
from etf_engine.services.research_policy import (
    validate_policy,
    bounded_rotation,
)

CORE_DAILY_HOLDINGS_IDS = {
    "TW-0050",
    "TW-006208",
    "US-SPY",
    "US-QQQ",
    "US-LYTE",
}


def benchmark_cache_id(symbol: str) -> str:
    """Stable, isolated cache identity for a non-entity benchmark."""
    symbol = symbol.strip().upper()
    market = "TW" if symbol.endswith((".TW", ".TWO")) else "US"
    digest = hashlib.sha256(symbol.encode("utf-8")).hexdigest()[:24]
    return f"{market}-BENCH-{digest}"


def is_priority_etf(entity: ETFEntity) -> bool:
    """Prioritize every US ETF and Taiwan actively managed ETFs."""
    return entity.listing_market == "US" or (
        entity.listing_market == "TW" and entity.management_style == "active"
    )


def select_entities_for_run(
    entities: list[ETFEntity],
    cached_ids: set[str],
    bootstrap_limit: int,
    cursor: str | None,
    priority_ids: set[str] | None = None,
) -> tuple[list[ETFEntity], list[ETFEntity], str | None]:
    """Run cached and priority entities plus a bounded missing-cache rotation."""
    priority_ids = priority_ids or set()
    cached = [entity for entity in entities if entity.etf_id in cached_ids]
    priority_missing = sorted(
        (
            entity
            for entity in entities
            if entity.etf_id in priority_ids and entity.etf_id not in cached_ids
        ),
        key=lambda entity: entity.etf_id,
    )
    missing = sorted(
        (
            entity
            for entity in entities
            if entity.etf_id not in cached_ids and entity.etf_id not in priority_ids
        ),
        key=lambda entity: entity.etf_id,
    )
    if bootstrap_limit <= 0 or bootstrap_limit >= len(missing):
        selected_missing = missing
    else:
        after_cursor = [entity for entity in missing if not cursor or entity.etf_id > cursor]
        through_cursor = [entity for entity in missing if cursor and entity.etf_id <= cursor]
        selected_missing = (after_cursor + through_cursor)[:bootstrap_limit]
    attempted = priority_missing + selected_missing
    scheduled = cached + attempted
    next_cursor = selected_missing[-1].etf_id if selected_missing else cursor
    return scheduled, attempted, next_cursor


def allocate_bootstrap_quotas(
    entities: list[ETFEntity],
    cached_ids: set[str],
    bootstrap_limit: int,
    priority_ids: set[str] | None = None,
) -> dict[str, int]:
    """Split a global limit fairly and reuse quota from completed markets."""
    priority_ids = priority_ids or set()
    markets = sorted({entity.listing_market for entity in entities})
    if not markets or bootstrap_limit <= 0:
        return {market: 0 for market in markets}
    capacity = {
        market: sum(
            entity.listing_market == market
            and entity.etf_id not in cached_ids
            and entity.etf_id not in priority_ids
            for entity in entities
        )
        for market in markets
    }
    base, remainder = divmod(bootstrap_limit, len(markets))
    quotas = {
        market: min(capacity[market], base + (index < remainder))
        for index, market in enumerate(markets)
    }
    remaining = bootstrap_limit - sum(quotas.values())
    while remaining:
        eligible = [market for market in markets if quotas[market] < capacity[market]]
        if not eligible:
            break
        for market in eligible:
            if not remaining:
                break
            quotas[market] += 1
            remaining -= 1
    return quotas


def select_holdings_for_run(
    entities: list[ETFEntity],
    rotation_limit: int,
    cursor: str | None,
    core_ids: set[str] | None = None,
) -> tuple[list[ETFEntity], list[ETFEntity], str | None]:
    """Select priority holdings plus a bounded round-robin non-priority group."""
    core_ids = core_ids or CORE_DAILY_HOLDINGS_IDS
    core_ids = core_ids | {
        entity.etf_id for entity in entities if is_priority_etf(entity)
    }
    core = [entity for entity in entities if entity.etf_id in core_ids]
    rotating = sorted(
        (entity for entity in entities if entity.etf_id not in core_ids),
        key=lambda entity: entity.etf_id,
    )
    if rotation_limit <= 0 or rotation_limit >= len(rotating):
        selected_rotating = rotating
    else:
        after_cursor = [
            entity for entity in rotating if not cursor or entity.etf_id > cursor
        ]
        through_cursor = [
            entity for entity in rotating if cursor and entity.etf_id <= cursor
        ]
        selected_rotating = (after_cursor + through_cursor)[:rotation_limit]
    selected_ids = {entity.etf_id for entity in core + selected_rotating}
    selected = [entity for entity in entities if entity.etf_id in selected_ids]
    next_cursor = selected_rotating[-1].etf_id if selected_rotating else cursor
    return selected, selected_rotating, next_cursor


def _read_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _write_json(path: Path, value: Any) -> None:
    atomic_json(path, value)


def _configured_bootstrap_limit(explicit: int | None) -> int:
    if explicit is not None:
        return explicit
    raw = os.getenv("ETF_BOOTSTRAP_LIMIT", "0")
    try:
        return max(0, int(raw))
    except ValueError as exc:
        raise ValueError("ETF_BOOTSTRAP_LIMIT must be a non-negative integer") from exc


def _configured_holdings_rotation_limit(explicit: int | None) -> int:
    if explicit is not None:
        return explicit
    raw = os.getenv("ETF_HOLDINGS_ROTATION_LIMIT", "40")
    try:
        return max(0, int(raw))
    except ValueError as exc:
        raise ValueError(
            "ETF_HOLDINGS_ROTATION_LIMIT must be a non-negative integer"
        ) from exc


def _merge_metrics(
    previous: list[dict[str, Any]],
    current: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Replace successful metric observations without dropping other ETFs."""
    merged = {
        (row["etf_id"], row["metric_code"]): row
        for row in previous
        if row.get("etf_id") and row.get("metric_code")
    }
    for row in current:
        merged[(row["etf_id"], row["metric_code"])] = row
    return [merged[key] for key in sorted(merged)]


def _replace_metrics_for_etfs(
    previous: list[dict[str, Any]],
    current: list[dict[str, Any]],
    refreshed_etf_ids: set[str],
) -> list[dict[str, Any]]:
    retained = [row for row in previous if row.get("etf_id") not in refreshed_etf_ids]
    return _merge_metrics(retained, current)


def _load_public_metrics(entities: list[ETFEntity]) -> list[dict[str, Any]]:
    """Recover committed last-known-good metrics when runner cache is empty."""
    entity_ids = {entity.etf_id for entity in entities}
    indexed_rows = _read_json(settings.public_dir / "latest_metrics.json", [])
    rows = [row for row in indexed_rows if row.get("etf_id") in entity_ids]
    recovered_ids = {row.get("etf_id") for row in rows}
    market_items = {
        row["etf_id"]: row
        for listing_market in ("TW", "US")
        for row in _read_json(
            settings.public_dir / "markets" / f"{listing_market}.json", []
        )
        if isinstance(row, dict) and row.get("etf_id") in entity_ids
    }
    for entity in entities:
        if entity.etf_id in recovered_ids:
            continue
        path = settings.public_dir / "etf" / f"{entity.etf_id}.json"
        payload = market_items.get(entity.etf_id) or _read_json(path, {})
        for metric_code, metric in payload.get("metrics", {}).items():
            if not isinstance(metric, dict) or metric.get("value") is None:
                continue
            rows.append(
                {
                    "etf_id": entity.etf_id,
                    "metric_code": metric_code,
                    "value": metric["value"],
                    "unit": metric.get("unit", "ratio"),
                }
            )
    return rows


def _load_metric_overrides() -> list[dict[str, Any]]:
    seed_dir = getattr(settings, "seed_dir", None)
    if seed_dir is None:
        return []
    return _read_json(seed_dir / "metric_overrides.json", [])


def run(
    market: str = "all",
    bootstrap_limit: int | None = None,
    holdings_rotation_limit: int | None = None,
    *,
    bootstrap_only: bool = False,
    publish: bool = True,
) -> dict[str, Any]:
    settings.ensure_dirs()
    recovery = recover_before_run(settings)
    run_id = begin_run(
        settings,
        market,
        bootstrap_only=bootstrap_only,
    )
    seed = SeedRepository()
    all_entities = seed.entities()
    universe = UniverseManager.load(
        getattr(settings, "seed_dir", settings.state_dir.parent / "seed")
        / "research_universe.json"
    )

    validate_policy(universe, all_entities)

    eligible_entities = universe.select(all_entities)

    entities = [
        entity for entity in eligible_entities
        if market == "all" or entity.listing_market == market
    ]
    limit = _configured_bootstrap_limit(bootstrap_limit)
    holdings_limit = _configured_holdings_rotation_limit(holdings_rotation_limit)
    bootstrap_path = settings.state_dir / "bootstrap.json"
    bootstrap_state = _read_json(bootstrap_path, {})
    price_cooldown = PriceCooldown(
        bootstrap_state.get("price_cooldown", {})
    )
    holdings_cooldown = dict(
        bootstrap_state.get("holdings_cooldown", {})
    )
    today = date.today().isoformat()

    holdings_cooldown = {
        eid: until
        for eid, until in holdings_cooldown.items()
        if isinstance(until, str) and until > today
    }

    def mark_holdings_unavailable(etf_id):
        holdings_cooldown[etf_id] = (
            date.today() + timedelta(days=30)
        ).isoformat()

    def permanent_no_holdings(errors):
        messages = [str(e).lower() for e in errors]
        return bool(messages) and all(
            "no fund data found" in message
            or "http error 404" in message
            for message in messages
        )
    cursor_by_market = dict(bootstrap_state.get("cursor_by_market", {}))
    cursor = cursor_by_market.get(market)
    cached_ids = {
        entity.etf_id
        for entity in entities
        if (settings.normalized_dir / "prices" / f"{entity.etf_id}.parquet").exists()
    }
    priority_price_ids = {entity.etf_id for entity in entities if is_priority_etf(entity)}
    next_cursors: dict[str, str | None] = {}
    if market == "all" and limit > 0:
        markets = sorted({entity.listing_market for entity in entities})
        quotas = allocate_bootstrap_quotas(
            entities, cached_ids, limit, priority_price_ids
        )
        scheduled_by_id: dict[str, ETFEntity] = {}
        attempted_new = []
        for listing_market in markets:
            quota = quotas[listing_market]
            market_entities = [
                entity for entity in entities if entity.listing_market == listing_market
            ]
            market_scheduled, market_attempted, next_cursor = select_entities_for_run(
                market_entities,
                cached_ids,
                quota,
                cursor_by_market.get(listing_market),
                priority_price_ids,
            )
            scheduled_by_id.update({entity.etf_id: entity for entity in market_scheduled})
            attempted_new.extend(market_attempted)
            next_cursors[listing_market] = next_cursor
        cached_scheduled = [
            entity
            for entity in entities
            if entity.etf_id in cached_ids and entity.etf_id in scheduled_by_id
        ]
        scheduled = cached_scheduled + attempted_new
    else:
        scheduled, attempted_new, next_cursor = select_entities_for_run(
            entities, cached_ids, limit, cursor, priority_price_ids
        )
        next_cursors[market] = next_cursor

    if bootstrap_only:
        scheduled = attempted_new

    holdings_cursor_by_market = dict(
        bootstrap_state.get("holdings_cursor_by_market", {})
    )
    next_holdings_cursors: dict[str, str | None] = {}
    if market == "all" and holdings_limit > 0 and entities:
        markets = sorted({entity.listing_market for entity in entities})
        base, remainder = divmod(holdings_limit, len(markets))
        holdings_by_id: dict[str, ETFEntity] = {}
        holdings_rotating: list[ETFEntity] = []
        for index, listing_market in enumerate(markets):
            quota = base + (1 if index < remainder else 0)
            market_entities = [
                entity for entity in entities if entity.listing_market == listing_market
            ]
            market_selected, market_rotating, next_cursor = select_holdings_for_run(
                market_entities,
                quota,
                holdings_cursor_by_market.get(listing_market),
            )
            holdings_by_id.update({entity.etf_id: entity for entity in market_selected})
            holdings_rotating.extend(market_rotating)
            next_holdings_cursors[listing_market] = next_cursor
        holdings_scheduled = [
            entity for entity in entities if entity.etf_id in holdings_by_id
        ]
    else:
        holdings_scheduled, holdings_rotating, next_cursor = select_holdings_for_run(
            entities,
            holdings_limit,
            holdings_cursor_by_market.get(market),
        )
        next_holdings_cursors[market] = next_cursor

    if bootstrap_only:
        holdings_scheduled = attempted_new
        holdings_rotating = attempted_new

    # Strict research scheduling when enforcement is enabled.
    # Existing unlimited/test behavior is preserved otherwise.
    if universe.enforce:
        protected_ids = set(
            universe.config.get("protected_etf_ids", [])
        )

        excluded_ids = set(
            universe.config.get("excluded_etf_ids", [])
        )

        priority_ids = protected_ids | {
            entity.etf_id
            for entity in entities
            if entity.management_style == "active"
        } | CORE_DAILY_HOLDINGS_IDS

        allowed = {
            entity.etf_id for entity in entities
        } - excluded_ids

        attempted_new = [
            entity for entity in attempted_new
            if entity.etf_id in allowed
        ]

        attempted_new, strict_price_cursor = bounded_rotation(
            attempted_new,
            limit,
            bootstrap_state.get(
                "strict_price_cursor", {}
            ).get(market),
            priority_ids,
        )

        attempted_ids = {
            entity.etf_id for entity in attempted_new
        }

        scheduled = [
            entity for entity in scheduled
            if entity.etf_id in allowed
            and (
                entity.etf_id in attempted_ids
                or (
                    not bootstrap_only
                    and entity.etf_id in cached_ids
                )
            )
        ]

        holdings_candidates = (
            attempted_new if bootstrap_only else entities
        )

        holdings_candidates = [
            entity for entity in holdings_candidates
            if entity.etf_id in allowed
        ]

        # Reserve capacity for ETFs with missing holdings.
        # Keep separate cursors to avoid starvation.
        def has_holdings(entity):
            for path in (
                settings.normalized_dir / "holdings" / f"{entity.etf_id}.json",
                settings.public_dir / "etf" / f"{entity.etf_id}.json",
            ):
                try:
                    payload = json.loads(
                        path.read_text(encoding="utf-8")
                    )
                    rows = (
                        payload.get("top_holdings", [])
                        if isinstance(payload, dict)
                        else payload
                    )
                    if isinstance(rows, list) and rows:
                        return True
                except (OSError, ValueError, TypeError):
                    continue
            return False

        missing = []
        populated = []

        for entity in holdings_candidates:
            if (
                holdings_limit > 0
                and entity.etf_id in holdings_cooldown
            ):
                continue
            if has_holdings(entity):
                populated.append(entity)
            else:
                missing.append(entity)

        previous_cursor = bootstrap_state.get(
            "strict_holdings_cursor", {}
        ).get(market)

        previous_cursor = (
            previous_cursor
            if isinstance(previous_cursor, dict)
            else {}
        )

        if holdings_limit <= 0:
            holdings_scheduled = missing + populated
            strict_holdings_cursor = previous_cursor
        else:
            missing_quota = min(
                len(missing),
                max(1, int(holdings_limit * 0.7)),
            )

            if not populated:
                missing_quota = min(
                    len(missing), holdings_limit
                )

            if not missing:
                missing_quota = 0

            missing_selected = []
            missing_cursor = previous_cursor.get("missing")

            if missing_quota > 0:
                missing_selected, missing_cursor = bounded_rotation(
                    missing,
                    missing_quota,
                    missing_cursor,
                    priority_ids,
                )

            normal_quota = holdings_limit - len(missing_selected)
            normal_selected = []
            normal_cursor = previous_cursor.get("populated")

            if normal_quota > 0:
                normal_selected, normal_cursor = bounded_rotation(
                    populated,
                    normal_quota,
                    normal_cursor,
                    priority_ids,
                )

            remaining = holdings_limit - (
                len(missing_selected) + len(normal_selected)
            )

            if remaining > 0:
                selected_ids = {
                    e.etf_id for e in missing_selected
                }

                extra_candidates = [
                    e for e in missing
                    if e.etf_id not in selected_ids
                ]

                extra, missing_cursor = bounded_rotation(
                    extra_candidates,
                    remaining,
                    missing_cursor,
                    priority_ids,
                )
                missing_selected.extend(extra)

            holdings_scheduled = missing_selected + normal_selected

            strict_holdings_cursor = {
                "missing": missing_cursor,
                "populated": normal_cursor,
            }

        holdings_rotating = list(holdings_scheduled)

        bootstrap_state.setdefault(
            "strict_price_cursor", {}
        )[market] = strict_price_cursor

        bootstrap_state.setdefault(
            "strict_holdings_cursor", {}
        )[market] = strict_holdings_cursor

    service = PriceService()
    holding_service = HoldingService()
    end = date.today()
    start = end - timedelta(days=365 * 3 + 15)

    calendar_now = datetime.now(timezone.utc)

    calendar_registry = CalendarRegistry(
        getattr(
            settings,
            "seed_dir",
            settings.state_dir.parent / "seed",
        ) / "trading_calendars"
    )

    price_end_by_id = {}

    def price_end_for(entity):
        if entity.etf_id not in price_end_by_id:
            price_end_by_id[entity.etf_id] = (
                calendar_registry.end_for(
                    entity, end, calendar_now
                )
            )

        return price_end_by_id[entity.etf_id]
    current_metrics: list[dict[str, Any]] = []
    metrics_refreshed: set[str] = set()
    metrics_degraded: dict[str, str] = {}
    benchmark_degraded: dict[str, str] = {}
    errors: list[dict[str, str]] = []
    holdings_synced = 0
    prices_succeeded = 0
    prices_failed = 0
    prices_cached_fallback = 0
    holdings_no_data = []
    holdings_updated: list[str] = []
    benchmark_cache: dict[str, Any] = {}
    price_cache_by_symbol: dict[str, Any] = {}
    benchmark_status: dict[str, tuple] = {}
    price_breaker = ProviderCircuitBreaker()
    service.circuit = price_breaker

    prices_skipped_cooldown = [
        entity.etf_id
        for entity in scheduled
        if price_cooldown.active(entity.etf_id, end)
    ]

    cooldown_ids = set(prices_skipped_cooldown)

    price_batch = PriceBatch(
        service,
        [
            entity for entity in scheduled
            if entity.etf_id not in cooldown_ids
        ],
        start,
        end,
        price_breaker,
        batch_size=int(
            os.getenv("ETF_YAHOO_BATCH_SIZE", "10")
        ),
        end_for=price_end_for,
    )

    benchmark_failures = {}
    holding_service.yahoo_circuit = price_breaker
    holdings_breaker = ProviderCircuitBreaker()
    prices_skipped_after_halt: list[str] = []
    holdings_skipped_after_halt: list[str] = []

    def get_benchmark(symbol: str):
        if not symbol or not symbol.strip():
            return None

        if (
            symbol in benchmark_failures
            or symbol in benchmark_degraded
        ):
            return None

        if symbol in benchmark_cache:
            return benchmark_cache[symbol]
        if symbol in price_cache_by_symbol:
            benchmark_cache[symbol] = price_cache_by_symbol[symbol]
            return benchmark_cache[symbol]
        target = next(
            (entity for entity in all_entities if entity.quote_symbol == symbol),
            None,
        )
        if target is None:
            market_prefix = (
                "TW" if symbol.upper().endswith((".TW", ".TWO"))
                else "US"
            )
            target = ETFEntity(
                etf_id=benchmark_cache_id(symbol),
                ticker=symbol.split(".")[0],
                quote_symbol=symbol,
                name=symbol,
                listing_market=market_prefix,
                listing_exchange=(
                    "TPEX" if symbol.upper().endswith(".TWO")
                    else "TWSE" if market_prefix == "TW"
                    else "US"
                ),
                currency="TWD" if market_prefix == "TW" else "USD",
                benchmark_symbol=symbol,
            )
        if (
            price_breaker.halted
            and not price_batch.has_prepared_success(target)
        ):
            raise RuntimeError("provider_rate_limit_circuit_open")

        try:
            price_batch.prepare_for(target)
            frame = service.sync(
                target, start, price_end_for(target)
            )
        except Exception as exc:
            benchmark_failures[symbol] = str(exc)
            raise

        fetch_errors = list(
            getattr(service, "last_fetch_errors", [])
        )
        fallback = bool(
            getattr(service, "used_cached_fallback", False)
        )

        observe_price_errors(price_breaker, fetch_errors)

        benchmark_status[symbol] = (
            target.etf_id,
            fetch_errors,
            fallback,
        )

        benchmark_cache[symbol] = frame

        if fallback:
            benchmark_degraded[symbol] = (
                "cached_fallback"
            )
            return None

        return frame

    from time import monotonic

    progress_started = monotonic()

    print(
        f"[PLAN] Prices: {len(scheduled)} | "
        f"Holdings: {len(holdings_scheduled)}",
        flush=True,
    )

    for i, entity in enumerate(scheduled, 1):
        if entity.etf_id in cooldown_ids:
            continue

        print(
            f"[PRICE {i}/{len(scheduled)}] "
            f"{entity.etf_id} | "
            f"Elapsed: {(monotonic() - progress_started)/60:.1f}m",
            flush=True,
        )
        if (
            price_breaker.halted
            and not price_batch.has_prepared_success(entity)
            and not (
                entity.quote_symbol in benchmark_cache
                and benchmark_status.get(
                    entity.quote_symbol, (None,)
                )[0] == entity.etf_id
            )
        ):
            prices_skipped_after_halt.append(entity.etf_id)
            continue
        try:
            cached_status = benchmark_status.get(
                entity.quote_symbol
            )

            if (
                entity.quote_symbol in benchmark_cache
                and cached_status is not None
                and cached_status[0] == entity.etf_id
            ):
                prices = benchmark_cache[entity.quote_symbol]
                service.last_fetch_errors = list(cached_status[1])
                service.used_cached_fallback = cached_status[2]
                reused_benchmark = True
            else:
                price_batch.prepare_for(entity)
                prices = service.sync(
                    entity, start, price_end_for(entity)
                )
                reused_benchmark = False
        except Exception as exc:
            prices_failed += 1

            price_cooldown.observe(
                entity.etf_id,
                end,
                [str(exc)],
            )

            observe_price_errors(price_breaker, [str(exc)])
            errors.append({"etf_id": entity.etf_id, "stage": "prices", "error": str(exc)})
        else:
            if (
                prices.empty
                or "adj_close" not in prices
                or (
                    "source" in prices
                    and prices["source"].astype(str).str.lower().eq("twse").any()
                )
            ):
                prices_failed += 1
                errors.append({
                    "etf_id": entity.etf_id,
                    "stage": "prices",
                    "error": "UNTRUSTED_ADJUSTED_PRICE",
                })
                continue
            if getattr(service, "used_cached_fallback", False):
                benchmark_degraded[
                    entity.quote_symbol
                ] = "cached_fallback"
            else:
                price_cache_by_symbol[
                    entity.quote_symbol
                ] = prices
                benchmark_degraded.pop(
                    entity.quote_symbol, None
                )

            if getattr(service, "used_cached_fallback", False):
                prices_cached_fallback += 1
            else:
                prices_succeeded += 1
            fetch_errors = getattr(service, "last_fetch_errors", [])

            if getattr(service, "used_cached_fallback", False):
                price_cooldown.observe(
                    entity.etf_id, end, fetch_errors
                )
            else:
                price_cooldown.clear(entity.etf_id)

            if getattr(service, "used_cached_fallback", False) and fetch_errors:
                errors.append(
                    {
                        "etf_id": entity.etf_id,
                        "stage": "prices_cached_fallback",
                        "error": "; ".join(fetch_errors),
                    }
                )
            if not reused_benchmark:
                observe_price_errors(price_breaker, fetch_errors)

            if getattr(service, "used_cached_fallback", False):
                metrics_degraded[
                    entity.etf_id
                ] = "price_cached_fallback"
                continue

            try:
                benchmark = get_benchmark(entity.benchmark_symbol)
            except Exception as exc:
                observe_price_errors(price_breaker, [str(exc)])
                errors.append(
                    {"etf_id": entity.etf_id, "stage": "benchmark", "error": str(exc)}
                )
                benchmark = None
            if (
                entity.benchmark_symbol
                and benchmark is None
            ):
                metrics_degraded[
                    entity.etf_id
                ] = "benchmark_unavailable"

            try:
                new_metrics = calculate_metrics(
                    entity.etf_id, prices, benchmark
                )
                if new_metrics:
                    current_metrics.extend(new_metrics)
                    metrics_refreshed.add(entity.etf_id)
            except Exception as exc:
                errors.append(
                    {"etf_id": entity.etf_id, "stage": "metrics", "error": str(exc)}
                )
    for i, entity in enumerate(holdings_scheduled, 1):
        print(
            f"[HOLDINGS {i}/{len(holdings_scheduled)}] "
            f"{entity.etf_id} | "
            f"Elapsed: {(monotonic() - progress_started)/60:.1f}m",
            flush=True,
        )
        if holdings_breaker.halted:
            holdings_skipped_after_halt.append(entity.etf_id)
            continue
        try:
            holding_result = holding_service.sync_with_status(entity)
            if holding_result.fetched:
                holdings_cooldown.pop(entity.etf_id, None)
                holdings_synced += 1
                holdings_updated.append(entity.etf_id)
            elif holding_result.errors:
                if permanent_no_holdings(
                    holding_result.errors
                ):
                    mark_holdings_unavailable(
                        entity.etf_id
                    )
                holdings_breaker.observe([
                    error for error in holding_result.errors
                    if not error.startswith("yahoo:")
                ])
                errors.append(
                    {
                        "etf_id": entity.etf_id,
                        "stage": "holdings",
                        "error": "; ".join(holding_result.errors),
                    }
                )
            else:
                if not holding_result.rows:
                    holdings_no_data.append(entity.etf_id)
                    mark_holdings_unavailable(entity.etf_id)
        except Exception as exc:
            holdings_breaker.observe([str(exc)])
            errors.append({"etf_id": entity.etf_id, "stage": "holdings", "error": str(exc)})

    print("[SAVE] Writing metrics and run state", flush=True)
    metrics_path = settings.normalized_dir / "metrics" / "latest.json"
    last_known_metrics = _merge_metrics(
        _load_public_metrics(entities),
        _read_json(metrics_path, []),
    )
    metrics = _replace_metrics_for_etfs(
        last_known_metrics,
        current_metrics,
        metrics_refreshed,
    )
    # Static provider/prospectus metrics are not price-derived and must survive
    # a successful price refresh for the same ETF.
    metrics = _merge_metrics(
        metrics,
        _load_metric_overrides(),
    )

    cached_after = {
        entity.etf_id
        for entity in entities
        if (settings.normalized_dir / "prices" / f"{entity.etf_id}.parquet").exists()
    }
    cursor_by_market.update(next_cursors)
    holdings_cursor_by_market.update(next_holdings_cursors)
    bootstrap_payload = {
        "price_cooldown": price_cooldown.state,
        "holdings_cooldown": holdings_cooldown,
        "updated_at": end.isoformat(),
        "cursor_by_market": cursor_by_market,
        "holdings_cursor_by_market": holdings_cursor_by_market,
        "strict_price_cursor": bootstrap_state.get(
            "strict_price_cursor", {}
        ),
        "strict_holdings_cursor": bootstrap_state.get(
            "strict_holdings_cursor", {}
        ),
        "market": market,
        "limit": limit,
        "eligible": len(entities),
        "cached_before": len(cached_ids),
        "attempted_new": [entity.etf_id for entity in attempted_new],
        "ready_after": len(cached_after),
        "pending_after": len(entities) - len(cached_after),
    }

    state = {
        "run_id": run_id,
        "run_date": end.isoformat(),
        "market": market,
        "eligible": len(entities),
        "processed": len(scheduled),  # backward-compatible scheduled count
        "prices_succeeded": prices_succeeded,
        "price_batch": price_batch.stats(),
        "trading_calendar": calendar_registry.status(),
        "price_end_by_id": {
            etf_id: value.isoformat()
            for etf_id, value in sorted(
                price_end_by_id.items()
            )
        },
        "benchmark_failures": benchmark_failures,
        "prices_failed": prices_failed,
        "prices_cached_fallback": prices_cached_fallback,
        "prices_skipped": (
            len(prices_skipped_after_halt)
            + len(prices_skipped_cooldown)
        ),
        "prices_skipped_cooldown": prices_skipped_cooldown,
        "price_cooldown_count": sum(
            price_cooldown.active(etf_id, end)
            for etf_id in price_cooldown.state
        ),
        "metrics_refreshed": len(metrics_refreshed),
        "metrics_refreshed_ids": sorted(metrics_refreshed),
        "metrics_degraded": dict(sorted(
            metrics_degraded.items()
        )),
        "benchmark_degraded": dict(sorted(
            benchmark_degraded.items()
        )),
        "holdings_failed": sum(
            error["stage"] == "holdings" for error in errors
        ),
        "bootstrap_limit": limit,
        "bootstrap_attempted": len(attempted_new),
        "bootstrap_ready": len(cached_after),
        "bootstrap_pending": len(entities) - len(cached_after),
        "metric_rows": len(metrics),
        "holdings_synced": holdings_synced,
        "holdings_no_data": holdings_no_data,
        "holdings_cooldown_count": len(holdings_cooldown),
        "holdings_rotation_limit": holdings_limit,
        "holdings_scheduled": len(holdings_scheduled),
        "holdings_rotating": [entity.etf_id for entity in holdings_rotating],
        "holdings_updated": holdings_updated,
        "bootstrap_only": bootstrap_only,
        "published": False,
        "publication_stage": "update_complete",
        "recovery": recovery,
        "provider_halted": price_breaker.halted or holdings_breaker.halted,
        "provider_halt_reason": price_breaker.halt_reason or holdings_breaker.halt_reason,
        "price_provider_halted": price_breaker.halted,
        "price_provider_halt_reason": price_breaker.halt_reason,
        "holdings_provider_halted": holdings_breaker.halted,
        "holdings_provider_halt_reason": holdings_breaker.halt_reason,
        "prices_skipped_after_provider_halt": prices_skipped_after_halt,
        "holdings_skipped_after_provider_halt": holdings_skipped_after_halt,
        "skipped_after_provider_halt": (
            prices_skipped_after_halt + holdings_skipped_after_halt
        ),
        "errors": errors,
    }
    recovered_at_end = recover_holdings(settings)
    state["recovery"]["holdings_at_end"] = recovered_at_end

    coverage = {}

    for entity in entities:
        market_key = entity.listing_market

        stats = coverage.setdefault(
            market_key,
            {
                "total": 0,
                "with_holdings": 0,
                "empty": 0,
                "empty_ids": [],
            },
        )

        stats["total"] += 1

        rows = _read_json(
            settings.normalized_dir
            / "holdings"
            / f"{entity.etf_id}.json",
            [],
        )
        if isinstance(rows, dict):
            rows = rows.get(
                "holdings",
                rows.get("top_holdings", []),
            )

        if not rows:
            try:
                previous = json.loads(
                    (
                        settings.public_dir
                        / "etf"
                        / f"{entity.etf_id}.json"
                    ).read_text(encoding="utf-8")
                )
                rows = previous.get("top_holdings", [])
            except (OSError, ValueError, TypeError):
                rows = []

        if rows:
            stats["with_holdings"] += 1
        else:
            stats["empty"] += 1
            stats["empty_ids"].append(entity.etf_id)

    for stats in coverage.values():
        stats["coverage_pct"] = round(
            100 * stats["with_holdings"] / max(stats["total"], 1),
            2,
        )

    state["holdings_coverage"] = coverage
    state["holdings_sync_rate_pct"] = round(
        100 * holdings_synced / max(len(holdings_scheduled), 1),
        2,
    )

    commit_checkpoint(
        settings,
        {
            "metrics": metrics,
            "bootstrap": bootstrap_payload,
            "coverage": coverage,
            "last_run": state,
        },
    )

    assert_publication_ready(settings)

    print("HOLDINGS COVERAGE:", json.dumps(coverage, ensure_ascii=False))

    print(
        f"[UPDATE COMPLETE] "
        f"Elapsed: {(monotonic() - progress_started)/60:.1f}m",
        flush=True,
    )
    if publish:
        assert_publication_ready(settings)
        build_public()
        state["published"] = True
        state["publication_stage"] = "validated_local"
        _write_json(settings.state_dir / "last_run.json", state)
    return state
