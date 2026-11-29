import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd

import src.main as main_mod
import src.services.pipeline_service as service_mod
from tests.conftest import import_data_preparation_offline


def test_print_summary_has_no_debug_prints(capsys):
    df = pd.DataFrame({"brand": ["Samsung"], "model": ["S24"], "category_id": [30], "specifications": [{}]})
    df.attrs["summary"] = [{"retailer": "jumia", "scraped": 10, "clean": 8, "dropped": 2, "status": "ok"}]
    df.attrs["seconds"] = 60.0

    main_mod.print_summary(df)
    out = capsys.readouterr().out
    assert "Final DataFrame: 1 rows x 4 columns" in out
    assert "(1, 4)" not in out  # old debug print(df.shape) removed
    assert "specifications" not in out  # old debug df[...].head() removed


def test_run_pipeline_isolates_failures_and_writes_checkpoints(tmp_path, monkeypatch, mock_subcategory_map):
    dp = import_data_preparation_offline()
    monkeypatch.setattr(dp, "get_subcategory_name_to_id", lambda: mock_subcategory_map)

    class GoodScraper:
        def __init__(self, **kwargs):
            pass

        def run(self, category_ids=None):
            return [{
                "retailer_id": 6,
                "retailer_name": "Setup Game",
                "category_id": 2,
                "category_name": "Laptops",
                "brand": "MSI",
                "model": "Cyborg 15",
                "product_name": "MSI Cyborg 15 Core i7 RTX 4060 16Go 512Go SSD",
                "retailer_sku": "999",
                "product_url": "https://setupgame.ma/produit/msi-cyborg-15/",
                "regular_price": 12000.0,
                "current_price": 10990.0,
                "discount_percentage": 8.4,
                "promo_badge": "Promo",
                "availability": "In Stock",
                "currency": "MAD",
                "scraped_at": "2026-11-24T10:00:00Z",
            }]

    class BrokenScraper:
        def __init__(self, **kwargs):
            pass

        def run(self, category_ids=None):
            raise RuntimeError("Network timeout")

    monkeypatch.setattr(
        service_mod,
        "PIPELINE",
        [
            {"key": "good_shop", "module": "fake.good", "class": "GoodScraper"},
            {"key": "broken_shop", "module": "fake.broken", "class": "BrokenScraper"},
        ],
    )

    orig_import = service_mod.importlib.import_module

    def fake_import(name, *args, **kwargs):
        if name == "fake.good":
            return SimpleNamespace(GoodScraper=GoodScraper)
        if name == "fake.broken":
            return SimpleNamespace(BrokenScraper=BrokenScraper)
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr(service_mod.importlib, "import_module", fake_import)

    # Simulate DB failure on save_db=True: checkpoint CSV must still exist and row is preserved!
    def failing_db_save(df, retailer_key):
        raise ConnectionError("PostgreSQL unreachable")

    monkeypatch.setattr(service_mod, "_persist_to_db", failing_db_save)

    df = main_mod.run_pipeline(
        max_workers=1,
        checkpoint_dir=tmp_path,
        save_db=True,
    )

    assert len(df) == 1
    assert (tmp_path / "good_shop_clean.csv").exists()
    summary = {r["retailer"]: r for r in df.attrs["summary"]}
    assert summary["good_shop"]["clean"] == 1
    assert "db failed" in summary["good_shop"]["status"]
    assert summary["broken_shop"]["status"] == "FAILED: RuntimeError"


def test_main_writes_csv_even_with_no_db(tmp_path, monkeypatch):
    csv_out = tmp_path / "out.csv"
    sample = pd.DataFrame([{"brand": "Apple", "model": "iPhone 15", "category_id": 46}])
    sample.attrs["summary"] = [{"retailer": "jumia", "scraped": 1, "clean": 1, "dropped": 0, "status": "ok"}]
    sample.attrs["seconds"] = 1.0

    promo_mock = MagicMock()
    monkeypatch.setattr(main_mod, "run_pipeline", lambda **kwargs: sample)
    monkeypatch.setattr(main_mod, "_run_daily_promotions", promo_mock)
    res = main_mod.main(["--retailers", "jumia", "--no-db", "--no-checkpoints", "--output", "csv", "--csv-path", str(csv_out)])
    assert len(res) == 1
    assert csv_out.exists()
    promo_mock.assert_not_called()


