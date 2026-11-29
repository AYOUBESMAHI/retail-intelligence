import json
import pandas as pd
from src.database.queries import get_subcategory_name_to_id
from src.utils import normalize_spec
 

def prepare_dataframe(df):
    df = df.copy()

    # Remove exported CSV index column, if present
    df = df.loc[:, ~df.columns.astype(str).str.startswith("Unnamed:")]

    # Remove invalid models
    invalid_models = {"", "unknown", "none", "nan", "<na>"}

    df = df[
        df["model"].notna()
        & ~df["model"].astype(str).str.strip().str.casefold().isin(invalid_models)
    ].copy()

    # Resolve main category + subcategory to the actual subcategory ID
    category_map = get_subcategory_name_to_id()

    DEFAULT_SUBCATS = {
        "Smartphones": "Android",
        "Laptops": "Standard Laptops",
        "Desktop Computers": "Office Desktops",
        "Monitors": "Office Monitors",
        "TVs": "Standard LED TVs",
        "Tablets": "Android Tablets",
        "Printers": "Inkjet Printers",
        "Gaming": "Gaming Accessories",
        "Computer Accessories": "Other Accessories",
        "Computer Components": "Other Components",
    }

    def resolve_subcat_id(row):
        cat_name = str(row.get("category_name", "")).strip()
        subcat = str(row.get("subcategory", "")).strip()

        # 1. Direct lookup
        cid = category_map.get((cat_name, subcat))
        if cid is not None:
            return cid

        # 2. Fallback to default subcategory for this category
        def_sub = DEFAULT_SUBCATS.get(cat_name)
        if def_sub:
            cid = category_map.get((cat_name, def_sub))
            if cid is not None:
                return cid

        # 3. Check if existing category_id is already a valid subcategory id in DB
        raw_cid = row.get("category_id")
        if pd.notna(raw_cid):
            try:
                numeric_cid = int(raw_cid)
                if numeric_cid in category_map.values():
                    return numeric_cid
            except (ValueError, TypeError):
                pass

        # 4. Ultimate fallback: Other Accessories ID (73)
        return category_map.get(("Computer Accessories", "Other Accessories"), 73)

    df["category_id"] = df.apply(resolve_subcat_id, axis=1)
    df["category_id"] = df["category_id"].fillna(73).astype(int)

    # Convert specifications JSON strings into Python dictionaries
    def parse_specs(value):
        if isinstance(value, dict):
            return normalize_spec(value)

        if value is None:
            return {}

        if isinstance(value, float) and pd.isna(value):
            return {}

        if isinstance(value, str):
            value = value.strip()
            if not value:
                return {}
            return normalize_spec(json.loads(value))

        return {}


    df["specifications"] = df["specifications"].apply(parse_specs)

    df["promo_badge"] = df["promo_badge"].astype("string").fillna("").str.strip()

    invalid_badges = {"nan", "none", "null", "<na>"}

    df.loc[df["promo_badge"].str.casefold().isin(invalid_badges),"promo_badge"] = "" 
    return df