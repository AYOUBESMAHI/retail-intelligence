"""
Central loader and rule evaluation helpers for data-driven cleaning & enrichment rules.
"""
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

RULES_PATH = Path(__file__).resolve().parent / "rules.json"


@lru_cache(maxsize=1)
def load_rules() -> Dict[str, Any]:
    """Load and cache cleaning & enrichment rules from rules.json."""
    with open(RULES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_category_correction(
    name: str,
    url: str,
    current_cat_id: int,
    current_cat_name: str,
    is_laptop_fn: Callable[[str], bool],
    cat_name_to_id: Dict[str, int],
) -> Tuple[int, str]:
    """
    Evaluate declarative category_corrections rules from rules.json in order.
    Single source of truth used by both product_parser.fix_category and product_enricher.correct_category.
    """
    rules = load_rules().get("category_corrections", [])
    u = str(url or "").lower()
    n = str(name or "").lower()
    laptop_flag: Optional[bool] = None

    def _check_is_laptop() -> bool:
        nonlocal laptop_flag
        if laptop_flag is None:
            laptop_flag = bool(is_laptop_fn(name))
        return laptop_flag

    for rule in rules:
        src_cats = rule.get("source_categories")
        if src_cats and current_cat_name not in src_cats:
            continue

        if rule.get("require_is_laptop") and not _check_is_laptop():
            continue
        if rule.get("require_not_laptop") and _check_is_laptop():
            continue

        matched = True
        if "url_any" in rule:
            matched = any(w in u for w in rule["url_any"])
        elif "name_all" in rule:
            matched = all(w in n for w in rule["name_all"])
        elif "name_any" in rule:
            matched = any(w in n for w in rule["name_any"])
        elif "name_regex" in rule:
            matched = bool(re.search(rule["name_regex"], n, re.I))
        elif "any_of" in rule:
            ao = rule["any_of"]
            matched = any(w in u for w in ao.get("url_any", [])) or any(
                w in n for w in ao.get("name_any", [])
            )

        if matched:
            target = rule["target_category"]
            fallback_id = rule["fallback_id"]
            return cat_name_to_id.get(target, fallback_id), target

    return current_cat_id, current_cat_name


def match_subcategory_rule(
    rule: Dict[str, Any],
    s: str,
    u: str,
    brand_low: str,
    model_low: str,
) -> bool:
    """Evaluate a single declarative subcategory classification rule."""
    if any(w in s for w in rule.get("exclude_name_any", [])):
        return False

    if rule.get("model_eq") and model_low == rule["model_eq"]:
        return True
    if any(b in brand_low for b in rule.get("brand_any", [])):
        return True
    if any(w in u for w in rule.get("url_any", [])):
        return True
    if any(w in s for w in rule.get("name_any", [])):
        return True
    if rule.get("name_regex") and re.search(rule["name_regex"], s, re.I):
        return True
    return False