def test_main_runs_daily_promotions_after_csv_when_db_enabled(tmp_path, monkeypatch):
    csv_out = tmp_path / "out.csv"
    sample = pd.DataFrame([{"brand": "Apple", "model": "iPhone 15", "category_id": 46}])
    sample.attrs["summary"] = [{"retailer": "jumia", "scraped": 1, "clean": 1, "dropped": 0, "status": "ok"}]
    sample.attrs["seconds"] = 1.0

    call_order = []
    orig_save_csv = main_mod.save_csv

    def tracked_save_csv(df, path):
        call_order.append("save_csv")
        return orig_save_csv(df, path)

    def failing_promos():
        call_order.append("promotions")
        raise RuntimeError("DB timeout")

    monkeypatch.setattr(main_mod, "run_pipeline", lambda **kwargs: sample)
    monkeypatch.setattr(main_mod, "save_csv", tracked_save_csv)
    monkeypatch.setattr(main_mod, "_run_daily_promotions", failing_promos)

    res = main_mod.main(["--retailers", "jumia", "--no-checkpoints", "--output", "csv", "--csv-path", str(csv_out)])
    assert len(res) == 1
    assert csv_out.exists()
    assert call_order == ["save_csv", "promotions"]


class DummyParallelScraperA:
    def __init__(self, **kwargs):
        pass

    def run(self, category_ids=None):
        return [{
            "retailer_id": 1,
            "retailer_name": "Electroplanet",
            "category_id": 1,
            "category_name": "Smartphones",
            "brand": "Apple",
            "model": "iPhone 15",
            "product_name": "Apple iPhone 15 128Go Noir",
            "retailer_sku": "p101",
            "product_url": "https://www.electroplanet.ma/p101-iphone-15.html",
            "regular_price": 9999.0,
            "current_price": 8999.0,
            "discount_percentage": 10.0,
            "promo_badge": None,
            "availability": "In Stock",
            "currency": "MAD",
            "scraped_at": "2026-11-24T10:00:00Z",
        }]


class DummyParallelScraperB:
    def __init__(self, **kwargs):
        pass

    def run(self, category_ids=None):
        return [{
            "retailer_id": 6,
            "retailer_name": "Setup Game",
            "category_id": 5,
            "category_name": "Gaming",
            "brand": "Sony",
            "model": "DualSense",
            "product_name": "Sony DualSense PS5 Blanc",
            "retailer_sku": "sg202",
            "product_url": "https://setupgame.ma/produit/dualsense-ps5/",
            "regular_price": 850.0,
            "current_price": 750.0,
            "discount_percentage": 11.8,
            "promo_badge": "Promo",
            "availability": "In Stock",
            "currency": "MAD",
            "scraped_at": "2026-11-24T10:00:00Z",
        }]


def test_run_pipeline_parallel_processes_preserve_order(tmp_path, monkeypatch, mock_subcategory_map):
    """Verify parallel execution branch cleans, checkpoints, is picklable, and preserves PIPELINE order."""
    import concurrent.futures
    import pickle

    dp = import_data_preparation_offline()
    monkeypatch.setattr(dp, "get_subcategory_name_to_id", lambda: mock_subcategory_map)

    # Confirm worker function is top-level & picklable for ProcessPoolExecutor on Windows
    assert pickle.dumps(main_mod._run_retailer_worker)

    monkeypatch.setattr(
        service_mod,
        "PIPELINE",
        [
            {"key": "shop_a", "module": "tests.test_main_pipeline", "class": "DummyParallelScraperA"},
            {"key": "shop_b", "module": "tests.test_main_pipeline", "class": "DummyParallelScraperB"},
        ],
    )
    # Use ThreadPoolExecutor as drop-in for ProcessPoolExecutor so offline DB mocks apply in-process
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", concurrent.futures.ThreadPoolExecutor)

    df = main_mod.run_pipeline(
        max_workers=2,
        checkpoint_dir=tmp_path,
        save_db=False,
    )

    assert len(df) == 2
    assert [r["retailer"] for r in df.attrs["summary"]] == ["shop_a", "shop_b"]
    assert all(r["status"] == "ok" and r["clean"] == 1 for r in df.attrs["summary"])
    assert (tmp_path / "shop_a_clean.csv").exists()
    assert (tmp_path / "shop_b_clean.csv").exists()


