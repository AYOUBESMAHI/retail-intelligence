import json
import pandas as pd

from src.cleaning.product_enricher import (
    STATIC_SUBCATS_BY_CAT,
    classify_subcategory,
    correct_category,
    enrich_dataframe,
    extract_specifications,
    is_drop_candidate,
)


def test_classify_subcategory_strictly_matches_db_taxonomy():
    samples = [
        ("Apple iPhone 15 Pro 256Go", "Smartphones", "Apple", "iPhone 15 Pro", ""),
        ("Samsung Galaxy A55 5G", "Smartphones", "Samsung", "Galaxy A55", ""),
        ("MSI Cyborg 15 RTX 4060", "Laptops", "MSI", "Cyborg 15", ""),
        ("Lenovo ThinkPad L13 Gen 2", "Laptops", "Lenovo", "ThinkPad L13 Gen 2", ""),
        ("HP 250 G9 i5", "Laptops", "HP", "250 G9", ""),
        ("PC Gamer RTX 4070", "Desktop Computers", "SG", "Ryzen 5 RTX 4070", ""),
        ("MSI G274F 180Hz IPS", "Monitors", "MSI", "G274F", ""),
        ("LG OLED55C4 4K", "TVs", "LG", "OLED55C4", ""),
        ("Apple iPad Air M2", "Tablets", "Apple", "iPad Air", ""),
        ("Epson EcoTank L3250", "Printers", "Epson", "EcoTank L3250", ""),
        ("Chaise Gamer Hybrok", "Gaming", "Hybrok", "Fighter", ""),
        ("Sacoche PC Portable 15.6", "Gaming", "Generic", "Sacoche", ""),  # Not Bags & Cases in Gaming!
        ("Chargeur PC Portable 65W", "Computer Accessories", "HP", "Chargeur 65W", ""),  # Maps to Cables & Adapters
        ("Chaise Ergonomique Bureau", "Computer Accessories", "Generic", "Chaise", ""),  # Maps to Other Accessories
        ("Clavier Mécanique RGB", "Computer Components", "Redragon", "K552", ""),  # Maps to Other Components
        ("Gigabyte RTX 4060 Eagle", "Computer Components", "Gigabyte", "RTX 4060", ""),
    ]
    for pname, cat, brand, model, url in samples:
        subcat = classify_subcategory(pname, cat, brand, model, url)
        assert subcat in STATIC_SUBCATS_BY_CAT[cat], f"Invalid ({cat}, {subcat}) for {pname}"

    assert classify_subcategory("Chargeur 65W", "Computer Accessories", "HP", "65W", "") == "Cables & Adapters"
    assert classify_subcategory("Chaise Bureau", "Computer Accessories", "Generic", "Chaise", "") == "Other Accessories"
    assert classify_subcategory("Sacoche Switch", "Gaming", "Generic", "Sacoche", "") == "Gaming Accessories"
    assert classify_subcategory("Clavier RGB", "Computer Components", "Redragon", "K552", "") == "Other Components"


def test_extract_specifications_across_categories():
    laptop_specs = extract_specifications(
        "MSI Cyborg 15.6\" FHD 144Hz Core i7-13620H 16Go RAM 512Go NVMe SSD RTX 4060 8Go Noir",
        category_name="Laptops",
        subcategory="Gaming Laptops",
    )
    assert laptop_specs["screen_size_inch"] == 15.6
    assert laptop_specs["resolution"] == "FHD"
    assert laptop_specs["refresh_rate_hz"] == 144
    assert laptop_specs["gpu"].upper().startswith("RTX 4060")
    assert laptop_specs["ram_gb"] == 16  # 8Go VRAM stripped before RAM detection!
    assert laptop_specs["storage_gb"] == 512
    assert laptop_specs["storage_type"] == "NVMe SSD"
    assert laptop_specs["color"] == "Black"

    psu_specs = extract_specifications(
        "Corsair RM750e 750W 80 Plus Gold Alimentation",
        category_name="Computer Components",
        subcategory="Power Supplies (PSUs)",
    )
    assert psu_specs["wattage_w"] == 750
    assert psu_specs["efficiency_rating"] == "80 Plus Gold"


def test_is_drop_candidate_filters_junk_and_landlines():
    assert is_drop_candidate(pd.Series({
        "product_name": "Carte Cadeau PlayStation 20 USD",
        "product_url": "https://example.com/psn",
        "retailer_sku": "123",
        "model": "PSN 20",
        "retailer_name": "Jumia Morocco",
    })) is True

    assert is_drop_candidate(pd.Series({
        "product_name": "Gigaset Téléphone Fixe DECT Sans Fil",
        "product_url": "https://www.marjanemall.ma/p/gigaset",
        "retailer_sku": "123",
        "model": "Gigaset",
        "retailer_name": "Marjane Mall",
    })) is True

    assert is_drop_candidate(pd.Series({
        "product_name": "Apple iPhone 15 128Go",
        "product_url": "https://www.electroplanet.ma/pc123-iphone-15.html",
        "retailer_sku": "",
        "model": "iPhone 15",
        "retailer_name": "Electroplanet",
    })) is True


def test_enrich_dataframe_end_to_end_and_promo_cleaning():
    df = pd.DataFrame([
        {
            "retailer_id": 2,
            "retailer_name": "Jumia Morocco",
            "category_id": 1,
            "category_name": "Smartphones",
            "brand": "Samsung",
            "model": "Galaxy A55",
            "product_name": "Samsung Galaxy A55 5G 8Go 256Go Noir",
            "retailer_sku": "111",
            "product_url": "https://www.jumia.ma/galaxy-a55.html",
            "regular_price": 4500.0,
            "current_price": 3999.0,
            "discount_percentage": 11.1,
            "promo_badge": "Jumia Express",
            "availability": "In Stock",
            "currency": "MAD",
            "scraped_at": "2026-11-24T10:00:00Z",
        },
        {
            "retailer_id": 1,
            "retailer_name": "Electroplanet",
            "category_id": 2,
            "category_name": "Laptops",
            "brand": "HP",
            "model": "ProBook 650",
            "product_name": "HP ProBook 650 G5 Remis à neuf Core i5 16Go 256Go SSD",
            "retailer_sku": "p999",
            "product_url": "https://www.electroplanet.ma/p999-hp.html",
            "regular_price": 4000.0,
            "current_price": 3500.0,
            "discount_percentage": 12.5,
            "promo_badge": "Black Friday",
            "availability": "In Stock",
            "currency": "MAD",
            "scraped_at": "2026-11-24T10:00:00Z",
        },
    ])

    enriched = enrich_dataframe(df)
    assert len(enriched) == 2
    assert "condition" not in enriched.columns
    assert enriched.loc[0, "promo_badge"] == ""
    assert enriched.loc[0, "subcategory"] == "Android"

    assert enriched.loc[1, "promo_badge"] == "Black Friday"
    assert enriched.loc[1, "subcategory"] == "Ultrabooks & Business Laptops"
    assert enriched.loc[1, "model"] == "ProBook 650 G5"
    specs = json.loads(enriched.loc[1, "specifications"])
    assert specs["ram_gb"] == 16
    assert specs["storage_gb"] == 256


def test_correct_category_reclassifies_tablets_from_smartphones():
    cid, cname = correct_category(pd.Series({
        "product_name": "Samsung Galaxy Tab S9 128Go",
        "product_url": "https://www.marjanemall.ma/p/tab-s9",
        "category_id": 1,
        "category_name": "Smartphones",
    }))
    assert cname == "Tablets"
    assert cid == 8

