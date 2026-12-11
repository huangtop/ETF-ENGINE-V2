from __future__ import annotations

import html
import re

ISSUER_PREFIXES = {
    "元大": "元大投信",
    "國泰": "國泰投信",
    "富邦": "富邦投信",
    "FB": "富邦投信",
    "群益": "群益投信",
    "中信": "中信投信",
    "凱基": "凱基投信",
    "台新": "台新投信",
    "復華": "復華投信",
    "統一": "統一投信",
    "永豐": "永豐投信",
    "大華": "大華銀投信",
    "第一金": "第一金投信",
    "FT": "富蘭克林華美",
    "兆豐": "兆豐投信",
    "聯博": "聯博投信",
    "野村": "野村投信",
    "玉山": "玉山投信",
    "街口": "街口投信",
    "安聯": "安聯投信",
    "摩根": "摩根投信",
    "施羅德": "施羅德投信",
    "貝萊德": "貝萊德投信",
    "新光": "新光投信",
    "華南永昌": "華南永昌投信",
    "合庫": "合庫投信",
}

COMMODITY_FUTURES = {
    "00635U", "00642U", "00673R", "00674R",
    "00693U", "00708L", "00715L", "00738U",
    "00763U",
}

CURRENCY_FUTURES = {
    "00682U", "00683L", "00684R",
    "00706L", "00707R",
}


def normalize_tw_metadata(row):
    if row.get("listing_market") != "TW":
        return row

    ticker = str(row.get("ticker", "")).upper()
    name = html.unescape(str(row.get("name") or ""))
    row["name"] = name

    # Infer issuer only when the existing value is missing.
    prefix_name = re.sub(r"^(主動|期)", "", name)

    if not row.get("issuer"):
        for prefix in sorted(
            ISSUER_PREFIXES, key=len, reverse=True
        ):
            if prefix_name.startswith(prefix):
                row["issuer"] = ISSUER_PREFIXES[prefix]
                break

    # Explicitly identified futures products.
    if ticker in COMMODITY_FUTURES:
        row["asset_class"] = "commodity"
    elif ticker in CURRENCY_FUTURES:
        row["asset_class"] = "currency"

    # Taiwan bond ETF codes, including active bond ETFs.
    elif ticker.endswith(("B", "D")):
        row["asset_class"] = "fixed_income"

    elif ticker == "00687C":
        row["asset_class"] = "fixed_income"

    elif re.search(
        r"美債|公債|公司債|投等債|非投等債",
        name,
    ):
        row["asset_class"] = "fixed_income"

    if name.startswith("主動"):
        row["management_style"] = "active"

    return row
