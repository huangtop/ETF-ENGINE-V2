import re
import unicodedata


EXCLUDED_CODES = {
    "leveraged",
    "inverse",
    "leveraged_inverse",
    "inverse_leveraged",
    "short",
    "single_stock",
    "single_stock_etf",
    "single_stock_inverse",
    "single_stock_leveraged",
    "daily_long_2x",
    "daily_long_3x",
    "daily_inverse_1x",
    "daily_inverse_2x",
    "daily_inverse_3x",
    "bear",
}


INVERSE_PATTERN = re.compile(
    r"\b(?:inverse|bear|bearish|ultrashort|ultraproshort)\b"
    r"|\bshort\s+(?:msci|s&p|nasdaq|dow|russell|"
    r"bitcoin|ether|qqq|spy|treasury|vix)\b"
    r"|(?<!\w)-\s*[123]\s*x\b",
    re.IGNORECASE,
)


LEVERAGE_PATTERN = re.compile(
    r"\b(?:leveraged|ultrapro)\b"
    r"|\bproshares\s+ultra\b"
    r"|\b[23](?:\.0)?\s*x\b"
    r"|\b(?:double|triple)\s+(?:long|short)\b",
    re.IGNORECASE,
)


# Confirmed exceptions from the product audit.
EXCLUDED_IDS = {
    "US-SPDN",
    "US-EUM",
}


def product_exclusion_reason(item: dict) -> str | None:
    etf_id = str(item.get("etf_id") or "").upper()
    market = str(item.get("listing_market") or "").upper()
    ticker = str(item.get("ticker") or "").upper()

    name = unicodedata.normalize(
        "NFKC",
        str(item.get("name") or ""),
    )

    codes = set()

    for key in ("product_structure", "strategy"):
        value = item.get(key)

        if isinstance(value, str):
            codes.add(value.strip().lower())

    for tag in item.get("classifications") or []:
        if not isinstance(tag, dict):
            continue

        if tag.get("dimension") in {
            "product_structure", "strategy"
        }:
            codes.add(
                str(tag.get("code") or "").strip().lower()
            )

    if codes & EXCLUDED_CODES:
        return "excluded_structure"

    if etf_id in EXCLUDED_IDS:
        return "excluded_confirmed_product"

    if not name.strip():
        return "missing_product_name"

    if market == "TW":
        if re.fullmatch(r"\d+[LR]", ticker):
            return "excluded_tw_leverage_inverse"

        if re.search(
            r"反向|反[一二三123]|正[二三23]|槓桿",
            name,
        ):
            return "excluded_tw_product_name"

    if INVERSE_PATTERN.search(name):
        return "excluded_inverse_name"

    if LEVERAGE_PATTERN.search(name):
        return "excluded_leverage_name"

    if re.search(
        r"\bsingle[\s-]+stock\b",
        name,
        re.IGNORECASE,
    ):
        return "excluded_single_stock_name"

    return None
