import re
import unicodedata


# Explicit product mappings for reviewed representative ETFs.
# These define roles, not mandatory portfolio constituents.
ROLE_OVERRIDES = {
    "TW-0050": "core_equity",
    "TW-006208": "core_equity",
    "TW-00646": "core_equity",
    "TW-0056": "dividend_equity",
    "TW-00878": "dividend_equity",
    "TW-00662": "growth_equity",
    "TW-00719B": "short_bond",
    "TW-00865B": "short_bond",
    "TW-00679B": "long_bond",
    "TW-00635U": "gold",
    "TW-00682U": "other",
    "US-SPY": "core_equity",
    "US-VOO": "core_equity",
    "US-IVV": "core_equity",
    "US-VTI": "core_equity",
    "US-VXUS": "core_equity",
    "US-VEA": "core_equity",
    "US-VT": "core_equity",
    "US-SCHD": "dividend_equity",
    "US-VYM": "dividend_equity",
    "US-QQQ": "growth_equity",
    "US-VUG": "growth_equity",
    "US-SGOV": "short_bond",
    "US-SHY": "short_bond",
    "US-TLT": "long_bond",
    "US-BND": "other_bond",
    "US-AGG": "other_bond",
    "US-BNDX": "other_bond",
    "US-GLD": "gold",
    "US-IAU": "gold",
    "US-XLK": "sector_equity",
    "US-SMH": "sector_equity",
}


def classify_product(item: dict) -> dict:
    etf_id = str(item.get("etf_id") or "").upper()

    name = unicodedata.normalize(
        "NFKC", str(item.get("name") or "")
    ).lower()

    tags = {}

    for tag in item.get("classifications") or []:
        if isinstance(tag, dict):
            dimension = str(tag.get("dimension") or "")
            code = str(tag.get("code") or "").lower()
            tags.setdefault(dimension, set()).add(code)

    asset = str(item.get("asset_class") or "").lower()
    strategy = tags.get("strategy", set())
    classes = tags.get("asset_class", set())
    roles = tags.get("portfolio_role", set())
    structures = tags.get("product_structure", set())

    def result(role, source):
        return {
            "role": role,
            "classification_source": source,
        }

    if etf_id in ROLE_OVERRIDES:
        return result(
            ROLE_OVERRIDES[etf_id],
            "explicit_mapping",
        )

    # Complex strategies must not become core equity
    # merely because they track a broad index.
    if (
        strategy & {
            "covered_call", "bitcoin_futures",
            "real_estate", "oil", "futures",
        }
        and "gold" not in strategy
    ):
        return result("other", "strategy")

    if re.search(
        r"covered.call|buffer|defined.outcome|"
        r"risk.managed|downside.hedged|"
        r"option.income|buy.write|bitcoin|"
        r"ethereum|備兌|選擇權",
        name,
    ):
        return result("other", "product_name")

    if (
        asset == "currency"
        or "currency" in classes
        or re.search(r"美元指數|currency|dollar index", name)
    ):
        return result("other", "currency")

    if re.search(
        r"gold.miners?|gold.mining|黃金礦業|金礦",
        name,
    ):
        return result("sector_equity", "gold_mining")

    if (
        "gold" in strategy
        or re.search(r"\bgold\b|黃金", name)
    ):
        # Gold-related equity funds are not bullion.
        if (
            asset == "commodity"
            or "commodity" in classes
            or "commodity_trust" in structures
        ):
            return result("gold", "gold_metadata")

        return result("unclassified", "ambiguous_gold")

    bond_name = re.search(
        r"\bbonds?\b|\btreasury\b|\btreasuries\b|"
        r"\bfixed.income\b|\bmunicipal\b|"
        r"公債|國債|公司債|投資債|債券|美債|金融債",
        name,
    )

    bond_metadata = (
        asset == "fixed_income"
        or "fixed_income" in classes
        or bool(strategy & {
            "treasury", "aggregate_bond",
            "investment_grade_bond",
            "high_yield_bond",
        })
    )

    if bond_name or bond_metadata:
        if re.search(
            r"short.term|short.duration|ultra.short|"
            r"0\s*-\s*3\s*month|"
            r"1\s*-\s*3\s*year|"
            r"短期|短債|美債1\s*-\s*3",
            name,
        ):
            return result("short_bond", "bond_duration")

        if re.search(
            r"long.term|long.duration|"
            r"20\s*\+|20年|"
            r"10\s*-\s*30\s*year|"
            r"長期|長債",
            name,
        ):
            return result("long_bond", "bond_duration")

        return result("other_bond", "bond_metadata")

    if (
        asset in {
            "commodity", "digital_asset",
            "balanced", "real_estate",
        }
        or classes & {
            "commodity", "digital_asset",
            "balanced", "real_estate",
        }
    ):
        return result("other", "asset_class")

    if "sector" in tags or re.search(
        r"semiconductor|technology|biotech|"
        r"health.care|utilities|robotics|"
        r"半導體|科技|生技|電動車|"
        r"機器人|人工智慧",
        name,
    ):
        return result("sector_equity", "sector")

    if (
        strategy & {"high_dividend", "dividend_growth"}
        or re.search(r"dividend|高股息|高息|股利", name)
    ):
        return result("dividend_equity", "dividend")

    if (
        "growth" in strategy
        or re.search(r"\bgrowth\b|nasdaq|成長", name)
    ):
        return result("growth_equity", "growth")

    # broad_market alone is insufficient:
    # existing tags are known to be overly broad.
    if (
        "core_equity" in roles
        or re.search(
            r"total.stock.market|"
            r"total.international.stock|"
            r"total.world.stock|"
            r"台灣50|台50",
            name,
        )
    ):
        return result("core_equity", "core_evidence")

    return result("unclassified", "insufficient_evidence")
