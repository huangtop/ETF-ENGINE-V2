from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import requests

from etf_engine.settings import settings


NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/symdir/otherlisted.txt"
EXCHANGES = {"A": "NYSE American", "N": "NYSE", "P": "NYSE Arca", "Z": "Cboe BZX", "V": "IEX"}

AI_TECH_TERMS = (
    "artificial intelligence",
    "ai",
    "generative ai",
    "semiconductor",
    "semiconductors",
    "chip",
    "chips",
    "advanced packaging",
    "high bandwidth memory",
    "hbm",
    "robotics",
    "automation",
    "cloud",
    "cloud computing",
    "cybersecurity",
    "cyber security",
    "data center",
    "data centers",
    "datacenter",
    "digital infrastructure",
    "quantum",
    "photonics",
    "silicon photonics",
    "optical networking",
    "optical communications",
    "software",
    "technology",
    "uranium",
    "nuclear",
    "power infrastructure",
    "electric grid",
    "smart grid",
    "electrification",
)

BROAD_MARKET_TERMS = (
    "s&p 500",
    "total stock market",
    "total market",
    "nasdaq 100",
    "russell 1000",
    "russell 2000",
    "dow jones industrial",
    "total world",
    "all world",
    "developed markets",
    "emerging markets",
)

MACRO_TERMS = (
    "brent crude",
    "brent oil",
    "wti crude",
    "wti oil",
    "crude oil",
    "gold",
    "silver",
    "copper",
    "us treasury",
    "u.s. treasury",
    "treasury bond",
    "treasury bill",
    "treasury inflation protected",
    "inflation protected",
    "us dollar",
    "u.s. dollar",
    "dollar index",
)

TACTICAL_TERMS = (
    "2x",
    "3x",
    "1.5x",
    "ultra",
    "ultrapro",
    "ultrashort",
    "leveraged",
    "inverse",
    "daily bull",
    "daily bear",
    "single stock",
    "buffer",
    "defined outcome",
    "structured protection",
    "downside protection",
    "target outcome",
    "accelerated return",
    "covered call",
    "option income",
    "weekly income",
    "daily income",
)


def _read_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_symbol_directory(text: str, *, nasdaq: bool) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    reader = csv.DictReader(io.StringIO(text), delimiter="|")
    for row in reader:
        if not row or row.get("ETF") != "Y" or row.get("Test Issue") == "Y":
            continue
        symbol = (row.get("Symbol") if nasdaq else row.get("ACT Symbol")) or ""
        if not symbol or symbol.startswith("File Creation Time"):
            continue
        exchange_code = "Q" if nasdaq else (row.get("Exchange") or "")
        rows.append(
            {
                "ticker": symbol.strip().replace("$", "-"),
                "name": (row.get("Security Name") or symbol).strip(),
                "listing_exchange": "Nasdaq" if nasdaq else EXCHANGES.get(exchange_code, exchange_code),
            }
        )
    return rows


def fetch_official_us_etfs(session=requests) -> list[dict[str, str]]:
    results: dict[str, dict[str, str]] = {}
    for url, nasdaq in ((NASDAQ_LISTED_URL, True), (OTHER_LISTED_URL, False)):
        response = session.get(url, timeout=30)
        response.raise_for_status()
        for row in parse_symbol_directory(response.text, nasdaq=nasdaq):
            results[row["ticker"]] = row
    return [results[ticker] for ticker in sorted(results)]


def candidate_scope(name: str) -> str | None:
    """Classify relevant non-tactical new US ETFs."""
    text = re.sub(
        r"[-_/]+", " ", name.lower()
    )

    text = re.sub(r"\\s+", " ", text).strip()

    def matches(terms):
        return any(
            re.search(
                r"(?<![a-z0-9])"
                + re.escape(term)
                + r"(?![a-z0-9])",
                text,
            )
            for term in terms
        )

    if matches(TACTICAL_TERMS):
        return None

    if matches(AI_TECH_TERMS):
        return "ai_technology"

    if matches(BROAD_MARKET_TERMS):
        return "broad_market"

    if matches(MACRO_TERMS):
        return "macro"

    return None


