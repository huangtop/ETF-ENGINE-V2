from datetime import date, timedelta
from pathlib import Path

from etf_engine.settings import settings

import pandas as pd

from etf_engine.models import ETFEntity
from etf_engine.providers.twse import TWSEPriceProvider
from etf_engine.providers.yahoo import YahooPriceProvider
from etf_engine.repository import PriceRepository


class PriceService:
    repair_lookback_days = 30

    def __init__(self, repo=None, providers=None):
        self.repo = repo or PriceRepository()
        self.providers = providers or [TWSEPriceProvider(), YahooPriceProvider()]
        self.last_fetch_errors: list[str] = []
        self.used_cached_fallback = False

    def sync(self, entity: ETFEntity, start: date, end: date) -> pd.DataFrame:
        self.last_fetch_errors = []
        self.used_cached_fallback = False
        existing = self.repo.load(entity.etf_id)
        fetch_start = start
        if not existing.empty:
            last = pd.Timestamp(existing.index.max()).date()
            fetch_start = max(start, last - timedelta(days=self.repair_lookback_days))

        errors = []
        fresh = pd.DataFrame()
        for provider in self.providers:
            if not provider.supports(entity):
                continue

            if (
                not existing.empty
                and "source" in existing
                and existing["source"].eq("yahoo").any()
                and provider.name == "twse"
            ):
                continue

            try:
                fresh = provider.fetch(entity, fetch_start, end)
                if not fresh.empty:
                    break
            except Exception as exc:
                errors.append(f"{provider.name}: {exc}")

        self.last_fetch_errors = errors

        if fresh.empty:
            if existing.empty:
                raise RuntimeError("; ".join(errors) or "no provider data")
            self.used_cached_fallback = True
            return existing.loc[str(start) : str(end)]

        combined = pd.concat(
            [existing, fresh]
        ).sort_index() if not existing.empty else fresh

        combined = combined[
            ~combined.index.duplicated(keep="last")
        ]

        repair_required = False

        if not existing.empty:
            if "stock_splits" in fresh:
                splits = fresh["stock_splits"].fillna(0)

                for day, ratio in splits.items():
                    if not ratio:
                        continue

                    old_ratio = 0

                    if (
                        "stock_splits" in existing
                        and day in existing.index
                    ):
                        old_ratio = existing.at[
                            day, "stock_splits"
                        ]

                    if pd.isna(old_ratio) or old_ratio != ratio:
                        repair_required = True

            # Detect changes to the historical adjustment basis.
            if (
                "adj_close" in existing
                and "adj_close" in fresh
            ):
                overlap = existing.index.intersection(
                    fresh.index
                )

                if len(overlap):
                    old = existing.loc[overlap, "adj_close"]
                    new = fresh.loc[overlap, "adj_close"]
                    ratio = (new / old).dropna()

                    if (
                        (ratio < 0.80) | (ratio > 1.25)
                    ).any():
                        repair_required = True

        try:
            self._validate_price_discontinuity(
                existing, combined
            )
        except ValueError:
            repair_required = True

        if repair_required:
            try:
                yahoo = next(
                    provider for provider in self.providers
                    if provider.name == "yahoo"
                )

                repair_start = start

                if not existing.empty:
                    repair_start = min(
                        start,
                        pd.Timestamp(
                            existing.index.min()
                        ).date()
                    )

                repaired = yahoo.fetch(
                    entity, repair_start, end
                ).sort_index()

                if (
                    repaired.empty
                    or "adj_close" not in repaired
                    or len(
                        existing.index.difference(
                            repaired.index
                        )
                    )
                    or len(
                        fresh.index.difference(
                            repaired.index
                        )
                    )
                ):
                    raise ValueError(
                        "Incomplete adjusted price refresh"
                    )

                self._validate_price_discontinuity(
                    pd.DataFrame(), repaired
                )

                combined = repaired

            except Exception as exc:
                self.last_fetch_errors.append(
                    f"CORPORATE_ACTION_REPAIR: {exc}"
                )

                if existing.empty:
                    raise

                self.used_cached_fallback = True
                return existing.loc[str(start):str(end)]

        combined = combined[~combined.index.duplicated(keep="last")]
        self._validate_combined(existing, combined)
        try:
            self._validate_price_discontinuity(
                existing, combined
            )
        except ValueError as exc:
            self.last_fetch_errors.append(str(exc))
            if existing.empty:
                raise
            self.used_cached_fallback = True
            return existing.loc[str(start):str(end)]

        self.repo.save(entity.etf_id, combined)
        return combined.loc[str(start) : str(end)]

    @staticmethod
    def _validate_combined(existing: pd.DataFrame, combined: pd.DataFrame) -> None:
        if combined.empty:
            raise ValueError("refusing to replace price cache with empty data")
        if not isinstance(combined.index, pd.DatetimeIndex):
            raise ValueError("price cache index must be a DatetimeIndex")
        if combined.index.has_duplicates or not combined.index.is_monotonic_increasing:
            raise ValueError("price cache dates must be unique and sorted")
        if "close" not in combined and "adj_close" not in combined:
            raise ValueError("price cache requires close or adj_close")
        if not existing.empty:
            lost_dates = existing.index.difference(combined.index)
            if len(lost_dates):
                raise ValueError("price refresh would remove historical dates")


    @staticmethod
    def _validate_price_discontinuity(existing, combined):
        """Quarantine suspicious new price discontinuities."""
        import pandas as pd

        column = (
            "adj_close"
            if "adj_close" in combined.columns
            else "close"
        )

        prices = pd.to_numeric(
            combined[column], errors="coerce"
        ).dropna()

        if (prices <= 0).any():
            raise ValueError(
                "NON_POSITIVE_PRICE: cache not updated"
            )

        ratios = prices / prices.shift(1)

        suspicious = ratios[
            (ratios <= 0.55) | (ratios >= 1.8)
        ]

        old_ratios = pd.Series(dtype=float)

        if not existing.empty and column in existing:
            old_prices = pd.to_numeric(
                existing[column], errors="coerce"
            ).dropna()

            old_ratios = old_prices / old_prices.shift(1)

        for day, ratio in suspicious.items():
            previous = old_ratios.get(day)

            if previous is not None and pd.notna(previous):
                if abs(float(previous) - float(ratio)) < 0.001:
                    continue

            raise ValueError(
                f"PRICE_DISCONTINUITY: {day}, "
                f"ratio={ratio:.6f}; "
                "possible split or reverse split; "
                "cache not updated"
            )
