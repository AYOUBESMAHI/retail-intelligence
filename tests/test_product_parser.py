import pandas as pd

from src.cleaning.product_parser import (
    clean_dataframe,
    clean_name,
    detect_brand,
    detect_model,
    fix_category,
    fix_mojibake,
    is_laptop,
    parse_product,
)


def test_fix_mojibake_decodes_french_characters():
    assert fix_mojibake("TÃ©lÃ©phone Portable Ã©lÃ©gant Ã\xa0 prix rÃ©duit") == "Téléphone Portable élégant à prix réduit"
    assert fix_mojibake("PC Portable Dell Latitude â€“ 16Go") == "PC Portable Dell Latitude – 16Go"
    assert fix_mojibake("Écran Gamer Incurvé") == "Écran Gamer Incurvé"


def test_is_laptop_distinguishes_laptops_from_accessories():
    assert is_laptop("Lenovo ThinkPad X270 Core i5 8Go 256Go SSD") is True
    assert is_laptop("PC Portable HP ProBook 650 G5 i5-8265U 16Go 256Go") is True
    assert is_laptop("Sac à dos pour PC portable 15.6 pouces") is False
    assert is_laptop("Chargeur pour ordinateur portable HP 65W") is False


def test_parse_product_brands_and_models():
    name, brand, model = parse_product("PC PORTABLE LENOVO THINKPAD X270 I5 8GO 256GO", "Laptops")
    assert brand == "Lenovo"
    assert model.lower().startswith("thinkpad x270")

    _, g_brand, g_model = parse_product("Grand Theft Auto V - PS5", "Gaming")
    assert g_brand == "Rockstar"
    assert "Theft Auto V" in g_model

    _, gpu_brand, gpu_model = parse_product("MSI GeForce RTX 4060 Ventus 2X Black 8GB", "Computer Components")
    assert gpu_brand == "MSI"
    assert "RTX 4060" in gpu_model


def test_detect_brand_and_model_edge_cases():
    assert detect_brand("MacBook Air M2 8Go 256Go", category="Laptops") == "Apple"
    assert detect_brand("Huawei FreeClip Écouteurs", category="Computer Accessories") == "Huawei"
    assert detect_model("Sony DualSense Wireless Controller PS5", "Sony", "Gaming") == "DualSense"


def test_fix_category_rules_from_json():
    # Laptop wrongly scraped under Computer Accessories -> Laptops
    cid, cname = fix_category("Lenovo ThinkPad X270 Core i5 8Go 256Go SSD", "https://example.com/bag", 10, "Computer Accessories")
    assert cname == "Laptops"
    assert cid == 2

    # NextLevelPC TVs are monitors
    cid, cname = fix_category("Samsung Odyssey G5 27\"", "https://nextlevelpc.ma/687-televiseur/g5.html", 7, "TVs")
    assert cname == "Monitors"
    assert cid == 6

    # Marjane tablet in Smartphones -> Tablets
    cid, cname = fix_category("Samsung Galaxy Tab A9 64Go", "https://www.marjanemall.ma/p/tab-a9", 1, "Smartphones")
    assert cname == "Tablets"
    assert cid == 8


def test_clean_dataframe_normalizes_and_drops_empty_models():
    raw = pd.DataFrame([
        {
            "product_name": "PC Portable HP EliteBook 840 G5 i5 8Go 256Go",
            "category_id": 10,
            "category_name": "Computer Accessories",
            "brand": "HP",
            "model": "",
            "product_url": "https://example.com/hp-840",
        },
        {
            "product_name": "Câble HDMI",
            "category_id": 10,
            "category_name": "Computer Accessories",
            "brand": "",
            "model": "",
            "product_url": "https://example.com/hdmi",
        },
    ])
    cleaned = clean_dataframe(raw)
    assert len(cleaned) == 2
    assert cleaned.loc[0, "category_name"] == "Laptops"
    assert cleaned.loc[0, "brand"] == "HP"
    assert "EliteBook 840" in cleaned.loc[0, "model"]

