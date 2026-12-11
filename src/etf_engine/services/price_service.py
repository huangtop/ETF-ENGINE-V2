from datetime import date, timedelta
from pathlib import Path

from etf_engine.settings import settings

import pandas as pd
import numpy as np

from etf_engine.models import ETFEntity
from etf_engine.providers.yahoo import YahooPriceProvider
from etf_engine.repository import PriceRepository


class PriceService:
    repair_lookback_days = 30

    def __init__(self, repo=None, providers=None):
        self.repo = repo or PriceRepository()
        self.providers = providers or [YahooPriceProvider()]
        self.last_fetch_errors: list[str] = []
        self.used_cached_fallback = False
        self.circuit = None

    def _trusted_cache(self, frame):
        if frame.empty:
            return False

        try:
            self._validate_combined(
                pd.DataFrame(), frame
            )
            self._validate_adjusted_history(frame)
        except (ValueError, TypeError):
            return False

        return True

    def fetch_start_for(self, entity, start):
        existing = self.repo.load(entity.etf_id)

        if existing.empty:
            return start

        if not self._trusted_cache(existing):
            if isinstance(existing.index, pd.DatetimeIndex):
                first = existing.index.min()

                if pd.notna(first):
                    return min(start, first.date())

            return start

        last = pd.Timestamp(existing.index.max()).date()

        return max(
            start,
            last - timedelta(days=self.repair_lookback_days),
        )

    def _fetch(self, provider, entity, start, end):
        if (
            provider.name == "yahoo"
            and self.circuit is not None
            and self.circuit.halted
        ):
            prepared = getattr(
                provider, "has_prepared", None
            )

            if not (
                callable(prepared)
                and prepared(
                    entity.quote_symbol, start, end
                )
            ):
                raise RuntimeError(
                    "provider_rate_limit_circuit_open"
                )

        if start > end:
            raise ValueError("INVALID_PRICE_DATE_RANGE")

        frame = provider.fetch(entity, start, end)

        if frame.empty:
            return frame

        if not isinstance(frame.index, pd.DatetimeIndex):
            raise ValueError("INVALID_PROVIDER_DATE_INDEX")

        if frame.index.hasnans:
            raise ValueError("INVALID_PROVIDER_DATE")

        mask = (
            (frame.index.date >= start)
            & (frame.index.date <= end)
        )

        return frame.loc[mask].copy()

    def sync(self, entity: ETFEntity, start: date, end: date) -> pd.DataFrame:
        self.last_fetch_errors = []
        self.used_cached_fallback = False
        existing = self.repo.load(entity.etf_id)
        untrusted_existing = (
            not existing.empty
            and not self._trusted_cache(existing)
        )

        if start > end:
            raise ValueError("INVALID_PRICE_DATE_RANGE")

        fetch_start = min(
            self.fetch_start_for(entity, start),
            end,
        )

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
                fresh = self._fetch(
                    provider, entity, fetch_start, end
                )
                if not fresh.empty:
                    adjusted = (
                        pd.to_numeric(fresh["adj_close"], errors="coerce")
                        if "adj_close" in fresh
                        else pd.Series(dtype=float)
                    )
                    if (
                        adjusted.empty
                        or adjusted.isna().any()
                        or not np.isfinite(adjusted).all()
                        or (adjusted <= 0).any()
                        or provider.name == "twse"
                        or (
                            "source" in fresh
                            and fresh["source"].astype(str).str.lower().eq("twse").any()
                        )
                    ):
                        errors.append(
                            f"{provider.name}: ADJUSTED_PRICE_UNAVAILABLE"
                        )
                        fresh = pd.DataFrame()
                        continue
                    break
            except Exception as exc:
                fresh = pd.DataFrame()
                errors.append(f"{provider.name}: {exc}")

        self.last_fetch_errors = errors

        if fresh.empty:
            if untrusted_existing:
                raise RuntimeError(
                    "UNTRUSTED_TWSE_CACHE: adjusted history must be rebuilt "
                    "before financial metrics can be refreshed"
                )
            if existing.empty:
                raise RuntimeError("; ".join(errors) or "no provider data")
            if not self._trusted_cache(existing):
                raise ValueError("UNTRUSTED_PRICE_CACHE")

            self.used_cached_fallback = True
            return existing.loc[str(start) : str(end)]

        if untrusted_existing:
            # Never merge Yahoo adjusted history with old TWSE raw prices.
            combined = fresh.sort_index()
        else:
            combined = (
                pd.concat([existing, fresh]).sort_index()
                if not existing.empty
                else fresh
            )

        combined = combined[
            ~combined.index.duplicated(keep="last")
        ]

        repair_required = False

        if not existing.empty and not untrusted_existing:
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
                    # Compare adjustment factors rather than adjusted
                    # prices alone. Ordinary close-price corrections
                    # must not trigger a full historical rebuild.
                    if (
                        "close" in existing
                        and "close" in fresh
                    ):
                        old_close = pd.to_numeric(
                            existing.loc[overlap, "close"],
                            errors="coerce",
                        )
                        new_close = pd.to_numeric(
                            fresh.loc[overlap, "close"],
                            errors="coerce",
                        )
                        old_adj = pd.to_numeric(
                            existing.loc[overlap, "adj_close"],
                            errors="coerce",
                        )
                        new_adj = pd.to_numeric(
                            fresh.loc[overlap, "adj_close"],
                            errors="coerce",
                        )

                        valid = (
                            old_close.gt(0)
                            & new_close.gt(0)
                            & old_adj.gt(0)
                            & new_adj.gt(0)
                        )

                        old_factor = old_adj[valid] / old_close[valid]
                        new_factor = new_adj[valid] / new_close[valid]

                        factor_ratio = (
                            new_factor / old_factor
                        ).dropna()

                        if (
                            (factor_ratio < 0.9999)
                            | (factor_ratio > 1.0001)
                        ).any():
                            repair_required = True

                    # Retain the original large-change protection,
                    # including caches without raw close prices.
                    old = existing.loc[overlap, "adj_close"]
                    new = fresh.loc[overlap, "adj_close"]
                    ratio = (new / old).dropna()

                    if (
                        (ratio < 0.80) | (ratio > 1.25)
                    ).any():
                        repair_required = True

        try:
            self._validate_price_discontinuity(
                pd.DataFrame() if untrusted_existing else existing,
                combined,
            )
        except ValueError:
            repair_required = True

        if repair_required:
            try:
                if (
                    not existing.empty
                    and isinstance(
                        existing.index, pd.DatetimeIndex
                    )
                    and (
                        existing.index.date > end
                    ).any()
                ):
                    raise ValueError(
                        "REPAIR_DEFERRED_FUTURE_CACHE"
                    )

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

                repaired = self._fetch(
                    yahoo, entity, repair_start, end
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

                self._validate_adjusted_history(repaired)
                self._validate_price_discontinuity(
                    pd.DataFrame(), repaired
                )

                combined = repaired

            except Exception as exc:
                self.last_fetch_errors.append(
                    f"CORPORATE_ACTION_REPAIR: {exc}"
                )

                if existing.empty or untrusted_existing:
                    raise

                if not self._trusted_cache(existing):
                    raise ValueError("UNTRUSTED_PRICE_CACHE")

                self.used_cached_fallback = True
                return existing.loc[str(start):str(end)]

        combined = combined[~combined.index.duplicated(keep="last")]
        try:
            self._validate_combined(existing, combined)
            self._validate_adjusted_history(combined)
            self._validate_price_discontinuity(
                pd.DataFrame() if untrusted_existing else existing,
                combined,
            )
        except ValueError as exc:
            self.last_fetch_errors.append(str(exc))
            if existing.empty or untrusted_existing:
                raise
            if not self._trusted_cache(existing):
                raise ValueError("UNTRUSTED_PRICE_CACHE")

            self.used_cached_fallback = True
            return existing.loc[str(start):str(end)]

        self.repo.save(entity.etf_id, combined)
        return combined.loc[str(start) : str(end)]

    @staticmethod
    def _validate_adjusted_history(frame: pd.DataFrame) -> None:
        if frame.empty or "adj_close" not in frame:
            raise ValueError("ADJUSTED_HISTORY_UNAVAILABLE")

        adjusted = pd.to_numeric(
            frame["adj_close"], errors="coerce"
        )

        if (
            adjusted.isna().any()
            or not np.isfinite(adjusted).all()
            or adjusted.le(0).any()
        ):
            raise ValueError("INVALID_ADJUSTED_HISTORY")

        if (
            "source" in frame
            and frame["source"].astype(str).str.lower().eq("twse").any()
        ):
            raise ValueError("UNTRUSTED_TWSE_CACHE")

    @staticmethod
    def _validate_combined(existing: pd.DataFrame, combined: pd.DataFrame) -> None:
        if combined.empty:
            raise ValueError("refusing to replace price cache with empty data")
        if not isinstance(combined.index, pd.DatetimeIndex):
            raise ValueError("price cache index must be a DatetimeIndex")
        if combined.index.hasnans:
            raise ValueError("INVALID_PRICE_CACHE_DATE")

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
