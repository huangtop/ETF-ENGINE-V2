from datetime import date, timedelta
import time
import random
import signal
import pandas as pd
import yfinance as yf
from tenacity import (
    retry, stop_after_attempt, wait_exponential, retry_if_exception,
)
from etf_engine.services.provider_health import is_provider_limit_error
from .base import PriceProvider
from etf_engine.models import ETFEntity


class TimeoutError(Exception):
    pass


def timeout_handler(signum, frame):
    raise TimeoutError("yfinance download timeout")


class YahooPriceProvider(PriceProvider):
    name = 'yahoo'

    def __init__(self):
        self._prepared = {}
        self.download_calls = 0
        self.batch_download_calls = 0

    @staticmethod
    def request_key(symbol, start, end):
        return (symbol.strip().upper(), start, end)

    def _download(self, symbols, start, end):
        if start > end:
            raise ValueError("INVALID_YAHOO_DATE_RANGE")

        time.sleep(random.uniform(1, 2))

        previous_handler = signal.getsignal(signal.SIGALRM)
        signal.signal(signal.SIGALRM, timeout_handler)
        previous_alarm = signal.alarm(30)
        started = time.monotonic()

        try:
            self.download_calls += 1

            return yf.download(
                symbols,
                start=start.isoformat(),
                end=(end + timedelta(days=1)).isoformat(),
                auto_adjust=False,
                actions=True,
                progress=False,
                threads=False,
            )
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous_handler)

            if previous_alarm:
                elapsed = int(time.monotonic() - started)
                signal.alarm(max(1, previous_alarm - elapsed))

    def _normalize(self, frame, symbol):
        if frame is None or frame.empty:
            raise RuntimeError(
                f"YAHOO_EMPTY_RESPONSE: {symbol}"
            )

        frame = frame.copy()

        if isinstance(frame.columns, pd.MultiIndex):
            found = False

            for level in range(frame.columns.nlevels):
                labels = frame.columns.get_level_values(level)

                matches = [
                    label for label in labels.unique()
                    if str(label).upper() == symbol.upper()
                ]

                if len(matches) == 1:
                    frame = frame.xs(
                        matches[0],
                        axis=1,
                        level=level,
                    )
                    found = True
                    break

            if not found:
                raise RuntimeError(
                    f"YAHOO_EMPTY_RESPONSE: {symbol}"
                )

        if isinstance(frame.columns, pd.MultiIndex):
            raise ValueError("UNEXPECTED_YAHOO_COLUMN_LAYOUT")

        if frame.columns.has_duplicates:
            raise ValueError("DUPLICATE_YAHOO_COLUMNS")

        frame.index = pd.to_datetime(
            frame.index
        ).tz_localize(None)

        cols = {
            str(c).lower().replace(" ", "_"): c
            for c in frame.columns
        }

        out = pd.DataFrame(index=frame.index)

        for target in (
            "open", "high", "low", "close",
            "adj_close", "volume",
            "stock_splits", "dividends",
        ):
            column = cols.get(target)

            if column is not None:
                out[target] = pd.to_numeric(
                    frame[column], errors="coerce"
                )

        if "close" not in out or "adj_close" not in out:
            raise ValueError(
                "Yahoo adjusted prices unavailable"
            )

        out = out.dropna(subset=["close"])

        if out.empty:
            raise RuntimeError(
                f"YAHOO_EMPTY_RESPONSE: {symbol}"
            )

        for column in ("stock_splits", "dividends"):
            if column in out:
                out[column] = out[column].fillna(0.0)

        out["source"] = self.name

        return out.sort_index()

    def fetch_many(self, symbols, start, end):
        symbols = list(dict.fromkeys(
            symbol.strip().upper()
            for symbol in symbols
            if symbol.strip()
        ))

        if not symbols:
            return {}

        self.batch_download_calls += 1

        try:
            frame = self._download(
                symbols if len(symbols) > 1 else symbols[0],
                start,
                end,
            )
        except Exception as exc:
            return {
                symbol: exc
                for symbol in symbols
            }

        results = {}

        for symbol in symbols:
            try:
                if (
                    len(symbols) > 1
                    and frame is not None
                    and not isinstance(
                        frame.columns, pd.MultiIndex
                    )
                ):
                    raise ValueError(
                        "AMBIGUOUS_BATCH_RESPONSE"
                    )

                normalized = self._normalize(
                    frame, symbol
                )

                normalized = normalized.loc[
                    str(start):str(end)
                ]

                if normalized.empty:
                    raise RuntimeError(
                        f"YAHOO_EMPTY_RESPONSE: {symbol}"
                    )

                results[symbol] = normalized
            except Exception as exc:
                results[symbol] = exc

        return results

    def _prepared_result(self, symbol, start, end):
        key = self.request_key(symbol, start, end)

        if key in self._prepared:
            return self._prepared[key]

        normalized = key[0]

        for (ticker, first, last), result in self._prepared.items():
            if ticker != normalized:
                continue

            if first > start or last < end:
                continue

            if not isinstance(result, pd.DataFrame):
                continue

            if result.empty:
                continue

            subset = result.loc[str(start):str(end)]

            if not subset.empty:
                return subset.copy(deep=True)

        return None

    def has_prepared(self, symbol, start, end):
        return self._prepared_result(
            symbol, start, end
        ) is not None

    def has_prepared_success(self, symbol, start, end):
        result = self._prepared_result(
            symbol, start, end
        )

        return (
            isinstance(result, pd.DataFrame)
            and not result.empty
        )

    def prepare(self, symbols, start, end):
        missing = [
            symbol for symbol in symbols
            if not self.has_prepared(symbol, start, end)
        ]

        if not missing:
            return {}

        results = self.fetch_many(
            missing, start, end
        )

        for symbol, result in results.items():
            self._prepared[
                self.request_key(symbol, start, end)
            ] = result

        return results

    def supports(self, entity: ETFEntity) -> bool:
        return True

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(min=3, max=15),
        retry=retry_if_exception(
            lambda exc: (
                not is_provider_limit_error(str(exc))
                and "YAHOO_EMPTY_RESPONSE" not in str(exc)
                and "YAHOO_PREPARED_FAILURE" not in str(exc)
            )
        ),
        reraise=True,
    )
    def fetch(self, entity: ETFEntity, start: date, end: date) -> pd.DataFrame:
        key = self.request_key(
            entity.quote_symbol, start, end
        )

        result = self._prepared_result(
            entity.quote_symbol, start, end
        )

        if result is not None:
            if isinstance(result, Exception):
                raise RuntimeError(
                    f"YAHOO_PREPARED_FAILURE: {result}"
                )

            return result.copy(deep=True)

        frame = self._download(
            entity.quote_symbol, start, end
        )

        normalized = self._normalize(
            frame, entity.quote_symbol
        )

        normalized = normalized.loc[
            str(start):str(end)
        ]

        if normalized.empty:
            raise RuntimeError(
                f"YAHOO_EMPTY_RESPONSE: {entity.quote_symbol}"
            )

        return normalized
