
from __future__ import annotations

from pathlib import Path

from etf_engine.services.universe_manager import UniverseManager


def load_policy(seed_dir: Path):
    manager = UniverseManager.load(
        seed_dir / "research_universe.json"
    )
    return manager


def validate_policy(manager, entities):
    if not manager.enforce:
        return

    entities = list(entities)

    selected = manager.select(
        entities
    )

    active_ids = {
        entity.etf_id for entity in selected
    }

    protected = set(
        manager.config.get("protected_etf_ids", [])
    )

    excluded = set(
        manager.config.get("excluded_etf_ids", [])
    )

    conflict = protected & excluded

    if conflict:
        raise ValueError(
            f"Protected/excluded conflict: {sorted(conflict)}"
        )

    inactive_ids = {
        entity.etf_id for entity in entities
        if not entity.active
    }

    missing = protected - active_ids - inactive_ids

    if missing:
        raise ValueError(
            f"Protected ETFs not active: {sorted(missing)}"
        )

    forbidden = active_ids & excluded

    if forbidden:
        raise ValueError(
            f"Excluded ETFs active: {sorted(forbidden)}"
        )



def research_entities(entities, seed_dir):
    entities = list(entities)

    manager = load_policy(seed_dir)

    validate_policy(
        manager, entities
    )

    if not manager.enforce:
        return entities

    return manager.select(
        entities
    )


def bounded_rotation(
    entities,
    limit,
    cursor=None,
    priority_ids=None,
):
    entities = list(entities)

    if limit <= 0 or len(entities) <= limit:
        return entities, cursor

    priority_ids = set(priority_ids or ())

    ordered = sorted(
        entities,
        key=lambda entity: (
            entity.etf_id not in priority_ids,
            entity.etf_id,
        )
    )

    # Rotate across both priority and normal groups.
    # Reserve at least one normal slot when possible.
    priority = [
        e for e in ordered
        if e.etf_id in priority_ids
    ]

    normal = [
        e for e in ordered
        if e.etf_id not in priority_ids
    ]

    def rotate(group, previous):
        if not previous:
            return group

        return (
            [e for e in group if e.etf_id > previous]
            + [e for e in group if e.etf_id <= previous]
        )

    if isinstance(cursor, dict):
        pc = cursor.get("priority")
        nc = cursor.get("normal")
    else:
        pc = nc = cursor

    if priority and normal and limit > 1:
        priority_quota = min(
            len(priority),
            max(1, int(limit * 0.6)),
        )
    elif priority:
        priority_quota = min(
            len(priority), limit
        )
    else:
        priority_quota = 0

    if limit == 1 and priority and normal:
        priority_quota = 0 if pc and not nc else 1

    p = rotate(priority, pc)[:priority_quota]

    n = rotate(normal, nc)[:limit - len(p)]

    if len(p) + len(n) < limit:
        used = {e.etf_id for e in p + n}
        extra = [
            e for e in rotate(priority, pc)
            if e.etf_id not in used
        ]
        p.extend(extra[:limit - len(p) - len(n)])

    return p + n, {
        "priority": p[-1].etf_id if p else pc,
        "normal": n[-1].etf_id if n else nc,
    }
