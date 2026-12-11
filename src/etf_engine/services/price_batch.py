"""Bounded Yahoo price preparation without bypassing validation."""

from collections import defaultdict

from etf_engine.services.provider_health import (
    is_provider_limit_error,
)


class PriceBatch:
    def __init__(
        self, service, entities, start, end,
        circuit, batch_size=10, end_for=None,
    ):
        if not 1 <= batch_size <= 50:
            raise ValueError("INVALID_PRICE_BATCH_SIZE")

        self.service = service
        self.start = start
        self.end = end
        self.end_for = end_for or (
            lambda entity: self.end
        )
        self.circuit = circuit
        self.batch_size = batch_size
        self.groups = defaultdict(list)
        self.prepared = set()

        self.provider = next(
            (
                provider
                for provider in getattr(service, "providers", [])
                if provider.name == "yahoo"
                and callable(getattr(provider, "prepare", None))
            ),
            None,
        )

        if (
            self.provider is None
            or not callable(
                getattr(service, "fetch_start_for", None)
            )
        ):
            self.provider = None
            return

        for entity in entities:
            fetch_start = service.fetch_start_for(
                entity, start
            )

            symbol = entity.quote_symbol.strip().upper()

            fetch_end = self.end_for(entity)

            fetch_start = min(fetch_start, fetch_end)

            group = (fetch_start, fetch_end)

            if symbol not in self.groups[group]:
                self.groups[group].append(symbol)

    def prepare_for(self, entity):
        if self.provider is None or self.circuit.halted:
            return

        fetch_start = self.service.fetch_start_for(
            entity, self.start
        )

        fetch_end = self.end_for(entity)

        fetch_start = min(fetch_start, fetch_end)

        symbol = entity.quote_symbol.strip().upper()
        key = (symbol, fetch_start, fetch_end)

        if key in self.prepared:
            return

        candidates = [symbol] + [
            other
            for other in self.groups.get((fetch_start, fetch_end), [])
            if other != symbol
        ]

        selected = [
            other for other in candidates
            if (other, fetch_start, fetch_end)
            not in self.prepared
        ][:self.batch_size]

        results = self.provider.prepare(
            selected, fetch_start, fetch_end
        )

        for other in selected:
            self.prepared.add(
                (other, fetch_start, fetch_end)
            )

        # Count a failed batch once, not once per ticker.
        # A single response may affect every ticker in the batch.
        limit_errors = [
            str(result)
            for result in results.values()
            if isinstance(result, Exception)
            and is_provider_limit_error(str(result))
        ]

        if limit_errors:
            self.circuit.observe([limit_errors[0]])

    def has_prepared_success(self, entity):
        if self.provider is None:
            return False

        fetch_start = self.service.fetch_start_for(
            entity, self.start
        )

        fetch_end = self.end_for(entity)

        fetch_start = min(fetch_start, fetch_end)

        return self.provider.has_prepared_success(
            entity.quote_symbol,
            fetch_start,
            fetch_end,
        )

    def stats(self):
        return {
            "enabled": self.provider is not None,
            "batch_size": self.batch_size,
            "prepared_requests": len(self.prepared),
            "download_calls": getattr(
                self.provider, "download_calls", 0
            ),
            "batch_download_calls": getattr(
                self.provider, "batch_download_calls", 0
            ),
        }


def observe_price_errors(circuit, errors):
    """Do not count prepared batch failures a second time."""
    new_errors = [
        error for error in errors
        if "YAHOO_PREPARED_FAILURE:" not in str(error)
        and "provider_rate_limit_circuit_open" not in str(error)
    ]

    if new_errors:
        circuit.observe(new_errors)
