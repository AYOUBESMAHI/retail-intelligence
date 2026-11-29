"""
Product Enricher & Attribute Extractor.

Comprehensive post-processing and attribute extraction pipeline for Moroccan
electronics retail intelligence.

Features:
- Subcategory taxonomy unification: eliminated duplicate/redundant subcategories
  (e.g. unified all mice to 'Mice', mouse pads to 'Mouse Pads', keyboards to 'Keyboards',
   headsets to 'Headsets & Audio', and specialized printers into 'Inkjet Printers',
   'Laser Printers', 'Thermal Printers', 'Scanners', 'Consumables (Inks & Toners)').
- Deep structured specification extraction: dramatically increases specification coverage
  across all categories (TVs, Printers, Components, Peripherals, Gaming, Laptops, Mobile).
  All colors standardized into English.
- Drops invalid rows (empty SKUs on family pages, digital cards, antivirus, non-electronics).
- Cross-category correction (laptops & monitors in desktops, Next Level monitors in TVs).
- Normalizes brands and models.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.cleaning.product_parser import (
    fix_mojibake,
    is_laptop,
    detect_brand,
    detect_model,
    clean_name,
    clean_dataframe,
)

from src.cleaning.rules_loader import load_rules, match_subcategory_rule, resolve_category_correction
from src.config import (
    get_category_id_to_name_safe,
    get_category_name_to_id_safe,
    get_subcategories_by_category_safe,
)

_RULES = load_rules()
_PARSER_RULES = _RULES["parser"]
_ENRICHER_RULES = _RULES["enricher"]
_SPEC_RULES = _ENRICHER_RULES["specifications"]

STATIC_SUBCATS_BY_CAT: Dict[str, List[str]] = {
    k: list(v) for k, v in _ENRICHER_RULES["static_subcategories_by_category"].items()
}
DEFAULT_SUBCAT_PER_CAT: Dict[str, str] = dict(_ENRICHER_RULES["default_subcategories"])

# Offline-safe copies populated lazily when DB lookups are invoked
CAT_NAME_TO_ID: Dict[str, int] = {}
CAT_ID_TO_NAME: Dict[int, str] = {}
DB_SUBCATS_BY_CAT: Dict[str, List[str]] = dict(STATIC_SUBCATS_BY_CAT)


def _ensure_taxonomy_loaded() -> Tuple[Dict[str, int], Dict[int, str], Dict[str, List[str]]]:
    """Lazily load category & subcategory maps from DB with static offline fallback."""
    global CAT_NAME_TO_ID, CAT_ID_TO_NAME, DB_SUBCATS_BY_CAT
    if not CAT_NAME_TO_ID:
        CAT_NAME_TO_ID = get_category_name_to_id_safe()
    if not CAT_ID_TO_NAME:
        CAT_ID_TO_NAME = get_category_id_to_name_safe()
    db_subs = get_subcategories_by_category_safe()
    merged = dict(STATIC_SUBCATS_BY_CAT)
    merged.update(db_subs)
    DB_SUBCATS_BY_CAT = merged
    return CAT_NAME_TO_ID, CAT_ID_TO_NAME, DB_SUBCATS_BY_CAT


# --------------------------------------------------------------------------- #
# 1. Invalid Row Filtering & Dropping
# --------------------------------------------------------------------------- #
DROP_NAME_PATTERNS = list(_ENRICHER_RULES["drop_name_patterns"])
JUNK_MODELS = set(_ENRICHER_RULES["junk_models"])


def is_drop_candidate(row: pd.Series) -> bool:
    """Determine if a row is invalid and should be dropped."""
    pname = fix_mojibake(str(row.get("product_name", "")).strip())
    url = str(row.get("product_url", "")).strip()
    sku = str(row.get("retailer_sku", "")).strip()
    model = fix_mojibake(str(row.get("model", "")).strip())
    retailer = str(row.get("retailer_name", "")).strip()

    # Drop Electroplanet family pages (empty SKU, e.g. pc3106677-iphone-17-pro.html)
    if "electroplanet" in retailer.lower() and (not sku or sku.lower() in ("nan", "none", "")):
        return True

    # Drop empty or whitespace models
    if not model or model.lower() in ("nan", "none"):
        return True

    # Drop junk descriptive words parsed as models
    if model.lower() in JUNK_MODELS:
        return True

    # Drop non-electronics / digital gift cards / drawing pads
    combined_text = f"{pname} {url}"
    for pat in DROP_NAME_PATTERNS:
        if re.search(pat, combined_text, re.I):
            return True

    return False


# --------------------------------------------------------------------------- #
# 2. Cross-Category Correction
# --------------------------------------------------------------------------- #
def correct_category(row: pd.Series) -> Tuple[int, str]:
    """Auto-correct misassigned categories based on product name, URL, and declarative rules."""
    pname = fix_mojibake(str(row.get("product_name", "")).strip())
    url = str(row.get("product_url", "")).strip()
    cat_id = int(row.get("category_id", 0)) if pd.notna(row.get("category_id")) else 0
    cat_name = str(row.get("category_name", "")).strip()
    cat_name_to_id, cat_id_to_name, _ = _ensure_taxonomy_loaded()

    new_id, new_name = resolve_category_correction(
        name=pname,
        url=url,
        current_cat_id=cat_id,
        current_cat_name=cat_name,
        is_laptop_fn=is_laptop,
        cat_name_to_id=cat_name_to_id,
    )

    if new_name not in cat_name_to_id and new_id in cat_id_to_name:
        new_name = cat_id_to_name[new_id]
    elif new_name in cat_name_to_id and (new_id == 0 or new_id not in cat_id_to_name):
        new_id = cat_name_to_id[new_name]
    elif new_name not in cat_name_to_id and new_id not in cat_id_to_name:
        new_id, new_name = cat_name_to_id.get("Computer Accessories", 10), "Computer Accessories"

    return new_id, new_name


# --------------------------------------------------------------------------- #
# 3. Brand & Model Normalization
# --------------------------------------------------------------------------- #
def normalize_brand_and_model(row: pd.Series) -> Tuple[str, str, str]:
    """Clean and normalize brand and model names across retailers."""
    pname = fix_mojibake(str(row.get("product_name", "")).strip())
    brand = fix_mojibake(str(row.get("brand", "")).strip())
    model = fix_mojibake(str(row.get("model", "")).strip())
    url = str(row.get("product_url", "")).strip()

    n_low = pname.lower()
    u_low = url.lower()
    b_low = brand.lower()

    # 1. Brand Normalizations
    CANON_BRANDS = _PARSER_RULES["canon_brands"]

    if b_low in ("renewed", "reconditionné", "reconditionne", "neuf", "occasion", "generic", "unknown", "none", "nan") or not brand:
        detected = detect_brand(pname, "", str(row.get("category_name", "")))
        if detected and detected != "Unknown":
            brand = detected
        else:
            brand = "Generic"
    elif b_low in CANON_BRANDS:
        brand = CANON_BRANDS[b_low]
    elif brand.isupper() and len(brand) > 3:
        brand = brand.title()

    if "macbook" in n_low or "macbook" in u_low:
        brand = "Apple"
    elif "prodesk" in n_low:
        brand = "HP"
    elif "kontrolfreek" in n_low:
        brand = "Kontrolfreek"
    elif "freeclip" in n_low:
        brand = "Huawei"
    elif "pova" in n_low or "tecno" in n_low or "tecno" in u_low:
        brand = "Tecno"
    elif brand == "Sony" and any(w in n_low for w in ["support manette", "capuchon", "rangement modulaire", "chargeur manette", "station de charge"]):
        brand = "Generic"

    # 2. Model Normalizations
    if "redmi-17" in u_low or ("redmi" in n_low and "17" in n_low):
        brand = "Xiaomi"
        model = "Redmi 17"
    elif "pova" in n_low:
        pova_m = re.search(r"\bpova\s*(\d+)\b", n_low)
        model = f"POVA {pova_m.group(1)}" if pova_m else "POVA"
    elif "macbook" in n_low:
        brand = "Apple"
        if "air" in n_low:
            model = "MacBook Air"
        elif "pro" in n_low:
            model = "MacBook Pro"
        else:
            model = "MacBook Neo" if "neo" in n_low else "MacBook"
    elif "freeclip" in n_low:
        model = "FreeClip"

    # Laptop model refinement (e.g. ProBook 650 G5, ThinkPad L13 Gen 2, ThinkPad T480s, ThinkPad X270)
    if (is_laptop(pname) or str(row.get("category_name", "")) == "Laptops") and model:
        gen_m = re.search(r"\b(G[1-9]|Gen\s*\d)\b", pname, re.I)
        if gen_m and not re.search(r"\b" + re.escape(gen_m.group(1)) + r"\b", model, re.I):
            model = f"{model} {gen_m.group(1).upper()}"
        if re.search(r"\bT\d{3}s\b", pname, re.I) and not model.lower().endswith("s"):
            model = model + "s"

    # Clean regex spacing in models
    model = re.sub(r"(?i)^(?:notebook|laptop|pc\s+portable|pc|ultrabook)\s+", "", model).strip()
    model = re.sub(r"(?i)\bGalaxy\s*S(\d{2})\s*FE\b", r"Galaxy S\1 FE", model)
    model = re.sub(r"(?i)\bGalaxyS(\d{2})\b", r"Galaxy S\1", model)
    model = re.sub(r"(?i)\bReno\s*(\d{1,2})F\b", r"Reno\1 F", model)
    model = re.sub(r"(?i)\s*-\s*Gaming\b", "", model)
    model = re.sub(r"(?i)\s*-\s*Neuf\b", "", model)
    model = re.sub(r"(?i)\s*-\s*Remis\s*[àa]\s*neuf\b", "", model)

    LAPTOP_CASE = _PARSER_RULES["laptop_case"]
    for k, v in LAPTOP_CASE.items():
        model = re.sub(r"(?i)\b" + k + r"\b", v, model)

    return pname, brand, model.strip(" -.,")


# --------------------------------------------------------------------------- #
# 4. Standardized Subcategory Classification Logic (No duplicates!)
# --------------------------------------------------------------------------- #
def classify_subcategory(
    product_name: str, category_name: str = "", brand: str = "", model: str = "", url: str = ""
) -> str:
    """
    Classify a product into a single, standardized, non-repeating subcategory
    using declarative rules from rules.json.
    GUARANTEED to return a valid subcategory existing in the database for category_name.
    """
    s = (product_name or "").lower()
    u = (url or "").lower()
    brand_low = (brand or "").lower()
    model_low = (model or "").lower()
    cat = (category_name or "").strip()

    # Ensure canonical category name if alias or casing mismatch
    if cat not in STATIC_SUBCATS_BY_CAT:
        for known_cat in STATIC_SUBCATS_BY_CAT:
            if known_cat.lower() == cat.lower():
                cat = known_cat
                break
        else:
            cat = "Computer Accessories"

    rules = _ENRICHER_RULES["subcategory_rules"].get(cat, [])
    result = None
    for rule in rules:
        if match_subcategory_rule(rule, s, u, brand_low, model_low):
            result = rule["subcategory"]
            break

    if result is None:
        result = DEFAULT_SUBCAT_PER_CAT.get(cat, "Other Accessories")

    # Absolute Safety Guard: Validate result against valid subcategories for this category
    _, _, db_subcats = _ensure_taxonomy_loaded()
    valid_subs = db_subcats.get(cat) or STATIC_SUBCATS_BY_CAT.get(cat, [])
    if valid_subs and result not in valid_subs:
        result = DEFAULT_SUBCAT_PER_CAT.get(cat, valid_subs[0] if valid_subs else "Other Accessories")

    return result or "Other Accessories"


# --------------------------------------------------------------------------- #
# 5. Deep Specifications Extraction Logic
# --------------------------------------------------------------------------- #
def extract_specifications(
    product_name: str, category_name: str = "", subcategory: str = "", brand: str = "", model: str = "", url: str = ""
) -> Dict[str, Any]:
    """
    Extract structured hardware attributes across all categories.
    All colors are mapped to English.
    """
    s = fix_mojibake(f"{product_name or ''} {model or ''}")
    s = s.replace("–", "-").replace("—", "-").replace("−", "-")
    s_low = s.lower()
    specs: Dict[str, Any] = {}

    # --- 1. Screen size (inches) ---
    screen_m = re.search(r'(?<![\d.,])(\d{1,2}(?:[.,]\d{1,2})?)\s*(?:\"|″|”|pouces?|inch(?:es)?\b|po\b)', s, re.I)
    if screen_m:
        try:
            val = float(screen_m.group(1).replace(",", "."))
            if 3.0 <= val <= 98.0:
                specs["screen_size_inch"] = val
        except ValueError:
            pass

    # TV / Monitor screen size from model code or title without quotes
    if "screen_size_inch" not in specs:
        if category_name in ("TVs", "Monitors") or "tv" in subcategory.lower() or "monitor" in subcategory.lower():
            tv_code_m = (
                re.search(r'\b(?:UA|QE|UE|QNED|QLED|OLED|LED|L)?\s*(24|27|28|32|40|43|50|55|58|60|65|70|75|85|98)[A-Z0-9]{2,}\b', s)
                or re.search(r'\b(?:MAG|G|MP|SE|S|N3Q)?\s*(22|24|25|27|28|32|34|49)\b', s)
                or re.search(r'\b(32|40|43|50|55|58|60|65|70|75|85|98)\b\s*(?:4K|UHD|FHD|LED|QLED|OLED|Smart|Crystal|\"|cm)', s, re.I)
            )
            if tv_code_m:
                specs["screen_size_inch"] = float(tv_code_m.group(1))

    # Laptop screen size from comma numbers e.g. "15,6" or "14" or "16" or "12,5"
    if "screen_size_inch" not in specs and category_name == "Laptops":
        lap_sz_m = re.search(r'\b(1[1-7](?:[.,][0-6])?)\s*(?:i[3579]|core|ryzen|copilot|ultra|macbook|flip|\b)', s, re.I)
        if lap_sz_m:
            try:
                specs["screen_size_inch"] = float(lap_sz_m.group(1).replace(",", "."))
            except:
                pass

    # --- 2. Resolution ---
    if re.search(r"(?<![\d.,])8K(?!\d)", s, re.I):
        specs["resolution"] = "8K UHD"
    elif re.search(r"(?<![\d.,])(?:2[.,]8K)(?!\d)", s, re.I):
        specs["resolution"] = "2.8K"
    elif re.search(r"\b(?:4K|UHD|2160p|u8000|qned|c645|c745|crystal)\b", s, re.I):
        specs["resolution"] = "4K UHD"
    elif re.search(r"\b(?:QHD|1440p|2K|WQHD|UWQHD)\b", s, re.I):
        specs["resolution"] = "QHD"
    elif re.search(r"\b(?:FHD|Full\s*HD|1080p)\b", s, re.I):
        specs["resolution"] = "FHD"
    elif re.search(r"\b(?:HD\s*Ready|720p)\b", s, re.I) and not re.search(r"\b(?:FHD|Full\s*HD)\b", s, re.I):
        specs["resolution"] = "HD"

    # --- 3. Refresh Rate ---
    hz_m = re.search(r"\b(60|75|90|100|120|144|165|180|200|240|280|300|360)\s*Hz\b", s, re.I)
    if hz_m:
        specs["refresh_rate_hz"] = int(hz_m.group(1))

    # --- 4. GPU & VRAM ---
    gpu_m = (
        re.search(r"\b((?:RTX|GTX)\s*\d{3,4}(?:\s*(?:Ti|Super))?)\b", s, re.I)
        or re.search(r"\b((?:Radeon\s+RX|RX)\s*\d{3,4}(?:\s*(?:XT|XTX))?)\b", s, re.I)
        or re.search(r"\b(AMD\s+Radeon(?:\s+[\w\d]+)?)\b", s, re.I)
        or re.search(r"\b(Intel\s+Iris\s+Xe)\b", s, re.I)
        or re.search(r"\b(Intel\s+Graphics)\b", s, re.I)
        or re.search(r"\b(Intel\s+Arc(?:\s+[\w\d]+)?)\b", s, re.I)
    )
    working_s = s
    if gpu_m:
        gpu_clean = gpu_m.group(1).strip()
        specs["gpu"] = gpu_clean
        # Strip GPU and any associated VRAM so it doesn't get captured as system RAM
        working_s = re.sub(
            re.escape(gpu_clean) + r"(?:\s*[-:]?\s*\(?\s*\d{1,2}\s*(?:Go|GB|G)\)?)?",
            "", working_s, flags=re.I
        )

    # --- 5. Processor / CPU ---
    # 1. Intel Core Ultra with model number
    cpu_m = (
        re.search(r"\b(Intel\s+Core\s+Ultra\s+[579](?:[-\s]\d{3}[A-Z]{0,2})?)\b", working_s, re.I)
        or re.search(r"\b(Core\s+Ultra\s+[579](?:[-\s]\d{3}[A-Z]{0,2})?)\b", working_s, re.I)
        or re.search(r"\b(Ultra\s+[579](?:[-\s]\d{3}[A-Z]{0,2})?)\b", working_s, re.I)
    )
    # 2. Intel Core (new generation naming without 'i'): e.g. "Intel Core 3 N355", "Core 7 150U"
    if not cpu_m:
        cpu_m = (
            re.search(r"\b(Intel\s+Core\s+[3579]\s+[A-Z0-9]{3,6})\b", working_s, re.I)
            or re.search(r"\b(Core\s+[3579]\s+[A-Z0-9]{3,6})\b", working_s, re.I)
        )
    # 3. Intel Core i3/i5/i7/i9 with specific model number (e.g. i7-8550U, i5-10810U, i5 4300U, Core i7-10700K)
    if not cpu_m:
        cpu_m = (
            re.search(r"\b(Intel\s+Core\s+i[3579][-\s]\d{4,5}[A-Z]{0,3})\b", working_s, re.I)
            or re.search(r"\b(Core\s+i[3579][-\s]\d{4,5}[A-Z]{0,3})\b", working_s, re.I)
            or re.search(r"\b(i[3579][-\s]\d{4,5}[A-Z]{0,3})\b", working_s, re.I)
        )
    # 4. Intel Core i3/i5/i7/i9 with generation (requiring generation marker so RAM is not captured)
    if not cpu_m:
        cpu_m = (
            re.search(r"\b(Intel\s+Core\s+i[3579][-\s]\d{1,2}(?:[èeé]me|th|e|\s*G[ée]n(?:[ée]ration)?))\b", working_s, re.I)
            or re.search(r"\b(Core\s+i[3579][-\s]\d{1,2}(?:[èeé]me|th|e|\s*G[ée]n(?:[ée]ration)?))\b", working_s, re.I)
            or re.search(r"\b(i[3579][-\s]\d{1,2}(?:[èeé]me|th|e|\s*G[ée]n(?:[ée]ration)?))\b", working_s, re.I)
        )
    # 5. Generic Core i3/i5/i7/i9 (word boundary, never captures following RAM)
    if not cpu_m:
        cpu_m = (
            re.search(r"\b(Intel\s+Core\s+i[3579])\b", working_s, re.I)
            or re.search(r"\b(Core\s+i[3579])\b", working_s, re.I)
            or re.search(r"\b(i[3579])\b(?=\s*[-,\s/]+(?:\d{1,2}\s*(?:go|gb|g)\b|ram|tactile|ssd|hdd|fhd|remis|neuf))", working_s, re.I)
        )
    # 6. AMD Ryzen
    if not cpu_m:
        cpu_m = (
            re.search(r"\b(AMD\s+Ryzen\s+(?:AI\s+)?[3579]\s+\d{4}[A-Z]{0,3})\b", working_s, re.I)
            or re.search(r"\b(Ryzen\s+(?:AI\s+)?[3579]\s+\d{4}[A-Z]{0,3})\b", working_s, re.I)
            or re.search(r"\b(AMD\s+Ryzen\s+(?:AI\s+)?[3579])\b", working_s, re.I)
            or re.search(r"\b(Ryzen\s+(?:AI\s+)?[3579])\b", working_s, re.I)
        )
    # 7. Apple M-Series (M1 through M5)
    if not cpu_m:
        cpu_m = (
            re.search(r"\b(Apple\s+M[1-5](?:\s*(?:Pro|Max|Ultra))?)\b", working_s, re.I)
            or re.search(r"\b(M[1-5](?:\s*(?:Pro|Max|Ultra))?)\b", working_s, re.I)
        )
    # 8. Celeron / Pentium / Snapdragon
    if not cpu_m:
        cpu_m = (
            re.search(r"\b(Intel\s+Celeron(?:\s+[\w\d]+)?)\b", working_s, re.I)
            or re.search(r"\b(Celeron(?:\s+[\w\d]+)?)\b", working_s, re.I)
            or re.search(r"\b(Intel\s+Pentium(?:\s+Gold|\s+[\w\d]+)?)\b", working_s, re.I)
            or re.search(r"\b(Snapdragon\s+(?:X\s+(?:Elite|Plus)|[\w\d]+))\b", working_s, re.I)
        )
    if cpu_m:
        specs["cpu"] = cpu_m.group(1).strip()

    # --- 6. RAM & Storage ---
    # Memory card flag: only for actual standalone memory cards, never for laptops/desktops/phones/tablets
    is_memory_card = (
        not is_laptop(s)
        and category_name not in ("Smartphones", "Tablets", "Laptops", "Desktop Computers")
        and bool(re.search(r"\b(?:carte\s+m[ée]moire|microsd|carte\s+sd|cl[ée]\s+usb|flash\s+drive|disque\s+dur\s+externe)\b", s, re.I))
    )

    # Strip gifts & bundled accessories at end of title (e.g. "+ Cartable, Clé USB 16GB", "+ Souris offerte")
    clean_mem_s = re.sub(
        r"(?:\+|avec|offert[es]?|cadeau|gift).*?(?:cl[ée]\s+usb|carte\s+sd|souris|sacoche|cartable|tapis).*",
        "", working_s, flags=re.I
    )
    # Strip "up to X GB" marketing RAM
    clean_mem_s = re.sub(r"(?:up\s+to|jusqu['’]?[aà])\s*\d+\s*(?:gb|go)", "", clean_mem_s, flags=re.I)

    ram_found = None
    storage_found = None

    # A. TB / To combinations (e.g. "32G 1T", "32GO / 1TO", "16GB 1TB", "16GB - 1To SSD")
    tb_combo = (
        re.search(r"\b(\d{1,2})\s*(?:GB|Go|G)\s*[/+|\s,-]+\s*(\d)\s*(?:TB|To|T)\b", clean_mem_s, re.I)
        or re.search(r"\b(\d)\s*(?:TB|To|T)\s*[/+|\s,-]+\s*(\d{1,2})\s*(?:GB|Go|G)\b", clean_mem_s, re.I)
    )
    if tb_combo and not is_memory_card:
        v1, v2 = int(tb_combo.group(1)), int(tb_combo.group(2))
        if v1 <= 64 and v2 in (1, 2, 4):
            ram_found, storage_found = v1, v2 * 1024
        elif v2 <= 64 and v1 in (1, 2, 4):
            ram_found, storage_found = v2, v1 * 1024

    # B. Standalone TB / To for storage
    if not storage_found:
        tb_m = re.search(r"\b([124])\s*(?:TB|To)\b", clean_mem_s, re.I)
        if tb_m:
            storage_found = int(tb_m.group(1)) * 1024

    _ram_tiers = set(_SPEC_RULES["ram_tiers_gb"])
    _storage_tiers = set(_SPEC_RULES["storage_tiers_gb"])

    # C. Storage + RAM combos: e.g. "128 Go + 6 Go Ram", "64 Go - 4 Go Ram", "512Go SSD + 8 GB DDR5", "256Gb SSD- 8GB RAM", "500Go HDD- 8GB RAM"
    if not ram_found or not storage_found:
        rev_combo = re.search(
            r"\b(\d{2,4})\s*(?:GB|Go|G)?\s*(?:SSD|HDD|Stockage|ROM)?\s*[-+,/|]\s*(\d{1,2})\s*(?:GB|Go|G)\s*(?:RAM|DDR[45]?)?\b",
            clean_mem_s, re.I
        )
        if rev_combo and not is_memory_card:
            s_val, r_val = int(rev_combo.group(1)), int(rev_combo.group(2))
            if r_val in _ram_tiers and s_val in _storage_tiers:
                if not storage_found:
                    storage_found = s_val
                if not ram_found:
                    ram_found = r_val

    # D. RAM + Storage combos: e.g. "8Go-256Go", "16G-256Go", "8GB - 256 SSD", "8 Go + 256 Go", "4GB 128GB", "16/512"
    if not ram_found or not storage_found:
        fwd_combo = (
            re.search(r"\b(\d{1,2})\s*(?:GB|Go|G)?\s*[/+]\s*(\d{2,4})\s*(?:GB|Go|G)?\b", clean_mem_s, re.I)
            or re.search(r"\b(\d{1,2})\s*(?:GB|Go|G)\s*[-+,/|\s]\s*(\d{2,4})\s*(?:GB|Go|G)?\b", clean_mem_s, re.I)
            or re.search(r"\b(\d{1,2})\s*(?:GB|Go|G)?\s*[-+,/|\s]\s*(\d{2,4})\s*(?:GB|Go|G)\b", clean_mem_s, re.I)
        )
        if fwd_combo and not is_memory_card:
            v1, v2 = int(fwd_combo.group(1)), int(fwd_combo.group(2))
            if v1 in _ram_tiers and v2 in _storage_tiers:
                if not ram_found:
                    ram_found = v1
                if not storage_found:
                    storage_found = v2
            elif v2 in _ram_tiers and v1 in _storage_tiers:
                if not ram_found:
                    ram_found = v2
                if not storage_found:
                    storage_found = v1

    # E. Explicit RAM keyword: e.g. "RAM 8GB", "8GB RAM", "RAM 8", "-RAM 8GB -256 SSD-", "RAM 6GB (2+4)", "8 GB DDR5", "16GB DDR4"
    if not ram_found and not is_memory_card:
        exp_ram = (
            re.search(r"\b(?:RAM|M[ée]moire)\s*[:\-]?\s*(\d{1,2})\s*(?:GB|Go|G)?\b", clean_mem_s, re.I)
            or re.search(r"\b(\d{1,2})\s*(?:GB|Go|G)\s*(?:RAM|DDR[45]?|LPDDR[45]X?)\b", clean_mem_s, re.I)
            or re.search(r"[-,\s](\d{1,2})\s*(?:GB|Go|G)\s*[-,\s]", clean_mem_s, re.I)
        )
        if exp_ram:
            val = int(exp_ram.group(1))
            if val in _ram_tiers:
                ram_found = val

    # F. Explicit Storage keyword: e.g. "256 SSD", "512Gb SSD", "500Go HDD", "128GB ROM", "256GB Stockage"
    if not storage_found:
        exp_stor = (
            re.search(r"\b(\d{2,4})\s*(?:GB|Go|G)?\s*(?:SSD|HDD|NVMe|ROM|Stockage|Storage)\b", clean_mem_s, re.I)
            or re.search(r"\b(?:SSD|HDD|NVMe|ROM|Stockage|Storage)\s*[:\-]?\s*(\d{2,4})\s*(?:GB|Go|G)?\b", clean_mem_s, re.I)
        )
        if exp_stor:
            val = int(exp_stor.group(1))
            if val in _storage_tiers:
                storage_found = val

    # G. Fallback for storage from remaining standard size tiers
    if not storage_found:
        all_gb = re.findall(r"\b(\d{2,4})\s*(?:GB|Go|G)\b", clean_mem_s, re.I)
        for g in all_gb:
            val = int(g)
            if val in _storage_tiers:
                if val != ram_found:
                    storage_found = val
                    break

    if ram_found and 1 <= ram_found <= 128 and not is_memory_card:
        specs["ram_gb"] = ram_found
    if storage_found and storage_found >= 16:
        specs["storage_gb"] = storage_found

    # Storage type
    if re.search(r"\b(?:NVMe|M\.2\s*NVMe)\b", s, re.I):
        specs["storage_type"] = "NVMe SSD"
    elif re.search(r"\bSSD\b", s, re.I):
        specs["storage_type"] = "SSD"
    elif re.search(r"\b(?:HDD|Disque\s*Dur)\b", s, re.I):
        specs["storage_type"] = "HDD"
    elif re.search(r"\beMMC\b", s, re.I):
        specs["storage_type"] = "eMMC"

    # --- 7. Display Technology & Panel Type ---
    if "display_technology" not in specs:
        if "oled" in s_low:
            specs["display_technology"] = "OLED"
        elif any(w in s_low for w in ["qled", "qned", "quantum"]):
            specs["display_technology"] = "QLED"
        elif any(w in s_low for w in ["mini led", "miniled"]):
            specs["display_technology"] = "Mini-LED"
        elif category_name == "TVs" and "led" in s_low:
            specs["display_technology"] = "LED"
        elif any(w in s_low for w in ["ips", "rapid ips"]):
            specs["panel_type"] = "IPS"
        elif "va" in s_low.split():
            specs["panel_type"] = "VA"

    # --- 8. Printer Specifications ---
    if category_name == "Printers" or "printer" in subcategory.lower() or "scanner" in subcategory.lower():
        if any(w in s_low for w in ["laser", "laserjet"]):
            specs["print_technology"] = "Laser"
        elif any(w in s_low for w in ["thermique", "thermal"]):
            specs["print_technology"] = "Thermal"
        elif any(w in s_low for w in ["jet d'encre", "ecotank", "smart tank", "pixma", "deskjet", "inktank"]):
            specs["print_technology"] = "Inkjet"

        if any(w in s_low for w in ["mfp", "3-en-1", "3en1", "multifonction", "tout-en-un", "all-in-one"]):
            specs["functions"] = "Print, Scan, Copy"
        elif "scanner" in s_low:
            specs["functions"] = "Scan Only"

        if any(w in s_low for w in ["wifi", "wi-fi", "sans fil"]):
            specs["connectivity"] = "Wi-Fi"
        elif any(w in s_low for w in ["réseau", "reseau", "lan", "rj45"]):
            specs["connectivity"] = "Ethernet"
        elif "usb" in s_low:
            specs["connectivity"] = "USB"

        w_m = re.search(r'\b(58|80)\s*mm\b', s, re.I)
        if w_m:
            specs["paper_width_mm"] = int(w_m.group(1))

    # --- 9. Peripherals & Components Attributes ---
    # Wattage (PSUs, chargers, audio power)
    watt_m = re.search(r'\b(\d{2,4})\s*W(?:att)?s?\b', s, re.I)
    if watt_m:
        w_val = int(watt_m.group(1))
        if 15 <= w_val <= 2000:
            if "alimentation" in s_low or "psu" in s_low or subcategory == "Power Supplies (PSUs)":
                specs["wattage_w"] = w_val
            elif "chargeur" in s_low or "câble" in s_low or "cable" in s_low:
                specs["power_w"] = w_val
            elif "haut-parleur" in s_low or "enceinte" in s_low or "speaker" in s_low:
                specs["power_w"] = w_val

    # 80 Plus rating for PSUs
    m_80 = re.search(r'\b80\s*\+?\s*plus\s*(gold|bronze|platinum|titanium|white|silver)\b', s, re.I)
    if m_80:
        specs["efficiency_rating"] = f"80 Plus {m_80.group(1).title()}"

    # DPI for mice
    dpi_m = re.search(r'\b(\d{3,5})\s*dpi\b', s, re.I)
    if dpi_m:
        specs["dpi"] = int(dpi_m.group(1))

    # Connectivity (Wireless vs Wired)
    if subcategory in ("Mice", "Keyboards", "Headsets & Audio", "Controllers", "Speakers & Soundbars"):
        if any(w in s_low for w in ["sans fil", "wireless", "bluetooth", "2.4g", "lightspeed", "hyperspeed"]):
            specs["connectivity"] = "Wireless"
        elif any(w in s_low for w in ["filaire", "wired", "usb"]):
            specs["connectivity"] = "Wired"

    # RGB Lighting
    if re.search(r'\b(?:rgb|rvb|argb|chroma)\b', s, re.I):
        specs["rgb_lighting"] = True

    # Keyboard attributes
    if "keyboard" in subcategory.lower() or "clavier" in s_low:
        if any(w in s_low for w in ["m[ée]canique", "mechanical", "switch"]):
            specs["switch_type"] = "Mechanical"
        elif "membrane" in s_low:
            specs["switch_type"] = "Membrane"
        if "azerty" in s_low:
            specs["layout"] = "AZERTY"
        elif "qwerty" in s_low:
            specs["layout"] = "QWERTY"

    # Gaming platform
    if category_name == "Gaming" or subcategory in ("Consoles", "Controllers", "Video Games"):
        for plat_rule in _SPEC_RULES["gaming_platforms"]:
            if any(w in s_low for w in plat_rule["keywords"]):
                specs["platform"] = plat_rule["platform"]
                break

    # RAM module details: e.g. "PNY 8GB (1X8GB) DDR4 3200MHz CL22"
    if "ram" in s_low or "ddr" in s_low or subcategory == "RAM (Memory)":
        ddr_m = re.search(r'\b(DDR[345]|LPDDR[45]X?)\b', s, re.I)
        if ddr_m:
            specs["ram_type"] = ddr_m.group(1).upper()
        mhz_m = re.search(r'\b(\d{4})\s*MHz\b', s, re.I)
        if mhz_m:
            specs["frequency_mhz"] = int(mhz_m.group(1))
        cl_m = re.search(r'\bCL(\d{1,2})\b', s, re.I)
        if cl_m:
            specs["cas_latency"] = f"CL{cl_m.group(1)}"

    # Motherboards: e.g. "Gigabyte A520M K V2", "MSI B550M Pro-vdh WIFI"
    if "motherboard" in subcategory.lower() or "carte mère" in s_low or "carte mere" in s_low or any(w in s_low for w in ["a520", "b550", "b760", "b650", "z790", "x670", "h610", "a620"]):
        chip_m = re.search(r'\b([ABZXH]\d{3,4}[A-Z]?)\b', s, re.I)
        if chip_m:
            specs["chipset"] = chip_m.group(1).upper()
            if "M" in chip_m.group(1).upper():
                specs["form_factor"] = "Micro-ATX"
            else:
                specs["form_factor"] = "ATX"
        if "wifi" in s_low:
            specs["connectivity"] = "Wi-Fi"

    # Thermal paste weight
    if "thermique" in s_low or "thermal" in s_low:
        g_m = re.search(r'\b(\d{1,2})\s*g\b', s, re.I)
        if g_m:
            specs["weight_g"] = int(g_m.group(1))

    # Cable length & interface
    if any(w in s_low for w in ["câble", "cable", "adaptateur", "cordon"]):
        len_m = re.search(r'\b(\d+(?:\.\d+)?)\s*(?:m[eè]tres?|m)\b', s, re.I)
        if len_m:
            specs["cable_length_m"] = float(len_m.group(1))
        cat_m = re.search(r'\b(CAT\s*[5678][ae]?)\b', s, re.I)
        if cat_m:
            specs["category_rating"] = cat_m.group(1).upper()
        if "rj45" in s_low or "ethernet" in s_low:
            specs["interface"] = "RJ45 Ethernet"
        elif "displayport" in s_low and "vga" in s_low:
            specs["interface"] = "DisplayPort to VGA"
        elif "hdmi" in s_low and "vga" in s_low:
            specs["interface"] = "HDMI to VGA"
        elif "type-c" in s_low and "usb" in s_low:
            specs["interface"] = "USB Type-C"

    # Network Speed (switches, adapters)
    if any(w in s_low for w in ["switch", "adaptateur", "ethernet", "lan"]):
        if any(w in s_low for w in ["gigabit", "1000 mbps", "1000mbps"]):
            specs["speed"] = "1000 Mbps (Gigabit)"
        elif any(w in s_low for w in ["100 mbps", "10/100"]):
            specs["speed"] = "100 Mbps"
        ports_m = re.search(r'\b(\d{1,2})\s*ports?\b', s, re.I)
        if ports_m:
            specs["ports_count"] = int(ports_m.group(1))

    # Material / Bag features
    if "support" in s_low and any(w in s_low for w in ["aluminium", "aluminum"]):
        specs["material"] = "Aluminum"
    if any(w in s_low for w in ["sac", "housse", "backpack"]) and "usb" in s_low:
        specs["features"] = "USB Charging Port"

    # Cellular Connectivity (Phones & Tablets)
    is_cellular_eligible = category_name in ("Smartphones", "Tablets") or "carte sim" in s_low or "lte" in s_low
    if is_cellular_eligible:
        clean_conn = re.sub(r"\b(?:2\.4|5\.8)\s*G(?:Hz)?\b", "", s, flags=re.I)
        if re.search(r"(?<![0-9.])\b5G\b(?![0-9.a-zA-Z])", clean_conn):
            specs["connectivity"] = "5G"
        elif re.search(r"(?<![0-9.])\b4G(?:\s*LTE)?\b(?![0-9.a-zA-Z])", clean_conn):
            specs["connectivity"] = "4G"

    # --- 10. Colors in ENGLISH ---
    color_s = re.sub(r"80\s*\+?\s*plus\s*gold|80\s*\+\s*gold", "", s, flags=re.I)
    colors_map_en = _SPEC_RULES["colors_en"]
    for word in color_s.split():
        clean_w = word.strip(",.;:()\"-").lower()
        if clean_w in colors_map_en:
            specs["color"] = colors_map_en[clean_w]
            break

    return specs


# --------------------------------------------------------------------------- #
# 6. Pipeline Execution & Enrichment
# --------------------------------------------------------------------------- #
def enrich_dataframe(df: pd.DataFrame, already_parsed: bool = False) -> pd.DataFrame:
    """
    Enrich, clean, filter, and normalize a DataFrame.
    Returns the cleaned and enriched DataFrame adhering to the unified schema.
    Set already_parsed=True when df already passed through product_parser.clean_dataframe
    to avoid running parsing twice.
    """
    out = df.copy()

    # Step 0 & 1: Base encoding fix + parsing from product_parser (skip if already parsed)
    if not already_parsed:
        text_cols = [
            col for col in out.columns
            if pd.api.types.is_object_dtype(out[col]) or pd.api.types.is_string_dtype(out[col])
        ]
        for col in text_cols:
            out[col] = out[col].apply(lambda x: fix_mojibake(x) if isinstance(x, str) else x)
        out = clean_dataframe(out, drop_empty_model=False)

    # Step 2: Drop invalid rows
    valid_mask = [not is_drop_candidate(row) for _, row in out.iterrows()]
    out = out[valid_mask].reset_index(drop=True)

    # Step 3: Auto-correct misassigned categories
    new_cats = [correct_category(row) for _, row in out.iterrows()]
    out["category_id"] = [c[0] for c in new_cats]
    out["category_name"] = [c[1] for c in new_cats]

    # Step 4: Normalize Brand & Model
    norm_bm = [normalize_brand_and_model(row) for _, row in out.iterrows()]
    out["product_name"] = [b[0] for b in norm_bm]
    out["brand"] = [b[1] for b in norm_bm]
    out["model"] = [b[2] for b in norm_bm]

    # Filter any row whose model became empty after normalization
    normalized_model = out["model"].astype("string").str.strip().str.lower()

    non_empty_model = (
        out["model"].notna()
        & normalized_model.ne("")
        & ~normalized_model.isin(["unknown", "none", "nan"])
    )
    out = out[non_empty_model].reset_index(drop=True)

    # Drop legacy condition column if present in input data
    out = out.drop(columns=["condition"], errors="ignore")

    # Step 5: Clean Pricing and Promo Badge (Preserve actual scraped promotion campaigns like 'Black Friday')
    if "discount_percentage" in out.columns:
        out["discount_percentage"] = out["discount_percentage"].fillna(0.0).astype(float).round(1)

    if "promo_badge" in out.columns:
        cleaned_badges = []
        non_promo_kw = _ENRICHER_RULES["non_promo_keywords"]
        promo_rules = _ENRICHER_RULES["promo_badge_rules"]
        for _, row in out.iterrows():
            raw_badge = str(row.get("promo_badge") or "").strip()
            pname_low = str(row.get("product_name") or "").lower()
            rb_low = raw_badge.lower()

            # 1. Non-promotional labels (fulfillment, seller, stock status, freshness) MUST be empty
            if any(kw in rb_low for kw in non_promo_kw):
                badge = ""
            # 2. Pure percentage strings (e.g. "-15%", "20%") must not be in promo_badge (lives in discount_percentage)
            elif re.match(r"^[-–—]?\s*\d+(?:[.,]\d+)?\s*%\s*$", raw_badge):
                badge = ""
            else:
                badge = ""
                for pr in promo_rules:
                    kws = pr["keywords"]
                    if any(w in rb_low for w in kws) or (pr.get("check_name") and any(w in pname_low for w in kws)):
                        badge = pr["badge"]
                        break
                if not badge and raw_badge and rb_low not in ("nan", "none", "null", ""):
                    badge = raw_badge.title()

            cleaned_badges.append(badge)
        out["promo_badge"] = cleaned_badges

    # Step 7: Extract Subcategory (Unified Taxonomy, No Duplicates!)
    subcategories = [
        classify_subcategory(
            row.get("product_name", ""),
            row.get("category_name", ""),
            str(row.get("brand", "")),
            str(row.get("model", "")),
            str(row.get("product_url", "")),
        )
        for _, row in out.iterrows()
    ]
    out["subcategory"] = subcategories

    # Step 8: Deep Structured Specifications Extraction
    specifications_json = [
        json.dumps(
            extract_specifications(
                str(row.get("product_name", "")),
                str(row.get("category_name", "")),
                str(subcat),
                str(row.get("brand", "")),
                str(row.get("model", "")),
                str(row.get("product_url", "")),
            ),
            ensure_ascii=False,
        )
        for subcat, (_, row) in zip(subcategories, out.iterrows())
    ]
    out["specifications"] = specifications_json

    # Step 8: Standardize Column Ordering
    desired_cols = [
        "retailer_id",
        "retailer_name",
        "category_id",
        "category_name",
        "subcategory",
        "brand",
        "model",
        "product_name",
        "specifications",
        "retailer_sku",
        "product_url",
        "regular_price",
        "current_price",
        "discount_percentage",
        "promo_badge",
        "availability",
        "currency",
        "scraped_at",
    ]
    existing_cols = [c for c in desired_cols if c in out.columns]
    remaining_cols = [c for c in out.columns if c not in desired_cols]
    return out[existing_cols + remaining_cols]


def enrich_csv(path_in: str, path_out: Optional[str] = None) -> pd.DataFrame:
    """Read a CSV, enrich and clean it, and save to disk."""
    src = Path(path_in)
    dst = Path(path_out) if path_out else src
    try:
        df = pd.read_csv(src, encoding="utf-8-sig")
    except UnicodeDecodeError:
        df = pd.read_csv(src, encoding="latin1")
    enriched = enrich_dataframe(df)
    enriched.to_csv(dst, index=False, encoding="utf-8-sig")
    return enriched


def clean_all_retailers(data_dir: str = "data") -> Dict[str, pd.DataFrame]:
    """
    Clean and enrich all retailer scraped CSVs in data_dir.
    Automatically maps each raw scraper output (<retailer>_products.csv)
    to its cleaned and enriched counterpart (<retailer>_products_clean.csv).
    """
    base_dir = Path(data_dir)
    retailer_files = [
        ("electroplanet_products.csv", "electroplanet_products_clean.csv"),
        ("jumia_products.csv", "jumia_products_clean.csv"),
        ("marjan_mall_products.csv", "marjan_mall_products_clean.csv"),
        ("micro_magma_products.csv", "micro_magma_products_clean.csv"),
        ("next_level_pc_products.csv", "next_level_pc_products_clean.csv"),
        ("setup_game_products.csv", "setup_game_products_clean.csv"),
    ]

    results = {}
    for raw_name, clean_name in retailer_files:
        src = base_dir / raw_name
        dst = base_dir / clean_name
        if src.exists():
            df = enrich_csv(str(src), str(dst))
            results[raw_name] = df
            print(f"[OK] Cleaned & enriched {raw_name} -> {clean_name} ({len(df)} rows)")
        else:
            print(f"[WARN] Raw file not found: {src}")

    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Enrich and clean scraper datasets")
    parser.add_argument("files", nargs="*", default=[], help="CSV files to clean and enrich")
    parser.add_argument("-o", "--output", help="Output path (single file only)")
    parser.add_argument("--all", action="store_true", help="Clean all raw retailer files in data/")
    args = parser.parse_args()

    if args.all or not args.files:
        print("Cleaning and enriching all retailer datasets in data/...")
        clean_all_retailers("data")
    else:
        for f in args.files:
            p_out = args.output if len(args.files) == 1 else None
            d = enrich_csv(f, p_out)
            print(f"Processed {f}: {len(d)} rows (columns: {list(d.columns)})")