def sync(
    *,
    apply_new: bool = False,
    official_rows: list[dict[str, str]] | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Snapshot the official US ETF directory and optionally enroll new listings.

    The first run establishes a baseline. Later runs can automatically add only
    symbols that appeared since the previous official snapshot, preventing the
    curated seed from suddenly expanding by thousands of legacy funds.
    """
    today = today or date.today()
    official_rows = official_rows if official_rows is not None else fetch_official_us_etfs()
    if len(official_rows) < 1_000:
        raise RuntimeError(f"Official US ETF universe validation failed: only {len(official_rows)} rows")

    snapshot_path = settings.state_dir / "us_etf_universe.json"
    candidates_path = settings.state_dir / "us_etf_candidates.json"
    entities_path = settings.seed_dir / "entities.json"
    translations_path = settings.seed_dir / "translations_zh.json"
    previous = _read_json(snapshot_path, {})
    previous_candidates = _read_json(candidates_path, {})
    retired_rows = _read_json(
        settings.seed_dir / "retired_entities.json", []
    )
    from etf_engine.services.lifecycle_registry import (
        validate_retirements,
    )

    retired_rows = validate_retirements(retired_rows, today=today)

    retired_ids = {
        row["etf_id"]
        for row in retired_rows
        if row.get("reason") == "delisted"
    }
    previous_symbols = set(previous.get("symbols", []))
    official_by_ticker = {row["ticker"]: row for row in official_rows}
    current_symbols = set(official_by_ticker)
    newly_listed = sorted(current_symbols - previous_symbols) if previous_symbols else []

    entities = _read_json(entities_path, [])
    translations = _read_json(translations_path, [])
    existing = {row["ticker"] for row in entities if row.get("listing_market") == "US"}
    policy = _read_json(
        settings.seed_dir / "research_universe.json",
        {},
    )

    manual_include = {
        str(ticker).upper()
        for ticker in policy.get(
            "us_auto_include_tickers", []
        )
    }

    excluded_ids = set(
        policy.get("excluded_etf_ids", [])
    )

    def eligible_candidate(ticker):
        if (
            f"US-{ticker}" in excluded_ids
            or f"US-{ticker}" in retired_ids
        ):
            return False

        return (
            ticker in manual_include
            or candidate_scope(
                official_by_ticker[ticker]["name"]
            ) is not None
        )

    all_missing = current_symbols - existing
    relevant_missing = sorted(
        ticker
        for ticker in all_missing
        if eligible_candidate(ticker)
    )
    pending = (
        set(previous_candidates.get("pending_enrollment", []))
        | set(previous_candidates.get("capacity_deferred", []))
        | set(newly_listed)
    )

    pending = {
        ticker
        for ticker in pending
        if ticker in current_symbols
        and ticker not in existing
        and eligible_candidate(ticker)
    }

    eligible = sorted(pending)
    if previous_symbols:
        disappeared = previous_symbols - current_symbols
        if len(disappeared) > max(
            10, len(previous_symbols) * 0.03
        ):
            raise RuntimeError(
                "Incomplete official US ETF directory"
            )

    scope_priority = {
        "ai_technology": 1,
        "broad_market": 2,
        "macro": 3,
    }

    eligible.sort(
        key=lambda ticker: (
            0 if ticker in manual_include else
            scope_priority.get(
                candidate_scope(
                    official_by_ticker[ticker]["name"]
                ),
                9,
            ),
            ticker,
        )
    )

    capacity_deferred = []

    if policy.get("enforce", False):
        limit = policy["limits"]["US"]
        states = policy.get("states", {})

        occupied = sum(
            row.get("listing_market") == "US"
            and row.get("active", True)
            and states.get(row["etf_id"]) == "ACTIVE"
            for row in entities
        )

        remaining = max(0, limit - occupied)

        capacity_deferred = eligible[remaining:]
        eligible = eligible[:remaining]

    added: list[str] = []
    if apply_new:
        translation_ids = {row["etf_id"] for row in translations}
        for ticker in eligible:
            source = official_by_ticker[ticker]
            etf_id = f"US-{ticker}"
            entities.append(
                {
                    "etf_id": etf_id,
                    "ticker": ticker,
                    "quote_symbol": ticker,
                    "name": source["name"],
                    "short_name": ticker,
                    "listing_market": "US",
                    "listing_exchange": source["listing_exchange"],
                    "currency": "USD",
                    "benchmark_symbol": "SPY",
                    "benchmark_name": "Pending research",
                    "active": True,
                    "product_status": "active",
                    "first_seen_at": today.isoformat(),
                }
            )
            if etf_id not in translation_ids:
                # Keep the UI complete until a reviewed Traditional Chinese name is supplied.
                translations.append({"etf_id": etf_id, "name_zh": source["name"]})
            added.append(ticker)
        for row in entities:
            if row.get("listing_market") != "US":
                continue

            ticker = row["ticker"]

            if row["etf_id"] in retired_ids:
                row["active"] = False
                row["product_status"] = "delisted"
                row.pop("official_missing_since", None)
                continue

            if ticker in official_by_ticker:
                source = official_by_ticker[ticker]

                row["name"] = source["name"]
                row["listing_exchange"] = source[
                    "listing_exchange"
                ]

                row.pop("official_missing_since", None)

                if row.get("product_status") == "directory_inactive":
                    row["active"] = True
                    row["product_status"] = "active"

            elif row.get("active", True):
                missing_since = row.setdefault(
                    "official_missing_since",
                    today.isoformat()
                )

                if missing_since < today.isoformat():
                    row["active"] = False
                    row["product_status"] = "directory_inactive"

        _write_json(entities_path, entities)

        if added:
            _write_json(translations_path, translations)

    generated_at = datetime.now(timezone.utc).isoformat()
    _write_json(
        candidates_path,
        {
            "generated_at": generated_at,
            "official_count": len(current_symbols),
            "new_since_previous_snapshot": newly_listed,
            "relevant_missing_from_curated_seed": relevant_missing,
            "auto_enrolled": added,
            "capacity_deferred": capacity_deferred,
            "pending_enrollment": sorted(
                pending - set(added)
            ),
        },
    )
    _write_json(
        snapshot_path,
        {"generated_at": generated_at, "source": "Nasdaq Trader Symbol Directory", "symbols": sorted(current_symbols)},
    )
    return {
        "official_count": len(current_symbols),
        "new_since_previous_snapshot": len(newly_listed),
        "official_not_curated": len(all_missing),
        "relevant_missing_from_curated_seed": len(relevant_missing),
        "added": added,
        "baseline_created": not bool(previous_symbols),
    }
