import pandas as pd

from tests.conftest import import_data_preparation_offline


def test_prepare_dataframe_maps_subcategories_and_parses_specs(monkeypatch, mock_subcategory_map):
    dp = import_data_preparation_offline()
    monkeypatch.setattr(dp, "get_subcategory_name_to_id", lambda: mock_subcategory_map)

    df = pd.DataFrame([
        {
            "Unnamed: 0": 0,
            "category_name": "Smartphones",
            "subcategory": "Android",
            "category_id": 1,
            "brand": "Samsung",
            "model": "Galaxy S24",
            "specifications": '{"ram_gb": 8, "storage_gb": 256}',
            "promo_badge": None,
        },
        {
            "Unnamed: 0": 1,
            "category_name": "Gaming",
            "subcategory": "NonExistentSubcat",
            "category_id": 5,
            "brand": "Razer",
            "model": "Viper",
            "specifications": None,
            "promo_badge": "nan",
        },
        {
            "Unnamed: 0": 2,
            "category_name": "Laptops",
            "subcategory": "Gaming Laptops",
            "category_id": 2,
            "brand": "MSI",
            "model": "Unknown",  # should be dropped
            "specifications": "{}",
            "promo_badge": "Black Friday",
        },
    ])

    out = dp.prepare_dataframe(df)
    assert "Unnamed: 0" not in out.columns
    assert len(out) == 2
    assert list(out["category_id"]) == [30, 41]  # Android=30, Gaming fallback Gaming Accessories=41
    assert out.iloc[0]["specifications"] == {"ram_gb": 8, "storage_gb": 256}
    assert out.iloc[1]["specifications"] == {}
    assert out.iloc[0]["promo_badge"] == ""
    assert out.iloc[1]["promo_badge"] == ""


def test_normalize_spec_and_prepare_dataframe_canonical_numbers(monkeypatch, mock_subcategory_map):
    from src.utils import normalize_spec

    assert normalize_spec(15.0) == 15
    assert isinstance(normalize_spec(15.0), int)
    assert normalize_spec(15.6) == 15.6
    assert normalize_spec({"screen_size_inch": 15.0, "nested": [16.0, 15.6, "FHD"]}) == {
        "screen_size_inch": 15,
        "nested": [16, 15.6, "FHD"],
    }

    dp = import_data_preparation_offline()
    monkeypatch.setattr(dp, "get_subcategory_name_to_id", lambda: mock_subcategory_map)

    df = pd.DataFrame([
        {
            "category_name": "Laptops",
            "subcategory": "Standard Laptops",
            "category_id": 2,
            "brand": "MSI",
            "model": "Modern 15",
            "specifications": '{"screen_size_inch": 15.0, "ram_gb": 16.0}',
            "promo_badge": None,
        },
        {
            "category_name": "Laptops",
            "subcategory": "Standard Laptops",
            "category_id": 2,
            "brand": "HP",
            "model": "ProBook 450",
            "specifications": {"screen_size_inch": 15.0, "ram_gb": 8},
            "promo_badge": None,
        },
    ])
    out = dp.prepare_dataframe(df)
    assert out.iloc[0]["specifications"] == {"screen_size_inch": 15, "ram_gb": 16}
    assert out.iloc[1]["specifications"] == {"screen_size_inch": 15, "ram_gb": 8}
    assert isinstance(out.iloc[0]["specifications"]["screen_size_inch"], int)

