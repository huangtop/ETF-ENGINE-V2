"""Explicit ETF retirement and corporate-event validation."""

import re
from datetime import date
from urllib.parse import urlparse


EVENT_TYPES = {
    "merger",
    "liquidation",
    "ticker_change",
    "delisting",
}


def validate_retirements(rows, today=None):
    today = today or date.today()

    if not isinstance(rows, list):
        raise ValueError("INVALID_RETIREMENT_REGISTRY")

    seen = set()
    successors = {}

    def valid_id(value):
        return (
            isinstance(value, str)
            and re.fullmatch(
                r"(TW|US)-[A-Z0-9._-]+", value
            ) is not None
        )

    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("INVALID_RETIREMENT_ROW")

        etf_id = row.get("etf_id")

        if not valid_id(etf_id):
            raise ValueError("INVALID_RETIREMENT_ID")

        if etf_id in seen:
            raise ValueError("DUPLICATE_RETIREMENT_ID")

        seen.add(etf_id)

        if row.get("reason") != "delisted":
            raise ValueError("INVALID_RETIREMENT_REASON")

        event = row.get("event_type")
        removed_raw = row.get("removed_from_universe_at")

        # Legacy retirement records may omit the date.
        if removed_raw is None:
            if event is not None:
                raise ValueError("MISSING_RETIREMENT_DATE")
            continue

        removed = date.fromisoformat(removed_raw)

        if removed > today:
            raise ValueError("FUTURE_RETIREMENT")

        if event is None:
            continue

        if event not in EVENT_TYPES:
            raise ValueError("INVALID_LIFECYCLE_EVENT")

        effective = date.fromisoformat(
            row["effective_date"]
        )

        if effective > removed:
            raise ValueError("PREMATURE_RETIREMENT")

        url = urlparse(row.get("source_url", ""))

        if url.scheme != "https" or not url.hostname:
            raise ValueError("MISSING_EVENT_SOURCE")

        successor = row.get("successor_etf_id")

        if event in {"merger", "ticker_change"}:
            if not valid_id(successor):
                raise ValueError("MISSING_SUCCESSOR_ID")

            if successor == etf_id:
                raise ValueError("SELF_SUCCESSOR")

            successors[etf_id] = successor

        elif successor is not None:
            raise ValueError("UNEXPECTED_SUCCESSOR")

    for etf_id in successors:
        visited = set()
        current = etf_id

        while current in successors:
            if current in visited:
                raise ValueError("LIFECYCLE_SUCCESSOR_CYCLE")

            visited.add(current)
            current = successors[current]

    return rows
