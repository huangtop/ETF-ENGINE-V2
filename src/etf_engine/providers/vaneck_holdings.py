"""Official VanEck ETF holdings workbooks."""

import re
import requests

from datetime import date, datetime
from .official_files import (
    read_xlsx_rows,
    find_header,
    canonical_header,
    parse_number,
)


class VaneckHoldingsProvider:
    name = "vaneck"
    authoritative = True
    coverage = "full_holdings"

    funds = {
        "US-SMH": "equity/smh",
        "US-HYEM": "income/hyem",
    }

    def supports(self, entity):
        return entity.etf_id in self.funds

    def fetch(self, entity):
        url = (
            "https://www.vaneck.com/us/en/etf/"
            + self.funds[entity.etf_id]
            + "/holdings/download/xlsx/"
        )

        response = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=25,
        )

        response.raise_for_status()

        return self.parse(
            entity.etf_id,
            read_xlsx_rows(response.content),
            source_url=response.url,
        )

    def parse(
        self, etf_id, sheets,
        source_url=None, today=None
    ):
        today = today or date.today()
        ticker = etf_id.split("-", 1)[1]

        matching = [
            (name, rows)
            for name, rows in sheets.items()
            if name.upper().startswith(
                ticker.upper() + "_ASOF_"
            )
        ]

        if len(matching) != 1:
            raise ValueError(
                "VanEck fund worksheet mismatch"
            )

        sheet_name, rows = matching[0]

        as_of = datetime.strptime(
            sheet_name.rsplit("_", 1)[1],
            "%Y%m%d"
        ).date()

        if not 0 <= (today - as_of).days <= 10:
            raise ValueError("VanEck holdings date invalid")

        index, cols = find_header(
            rows,
            {
                "number": ["Number"],
                "name": ["Holding Name"],
                "figi": ["Identifier (FIGI)"],
                "asset": ["Asset Class"],
                "weight": ["% of Net Assets"],
            },
        )

        optional = {
            canonical_header(value): i
            for i, value in enumerate(rows[index])
        }

        result = []
        seen = set()
        total = 0.0

        for row in rows[index + 1:]:
            if len(row) <= max(cols.values()):
                continue

            number = str(
                row[cols["number"]] or ""
            ).strip()

            if not number.isdigit():
                continue

            def value(key):
                raw = row[cols[key]]
                return str(
                    raw if raw is not None else ""
                ).strip()

            def extra(key):
                col = optional.get(
                    canonical_header(key)
                )

                if col is None or col >= len(row):
                    return ""

                raw = row[col]
                return str(
                    raw if raw is not None else ""
                ).strip()

            raw_weight = value("weight")

            # Observed official format uses explicit %.
            if not raw_weight.endswith("%"):
                raise ValueError(
                    "Ambiguous VanEck weight unit"
                )

            weight = parse_number(raw_weight) / 100
            asset = value("asset").lower()

            if asset in {
                "cash", "cash and cash equivalents",
                "money market", "currency", "cash bal",
            }:
                total += weight
                continue

            if asset not in {"stock", "bond"}:
                raise ValueError(
                    f"Unsupported VanEck asset: {asset}"
                )

            if not 0 <= weight <= 1:
                raise ValueError(
                    "Unsupported signed allocation"
                )

            total += weight

            figi = value("figi").upper()

            if not re.fullmatch(
                r"BBG[A-Z0-9]{9}", figi
            ):
                raise ValueError(
                    "VanEck FIGI missing or invalid"
                )

            if figi in seen:
                raise ValueError(
                    "Duplicate VanEck FIGI"
                )

            seen.add(figi)

            if asset == "stock":
                symbol = extra("Ticker").upper()

                if not symbol or symbol == "--":
                    symbol = figi
            else:
                symbol = figi

            item = {
                "etf_id": etf_id,
                "holding_symbol": symbol,
                "holding_name": value("name"),
                "weight": weight,
                "weight_kind": "allocation",
                "weight_unit": "ratio",
                "instrument_type": asset,
                "figi": figi,
                "as_of": as_of.isoformat(),
                "source": self.name,
            }

            if source_url:
                item["source_url"] = source_url

            if asset == "bond":
                maturity = extra("Maturity")
                coupon = extra("Coupon")

                if maturity not in {"", "-", "--"}:
                    item["maturity"] = datetime.strptime(
                        maturity, "%m/%d/%Y"
                    ).date().isoformat()

                if coupon not in {"", "-", "--"}:
                    item["coupon_pct"] = parse_number(
                        coupon
                    )

            for field in ("Country", "Currency"):
                raw = extra(field)

                if raw not in {"", "-", "--"}:
                    item[field.lower()] = raw

            result.append(item)

        if len(result) < 5:
            raise ValueError(
                "Insufficient VanEck holdings"
            )

        if not 0.95 <= total <= 1.05:
            raise ValueError(
                f"Invalid VanEck allocation total: {total}"
            )

        if sum(r["weight"] for r in result) < 0.90:
            raise ValueError(
                "Insufficient VanEck security allocation"
            )

        symbols = [
            r["holding_symbol"] for r in result
        ]

        if len(symbols) != len(set(symbols)):
            raise ValueError(
                "Duplicate VanEck holding symbol"
            )

        result.sort(
            key=lambda row: -row["weight"]
        )

        for rank, row in enumerate(result, 1):
            row["rank"] = rank

        return result
