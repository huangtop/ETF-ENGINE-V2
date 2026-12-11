from __future__ import annotations

import json
from pathlib import Path


class UniverseManager:

    VALID_STATES = {
        "ACTIVE",
        "WATCHLIST",
        "PAUSED",
        "ARCHIVED",
    }

    def __init__(self, config=None):
        self.config = config or {}
        self.enforce = self.config.get("enforce", False)

        if type(self.enforce) is not bool:
            raise ValueError("Invalid enforce flag")

        self.limits = self.config.get(
            "limits", {"TW": 400, "US": 400}
        )

        self.states = self.config.get("states", {})
        self.retired_ids = set()

        for market in ("TW", "US"):
            limit = self.limits.get(market)
            maximum = 400 if market == "TW" else 800

            if type(limit) is not int or not 1 <= limit <= maximum:
                raise ValueError("Invalid market limit")

        for eid, state in self.states.items():
            if state not in self.VALID_STATES:
                raise ValueError(
                    f"Invalid research state: {eid}"
                )

    @classmethod
    def load(cls, path):
        path = Path(path)

        if not path.exists():
            return cls()

        manager = cls(json.loads(
            path.read_text(encoding="utf-8")
        ))
        retired_path = path.parent / "retired_entities.json"
        from etf_engine.services.lifecycle_registry import (
            validate_retirements,
        )

        if retired_path.exists():
            manager.retired_ids = {
                row["etf_id"]
                for row in validate_retirements(
                    json.loads(
                        retired_path.read_text(encoding="utf-8")
                    )
                )
                if row.get("reason") == "delisted"
            }
        return manager

    def research_status(self, etf_id):
        default = "WATCHLIST" if self.enforce else "ACTIVE"
        return self.states.get(etf_id, default)

    def select(self, entities):
        eligible = [
            entity for entity in entities
            if entity.active
            and entity.etf_id not in self.retired_ids
            and (
                not self.enforce
                or self.research_status(entity.etf_id) == "ACTIVE"
            )
        ]

        counts = {
            market: sum(
                e.listing_market == market
                for e in eligible
            )
            for market in ("TW", "US")
        }

        if self.enforce:
            for market, count in counts.items():
                if self.limits[market] > 0 and count > self.limits[market]:
                    raise ValueError(
                        f"{market} universe exceeds limit: "
                        f"{count}/{self.limits[market]}"
                    )

        return eligible

    @classmethod
    def enroll_new(cls, seed_dir):
        seed_dir = Path(seed_dir)
        path = seed_dir / "research_universe.json"

        if not path.exists():
            return

        manager = cls.load(path)

        if not manager.enforce:
            return

        entities = json.loads(
            (seed_dir / "entities.json").read_text()
        )

        excluded = set(
            manager.config.get("excluded_etf_ids", [])
        )

        states = manager.states

        for market in ("TW", "US"):
            rows = [
                row for row in entities
                if row["listing_market"] == market
                and row.get("active", True)
                and row["etf_id"] not in excluded
                and row["etf_id"] not in manager.retired_ids
            ]

            count = sum(
                states.get(row["etf_id"]) == "ACTIVE"
                for row in rows
            )

            rows.sort(key=lambda row: (
                row["etf_id"] in states,
                row["etf_id"]
            ))

            for row in rows:
                eid = row["etf_id"]

                if states.get(eid) in {
                    "ACTIVE", "PAUSED", "ARCHIVED"
                }:
                    continue

                if (
                    manager.limits[market] == 0
                    or count < manager.limits[market]
                ):
                    states[eid] = "ACTIVE"
                    count += 1
                else:
                    states[eid] = "WATCHLIST"

        manager.config["states"] = states

        content = json.dumps(
            manager.config,
            ensure_ascii=False,
            indent=2
        ) + "\\n"

        content = content.rstrip("\\n") + chr(10)

        if path.read_text() != content:
            path.write_text(content, encoding="utf-8")
