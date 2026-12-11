"""Persistent scheduling state for repeated empty price responses."""

from datetime import date, timedelta

from etf_engine.services.provider_health import (
    is_provider_limit_error,
)


class PriceCooldown:
    threshold = 3
    cooldown_days = 3
    max_failure_gap_days = 7

    def __init__(self, state=None):
        self.state = {}

        if not isinstance(state, dict):
            return

        for key, row in state.items():
            if not isinstance(row, dict):
                continue

            try:
                count = int(row["count"])
                last = date.fromisoformat(row["last_empty"])
                until = row.get("until")

                if until is not None:
                    date.fromisoformat(until)

                if count < 1:
                    continue

            except (KeyError, ValueError, TypeError):
                continue

            self.state[key] = {
                "count": count,
                "last_empty": last.isoformat(),
                "until": until,
            }

    @staticmethod
    def is_empty_response(errors):
        messages = [str(error) for error in errors]

        return bool(messages) and all(
            "YAHOO_EMPTY_RESPONSE:" in message
            and not is_provider_limit_error(message)
            and "timeout" not in message.lower()
            and "CORPORATE_ACTION_REPAIR" not in message
            for message in messages
        )

    def active(self, etf_id, today):
        row = self.state.get(etf_id, {})
        until = row.get("until")

        return bool(
            until and date.fromisoformat(until) > today
        )

    def clear(self, etf_id):
        self.state.pop(etf_id, None)

    def observe(self, etf_id, today, errors):
        if not self.is_empty_response(errors):
            return False

        if self.active(etf_id, today):
            return True

        previous = self.state.get(etf_id, {})

        if previous.get("last_empty") == today.isoformat():
            return False

        count = previous.get("count", 0) + 1

        last_empty = previous.get("last_empty")

        if last_empty:
            previous_day = date.fromisoformat(
                last_empty
            )

            if today < previous_day:
                return False

            if (
                today - previous_day
            ).days > self.max_failure_gap_days:
                count = 1

        if previous.get("until"):
            count = 1

        until = None

        if count >= self.threshold:
            until = (
                today + timedelta(days=self.cooldown_days)
            ).isoformat()

        self.state[etf_id] = {
            "count": count,
            "last_empty": today.isoformat(),
            "until": until,
        }

        return until is not None
