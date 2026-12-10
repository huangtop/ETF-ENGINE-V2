from __future__ import annotations

import hashlib
from datetime import datetime
import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any
from uuid import uuid4

from etf_engine.services.display_translations import load_holding_translations
from etf_engine.services.holdings_history import COVERAGE
from etf_engine.settings import settings


SCHEMA_VERSION = "1.0"
EVENT_TYPES = [
    "ENTERED_TOP_HOLDINGS",
    "EXITED_TOP_HOLDINGS",
    "WEIGHT_INCREASED",
    "WEIGHT_DECREASED",
    "UNCHANGED",
]



def comparison_metadata(previous, current):
    def provider_date(row):
        value = row.get("provider_as_of")
        if not value:
            return None
        try:
            return datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            ).date().isoformat()
        except (ValueError, TypeError):
            return None

    start = provider_date(previous)
    end = provider_date(current)

    if not start or not end:
        status = "MISSING_PROVIDER_DATES"
    elif start >= end:
        status = "NON_INCREASING_PROVIDER_DATES"
    else:
        status = "DATED_SNAPSHOT_DIFFERENCE"

    return {
        "previous_provider_as_of": start,
        "current_provider_as_of": end,
        "comparison_status": status,
        "comparison_basis": "provider_as_of",
        "official_verified": False,
        "trade_inference_allowed": False,
        "requested_week_match": None,
    }



def phase7_comparison(
    previous_observation,
    current_observation,
    previous,
    current,
):
    from datetime import date

    def parse(value):
        if not value:
            return None
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None

    previous_date = parse(
        previous_observation.get("provider_as_of")
    )

    current_date = parse(
        current_observation.get("provider_as_of")
    )

    previous_source = (
        previous.get("source") if previous else None
    )

    current_source = (
        current.get("source") if current else None
    )

    previous_coverage = previous_observation.get(
        "coverage"
    )

    current_coverage = current_observation.get(
        "coverage"
    )

    comparable = False

    if previous is None or current is None:
        status = "TOP_HOLDINGS_MEMBERSHIP_CHANGE"

    elif not previous_date or not current_date:
        status = "MISSING_PROVIDER_DATES"

    elif current_date <= previous_date:
        status = "NON_INCREASING_PROVIDER_DATES"

    elif (
        not previous_source
        or previous_source != current_source
    ):
        status = "SOURCE_MISMATCH"

    elif (
        not previous_coverage
        or previous_coverage != current_coverage
    ):
        status = "COVERAGE_MISMATCH"

    else:
        status = "DATED_SNAPSHOT_DIFFERENCE"
        comparable = True

    return {
        "comparison_status": status,
        "comparison_basis": "provider_as_of",
        "previous_provider_as_of": (
            previous_date.isoformat()
            if previous_date else None
        ),
        "current_provider_as_of": (
            current_date.isoformat()
            if current_date else None
        ),
        "comparable_delta_weight": (
            round(
                float(current["weight"])
                - float(previous["weight"]),
                8,
            )
            if comparable else None
        ),
        "trade_inference_allowed": False,
        "official_verified": False,
    }





