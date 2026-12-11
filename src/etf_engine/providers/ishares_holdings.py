"""Official iShares fixed-income holdings."""

import re
import requests

from datetime import date, datetime
from .official_files import (
    read_csv_rows,
    find_header,
    parse_number,
)


class IsharesHoldingsProvider:
    name = "ishares"
    authoritative = True
    coverage = "full_holdings"

    base = "https://www.ishares.com/us/products/"

    funds = {
        "US-TLT": (
            "239454/ishares-20+-year-treasury-bond-etf"
        ),
        "US-IEF": (
            "239456/ishares-7-10-year-treasury-bond-etf"
        ),
    }

    def supports(self, entity):
        return entity.etf_id in self.funds

    def fetch(self, entity):
        url = (
            self.base
            + self.funds[entity.etf_id]
            + "/latest-holdings.csv"
        )

        response = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "text/csv,*/*",
            },
            timeout=25,
        )

        response.raise_for_status()

        return self.parse(
            entity.etf_id,
            response.content,
            source_url=url,
        )

    def parse(
        self, etf_id, content,
        source_url=None, today=None
    ):
        rows = read_csv_rows(content)
        today = today or date.today()

        as_of = None

        for row in rows[:20]:
            if (
                len(row) >= 2
                and row[0].strip() == "Fund Holdings as of"
            ):
                as_of = datetime.strptime(
                    row[1].strip(), "%b %d, %Y"
                ).date()
                break

        if as_of is None:
            raise ValueError("iShares holdings date missing")

        if not 0 <= (today - as_of).days <= 10:
            raise ValueError("iShares holdings date invalid")

        index, cols = find_header(
            rows,
            {
                "name": ["Name"],
                "asset": ["Asset Class"],
                "weight": ["Weight (%)"],
                "isin": ["ISIN"],
                "cusip": ["CUSIP"],
                "maturity": ["Maturity"],
                "coupon": ["Coupon (%)"],
            },
        )

        result = []
        seen = set()
        total = 0.0
        bond_count = 0

        for row in rows[index + 1:]:
            if not row or not any(
                str(v).strip() for v in row
            ):
                continue

            if len(row) <= max(cols.values()):
                continue

            def value(key):
                return row[cols[key]].strip()

            asset = value("asset").lower()

            if not asset or asset == "-":
                continue

            weight = parse_number(value("weight")) / 100
            total += weight

            # This provider currently supports ordinary
            # long-only bond allocations, not derivatives.
            if asset not in {"fixed income", "cash", "money market"}:
                raise ValueError(
                    f"Unsupported iShares asset: {asset}"
                )

            if asset in {"cash", "money market"}:
                if not -0.10 <= weight <= 1:
                    raise ValueError(
                        "Abnormal iShares cash allocation"
                    )
                continue

            if not 0 <= weight <= 1:
                raise ValueError(
                    "Unsupported signed or leveraged allocation"
                )

            isin = value("isin").upper()
            cusip = value("cusip").upper()

            if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin):
                symbol = isin
            elif re.fullmatch(r"[A-Z0-9]{9}", cusip):
                symbol = "CUSIP_" + cusip
            else:
                raise ValueError(
                    "iShares bond identifier missing"
                )

            if symbol in seen:
                raise ValueError(
                    "Duplicate iShares bond identifier"
                )

            seen.add(symbol)
            bond_count += 1

            item = {
                "etf_id": etf_id,
                "holding_symbol": symbol,
                "holding_name": value("name"),
                "weight": weight,
                "weight_kind": "allocation",
                "weight_unit": "ratio",
                "instrument_type": "bond",
                "as_of": as_of.isoformat(),
                "source": self.name,
            }

            if source_url:
                item["source_url"] = source_url

            for key in ("isin", "cusip"):
                raw = value(key)

                if raw not in {"", "-"}:
                    item[key] = raw

            maturity = value("maturity")

            if maturity not in {"", "-"}:
                item["maturity"] = datetime.strptime(
                    maturity, "%b %d, %Y"
                ).date().isoformat()

            coupon = value("coupon")

            if coupon not in {"", "-"}:
                item["coupon_pct"] = parse_number(coupon)

            result.append(item)

        if bond_count < 5:
            raise ValueError("Insufficient iShares bond rows")

        if not 0.95 <= total <= 1.05:
            raise ValueError(
                f"Invalid iShares allocation total: {total}"
            )

        if sum(r["weight"] for r in result) < 0.90:
            raise ValueError(
                "Insufficient iShares bond allocation"
            )

        result.sort(
            key=lambda row: -row["weight"]
        )

        for rank, row in enumerate(result, 1):
            row["rank"] = rank

        return result