def test_cli_browser_channel_flags_and_docker_default(monkeypatch):
    from src.collectors.electroplanet_scraper import ElectroplanetScraper
    from src.collectors.jumia_scraper import JumiaScraper
    from src.collectors.marjan_mall_scraper import MarjaneMallScraper

    # Docker-safe default: use Playwright's bundled Chromium (use_chrome_channel=False)
    assert ElectroplanetScraper().use_chrome_channel is False
    assert JumiaScraper().use_chrome_channel is False
    assert MarjaneMallScraper().use_chrome_channel is False

    seen_flags = []
    empty_df = pd.DataFrame()
    empty_df.attrs["summary"] = []
    empty_df.attrs["seconds"] = 0.0

    def fake_run_pipeline(**kwargs):
        seen_flags.append(kwargs["use_chrome_channel"])
        return empty_df

    monkeypatch.setattr(main_mod, "run_pipeline", fake_run_pipeline)
    main_mod.main(["--retailers", "jumia", "--no-db", "--no-checkpoints"])
    main_mod.main(["--retailers", "jumia", "--no-db", "--no-checkpoints", "--bundled"])
    main_mod.main(["--retailers", "jumia", "--no-db", "--no-checkpoints", "--chrome"])
    assert seen_flags == [False, False, True]


def test_worker_flags_blocked_and_partial_blocked_runs(monkeypatch, mock_subcategory_map):
    dp = import_data_preparation_offline()
    monkeypatch.setattr(dp, "get_subcategory_name_to_id", lambda: mock_subcategory_map)

    class FullyBlockedScraper:
        def __init__(self, **kwargs):
            self.blocked_urls = []

        def run(self, category_ids=None):
            self.blocked_urls = ["https://setupgame.ma/a/", "https://setupgame.ma/b/"]
            return []

    class PartiallyBlockedScraper:
        def __init__(self, **kwargs):
            self.blocked_urls = []

        def run(self, category_ids=None):
            self.blocked_urls = ["https://setupgame.ma/page/2/"]
            return [{
                "retailer_id": 6,
                "retailer_name": "Setup Game",
                "category_id": 2,
                "category_name": "Laptops",
                "brand": "MSI",
                "model": "Cyborg 15",
                "product_name": "MSI Cyborg 15 Core i7 RTX 4060 16Go 512Go SSD",
                "retailer_sku": "999",
                "product_url": "https://setupgame.ma/produit/msi-cyborg-15/",
                "regular_price": 12000.0,
                "current_price": 10990.0,
                "discount_percentage": 8.4,
                "promo_badge": "Promo",
                "availability": "In Stock",
                "currency": "MAD",
                "scraped_at": "2026-11-24T10:00:00Z",
            }]

    orig_import = service_mod.importlib.import_module
    monkeypatch.setattr(
        service_mod.importlib,
        "import_module",
        lambda name, *a, **kw: (
            SimpleNamespace(FullyBlockedScraper=FullyBlockedScraper, PartiallyBlockedScraper=PartiallyBlockedScraper)
            if name == "fake.blocked"
            else orig_import(name, *a, **kw)
        ),
    )

    row_full, df_full = service_mod._run_retailer_worker(
        {"key": "sg_full", "module": "fake.blocked", "class": "FullyBlockedScraper"},
        category_ids=None, max_pages=None, headless=True, use_chrome_channel=False,
    )
    assert df_full.empty
    assert row_full["status"] == "FAILED: BlockedByAntiBotError (2 URLs)"

    row_partial, df_partial = service_mod._run_retailer_worker(
        {"key": "sg_partial", "module": "fake.blocked", "class": "PartiallyBlockedScraper"},
        category_ids=None, max_pages=None, headless=True, use_chrome_channel=False,
    )
    assert len(df_partial) == 1
    assert row_partial["status"] == "partial (blocked: 1 URLs)"