class HoldingsChangeExporter:
    """Build deterministic, inference-free public changes from history snapshots."""

    def __init__(
        self,
        history_dir: Path | None = None,
        public_dir: Path | None = None,
        translations_path: Path | None = None,
    ) -> None:
        self.history_dir = history_dir or settings.root / "data" / "history" / "holdings"
        self.public_dir = public_dir or settings.public_dir / "history" / "holdings"
        self.translations = load_holding_translations(translations_path)

    def build(self) -> dict[str, Any]:
        observations_document = self._read(
            self.history_dir / "observations.json",
            {"observations": []},
        )
        history_manifest = self._read(self.history_dir / "manifest.json", {})
        observations_by_etf: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for observation in observations_document.get("observations", []):
            if observation.get("content_changed"):
                observations_by_etf[observation["etf_id"]].append(observation)

        recent_changes: list[dict[str, Any]] = []
        total_transitions = 0
        total_events = 0

        for etf_id, observations in sorted(observations_by_etf.items()):
            transitions = []
            previous = None
            for current in observations:
                if previous is not None:
                    transition = self._transition(etf_id, previous, current)
                    transitions.append(transition)
                    total_events += len(transition["changes"])
                previous = current

            if not transitions:
                continue

            total_transitions += len(transitions)

            for change in transitions[-1]["changes"]:
                recent = dict(change)

                recent.update({
                    "selection": "latest_content_transition",
                    "comparison_basis": (
                        "provider_as_of"
                        if recent.get("previous_provider_as_of")
                        and recent.get("current_provider_as_of")
                        else "observed_at"
                    ),
                    "trade_inference_allowed": False,
                })

                if (
                    not recent.get("previous_source")
                    or recent.get("previous_source")
                    != recent.get("current_source")
                ):
                    recent["delta_weight"] = None
                    recent["comparable_delta_weight"] = None

                recent_changes.append(recent)


            self._write_atomic(
                self.public_dir / f"{etf_id}.json",
                {
                    "schema_version": SCHEMA_VERSION,
                    "etf_id": etf_id,
                    "coverage": COVERAGE,
                    "transition_count": len(transitions),
                    "latest_transition": transitions[-1],
                    "transitions": transitions,
                },
            )

        # Filter the current index only; preserve all ETF histories.
        from etf_engine.repository import SeedRepository
        from etf_engine.services.research_policy import load_policy

        manager = load_policy(settings.seed_dir)

        if manager.enforce:
            selected_ids = {
                entity.etf_id
                for entity in manager.select(
                    SeedRepository().entities()
                )
            }

            recent_changes = [
                row for row in recent_changes
                if row["etf_id"] in selected_ids
            ]

        generated_at = history_manifest.get("updated_at")
        latest_document = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": generated_at,
            "coverage": COVERAGE,
            "selection": "latest_transition_per_etf",
            "changes": recent_changes,
        }
        self._write_atomic(self.public_dir / "latest_changes.json", latest_document)

        manifest = {
            "schema_version": SCHEMA_VERSION,
            "history_type": "etf_holdings_changes",
            "generated_at": generated_at,
            "coverage": COVERAGE,
            "event_types": EVENT_TYPES,
            "etf_count": sum(
                1 for observations in observations_by_etf.values() if len(observations) >= 2
            ),
            "transition_count": total_transitions,
            "event_count": total_events,
            "latest_event_count": len(recent_changes),
            "latest_changes": "latest_changes.json",
            "etf_history_pattern": "<etf_id>.json",
            "identity_mapping": "not_included",
            "importance_scoring": "not_included",
        }
        self._write_atomic(self.public_dir / "manifest.json", manifest)
        return manifest

    def _transition(
        self,
        etf_id: str,
        previous_observation: dict[str, Any],
        current_observation: dict[str, Any],
    ) -> dict[str, Any]:
        previous_snapshot = self._snapshot(previous_observation["snapshot_id"])
        current_snapshot = self._snapshot(current_observation["snapshot_id"])
        previous = {row["holding_symbol"]: row for row in previous_snapshot["holdings"]}
        current = {row["holding_symbol"]: row for row in current_snapshot["holdings"]}
        changes = [
            self._change(
                etf_id,
                symbol,
                previous.get(symbol),
                current.get(symbol),
                previous_observation,
                current_observation,
            )
            for symbol in sorted(set(previous) | set(current))
        ]
        return {
            **comparison_metadata(
                previous_observation, current_observation
            ),
            "transition_id": current_observation["observation_id"],
            "etf_id": etf_id,
            "coverage": COVERAGE,
            "previous_snapshot_id": previous_observation["snapshot_id"],
            "current_snapshot_id": current_observation["snapshot_id"],
            "previous_observed_at": previous_observation["observed_at"],
            "current_observed_at": current_observation["observed_at"],
            "changes": changes,
        }

    def _change(
        self,
        etf_id: str,
        symbol: str,
        previous: dict[str, Any] | None,
        current: dict[str, Any] | None,
        previous_observation: dict[str, Any],
        current_observation: dict[str, Any],
    ) -> dict[str, Any]:
        previous_weight = float(previous["weight"]) if previous else None
        current_weight = float(current["weight"]) if current else None
        if previous is None:
            change_type = "ENTERED_TOP_HOLDINGS"
        elif current is None:
            change_type = "EXITED_TOP_HOLDINGS"
        elif current_weight > previous_weight:
            change_type = "WEIGHT_INCREASED"
        elif current_weight < previous_weight:
            change_type = "WEIGHT_DECREASED"
        else:
            change_type = "UNCHANGED"

        delta_weight = (
            round(current_weight - previous_weight, 8)
            if current_weight is not None
            and previous_weight is not None
            else None
        )
        identity = "|".join(
            [
                etf_id,
                symbol,
                previous_observation["snapshot_id"],
                current_observation["snapshot_id"],
                current_observation["observed_at"],
            ]
        )
        translation = self.translations.get(symbol, {})
        name_en = translation.get("name_en")
        name_zh = translation.get("name_zh")
        display_name = name_zh or name_en or symbol
        bilingual_name = f"{name_en}（{name_zh}）" if name_en and name_zh else display_name
        return {
            **comparison_metadata(
                previous_observation, current_observation
            ),
            "comparable_delta_weight": (
                delta_weight
                if previous_weight is not None
                and current_weight is not None
                and previous.get("source") == current.get("source")
                and comparison_metadata(
                    previous_observation, current_observation
                )["comparison_status"] == "DATED_SNAPSHOT_DIFFERENCE"
                else None
            ),
            "event_id": hashlib.sha256(identity.encode("utf-8")).hexdigest(),
            "etf_id": etf_id,
            "holding_symbol": symbol,
            "holding_name_en": name_en,
            "holding_name_zh": name_zh,
            "holding_display_name": display_name,
            "holding_display_label": f"({symbol}){display_name}",
            "holding_bilingual_name": bilingual_name,
            "previous_weight": previous_weight,
            "current_weight": current_weight,
            "delta_weight": delta_weight,
            "change_type": change_type,
            "previous_source": previous.get("source") if previous else None,
            "current_source": current.get("source") if current else None,
            "previous_snapshot_id": previous_observation["snapshot_id"],
            "current_snapshot_id": current_observation["snapshot_id"],
            "previous_observed_at": previous_observation["observed_at"],
            "current_observed_at": current_observation["observed_at"],
            "coverage": COVERAGE,
            **phase7_comparison(
                previous_observation,
                current_observation,
                previous,
                current,
            ),
        }

    def _snapshot(self, snapshot_id: str) -> dict[str, Any]:
        return self._read(self.history_dir / "snapshots" / f"{snapshot_id}.json", {})

    @staticmethod
    def _read(path: Path, default: dict[str, Any]) -> dict[str, Any]:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _write_atomic(path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(
                json.dumps(
                    data,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                ) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
