from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from etf_engine.models import ETFEntity
from etf_engine.providers.holdings import (
    FuhwaProvider,
    JkoamHoldingsProvider,
    ManualProvider,
    NomuraHoldingsProvider,
    UniPresidentHoldingsProvider,
    YahooProvider,
)
from etf_engine.services.holdings_history import HoldingsHistoryService
from etf_engine.settings import settings
from etf_engine.providers.ishares_holdings import IsharesHoldingsProvider
from etf_engine.providers.vaneck_holdings import VaneckHoldingsProvider


@dataclass(frozen=True)
class HoldingSyncResult:
    rows: list[dict[str, Any]]
    fetched: bool
    source: str | None = None
    errors: tuple[str, ...] = ()


class HoldingService:
    """Fetch and cache ETF holdings without replacing last-known-good on failure."""

    def path(self, etf_id: str) -> Path:
        return settings.normalized_dir / "holdings" / f"{etf_id}.json"

    def load(self, etf_id: str) -> list[dict[str, Any]]:
        path = self.path(etf_id)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def __init__(
        self,
        providers=None,
        history: HoldingsHistoryService | None = None,
        yahoo_circuit=None,
    ):
        self.providers = providers or [
            ManualProvider(),
            FuhwaProvider(),
            UniPresidentHoldingsProvider(),
            NomuraHoldingsProvider(),
            JkoamHoldingsProvider(),
            IsharesHoldingsProvider(),
            VaneckHoldingsProvider(),
            YahooProvider(),
        ]
        self.history = history or HoldingsHistoryService()
        self.yahoo_circuit = yahoo_circuit

    def sync(self, entity: ETFEntity) -> list[dict[str, Any]]:
        """Preserve the original list-returning API for callers."""
        return self.sync_with_status(entity).rows

    def sync_with_status(self, entity: ETFEntity) -> HoldingSyncResult:
        self.recover_pending_update(entity.etf_id)

        errors = []
        for provider in self.providers:
            if (
                provider.name == "yahoo"
                and self.yahoo_circuit is not None
                and self.yahoo_circuit.halted
            ):
                errors.append("yahoo: provider_rate_limit_circuit_open")
                continue
            try:
                rows = provider.fetch(entity)
            except Exception as exc:
                errors.append(f"{provider.name}: {exc}")
                if (
                    provider.name == "yahoo"
                    and self.yahoo_circuit is not None
                ):
                    self.yahoo_circuit.observe([str(exc)])
                if getattr(provider, "authoritative", False) and provider.supports(entity):
                    break
                continue
            if not rows:
                if getattr(provider, "authoritative", False) and provider.supports(entity):
                    errors.append(f"{provider.name}: official holdings were empty")
                    break
                continue

            rows = self._preserve_unchanged_metadata(self.load(entity.etf_id), rows)

            provider_dates = {
                row.get("as_of")
                if not row.get("as_of_carried_forward")
                else None
                for row in rows
            }
            provider_as_of = provider_dates.pop() if len(provider_dates) == 1 else None
            generated_dates = {
                row.get("provider_generated_at")
                if not row.get("provider_generated_at_carried_forward")
                else None
                for row in rows
            }
            provider_generated_at = generated_dates.pop() if len(generated_dates) == 1 else None
            self._commit_update(
                entity.etf_id,
                rows,
                provider_generated_at=provider_generated_at,
                provider_as_of=provider_as_of,
                coverage=getattr(provider, "coverage", "top_holdings_only"),
            )
            return HoldingSyncResult(rows=rows, fetched=True, source=provider.name)

        # A failed refresh must leave both cache and history untouched.
        return HoldingSyncResult(
            rows=self.load(entity.etf_id),
            fetched=False,
            errors=tuple(errors),
        )

    def _pending_path(self, etf_id: str) -> Path:
        path = self.path(etf_id)
        return path.with_name(
            f".{path.stem}.pending_update.json"
        )

    def _commit_update(
        self,
        etf_id: str,
        rows: list[dict[str, Any]],
        *,
        provider_generated_at: str | None,
        provider_as_of: str | None,
        coverage: str,
    ) -> None:
        pending = self._pending_path(etf_id)

        if pending.exists():
            raise RuntimeError("HOLDINGS_UPDATE_ALREADY_PENDING")

        document = {
            "transaction_version": 1,
            "observation_id": f"holding-{etf_id}-{uuid4().hex}",
            "etf_id": etf_id,
            "rows": rows,
            "provider_generated_at": provider_generated_at,
            "provider_as_of": provider_as_of,
            "coverage": coverage,
        }

        self.history._write_atomic(pending, document)
        self.recover_pending_update(etf_id)

    def recover_pending_update(self, etf_id: str) -> bool:
        pending = self._pending_path(etf_id)

        if not pending.exists():
            return False

        document = json.loads(
            pending.read_text(encoding="utf-8")
        )

        required = {
            "transaction_version",
            "observation_id",
            "etf_id",
            "rows",
            "provider_generated_at",
            "provider_as_of",
            "coverage",
        }

        if (
            not isinstance(document, dict)
            or set(document) != required
            or document.get("transaction_version") != 1
            or document.get("etf_id") != etf_id
            or not isinstance(document.get("observation_id"), str)
            or not document["observation_id"]
            or not isinstance(document.get("rows"), list)
            or not document["rows"]
            or not isinstance(document.get("coverage"), str)
        ):
            raise ValueError("INVALID_HOLDINGS_UPDATE_JOURNAL")

        rows = document["rows"]

        # Validate before replacing the current cache.
        json.dumps(rows, ensure_ascii=False, allow_nan=False)
        self.history._canonical_content(etf_id, rows)

        self.history.recover_pending_transaction()

        self._write_cache_atomic(etf_id, rows)

        self.history.record(
            etf_id,
            rows,
            provider_generated_at=document["provider_generated_at"],
            provider_as_of=document["provider_as_of"],
            coverage=document["coverage"],
            observation_id=document["observation_id"],
        )

        pending.unlink()
        return True

    @staticmethod
    def _preserve_unchanged_metadata(
        previous: list[dict[str, Any]],
        current: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        previous_by_symbol = {
            str(row.get("holding_symbol") or "").upper(): row for row in previous
        }
        merged = []
        for row in current:
            item = dict(row)
            old = previous_by_symbol.get(str(item.get("holding_symbol") or "").upper())
            same_content = old and (
                round(float(old.get("weight", -1)), 8)
                == round(float(item.get("weight", -2)), 8)
                and str(old.get("source") or "") == str(item.get("source") or "")
            )
            if same_content:
                for field in ("holding_name", "as_of", "provider_generated_at"):
                    if not item.get(field) and old.get(field):
                        item[field] = old[field]
                        if field in ("as_of", "provider_generated_at"):
                            item[f"{field}_carried_forward"] = True
            merged.append(item)
        return merged

    def _write_cache_atomic(self, etf_id: str, rows: list[dict[str, Any]]) -> None:
        path = self.path(etf_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(
                json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def overlap(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> dict[str, Any]:
    """Weighted overlap: sum of the lower weight for every shared holding."""
    # Allocation overlap must not include
    # leveraged derivative exposure.
    left = [
        x for x in left
        if x.get("weight_kind") != "exposure"
    ]
    right = [
        x for x in right
        if x.get("weight_kind") != "exposure"
    ]
    lmap = {x["holding_symbol"]: float(x["weight"]) for x in left}
    rmap = {x["holding_symbol"]: float(x["weight"]) for x in right}
    shared = sorted(set(lmap) & set(rmap))
    details = [
        {
            "holding_symbol": symbol,
            "left_weight": round(lmap[symbol], 6),
            "right_weight": round(rmap[symbol], 6),
            "overlap_weight": round(min(lmap[symbol], rmap[symbol]), 6),
        }
        for symbol in shared
    ]
    details.sort(key=lambda x: x["overlap_weight"], reverse=True)
    return {
        "overlap_ratio": round(sum(x["overlap_weight"] for x in details), 6),
        "shared_holdings_count": len(details),
        "shared_holdings": details,
    }
