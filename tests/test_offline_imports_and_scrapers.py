import subprocess
import sys
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_offline_imports_without_live_db():
    """All core modules and all 6 scrapers must import cleanly even if PostgreSQL is unreachable."""
    code = """
import os, sys
os.environ["DATABASE_URL"] = "invalid://offline"
import src.config
import src.main
import src.cleaning.product_parser
import src.cleaning.product_enricher
import src.collectors.electroplanet_scraper
import src.collectors.jumia_scraper
import src.collectors.marjan_mall_scraper
import src.collectors.micro_magma_scraper
import src.collectors.next_level_pc_scraper
import src.collectors.setup_game_scraper
assert "src.database.queries" not in sys.modules
assert src.config.get_retailer_info(1)["retailer_name"] == "Electroplanet"
assert src.config.get_retailer_info(2)["retailer_name"] == "Jumia Morocco"
assert src.config.get_retailer_info(3)["retailer_name"] == "Marjane Mall"
assert src.config.get_retailer_info(4)["retailer_name"] == "Next Level PC"
assert src.config.get_retailer_info(5)["retailer_name"] == "MicroMagma"
assert src.config.get_retailer_info(6)["retailer_name"] == "Setup Game"
assert not hasattr(src.collectors.marjan_mall_scraper, "classify_phone_type")
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Offline import failed:\n{proc.stderr}"


def test_get_retailer_info_handles_none_from_db(monkeypatch):
    """If get_retailer_by_id returns None, get_retailer_info falls back to DEFAULT_RETAILERS."""
    import src.config as cfg

    cfg.get_retailer_info.cache_clear()
    monkeypatch.setattr("src.config.DEFAULT_RETAILERS", {
        99: {"id": 99, "retailer_name": "MockShop", "website_url": "https://mock.ma/", "currency": "MAD"}
    })
    info = cfg.get_retailer_info(99)
    assert info["website_url"] == "https://mock.ma/"
    cfg.get_retailer_info.cache_clear()


def test_scraper_static_card_parsing():
    """Verify card parsing across scrapers using small static fixtures (no browser/network)."""
    from src.collectors.electroplanet_scraper import ElectroplanetScraper
    from src.collectors.jumia_scraper import JumiaScraper
    from src.collectors.marjan_mall_scraper import parse_marjane_card_data
    from src.collectors.micro_magma_scraper import parse_card_fields as parse_micro
    from src.collectors.next_level_pc_scraper import parse_card_fields as parse_nl
    from src.collectors.setup_game_scraper import parse_card_fields as parse_sg

    ep_rec = ElectroplanetScraper._build_record(
        {
            "url": "https://www.electroplanet.ma/p12345-samsung-galaxy-a55.html",
            "retailer_name": "Samsung Galaxy A55 5G",
            "brand": "Samsung",
            "ref": "A55",
            "old": {"amount": "4500", "text": "4 500 DH"},
            "special": {"amount": "3999", "text": "3 999 DH"},
            "normal": None,
            "badge": "Black Friday -11%",
            "outOfStock": False,
        },
        category_id=1,
        category_name="Smartphones",
        retailer_info={"id": 1, "retailer_name": "Electroplanet", "website_url": "https://www.electroplanet.ma/", "currency": "MAD"},
    )
    assert ep_rec is not None
    assert ep_rec["current_price"] == 3999.0
    assert ep_rec["regular_price"] == 4500.0
    assert ep_rec["promo_badge"] == "Black Friday"

    jumia_rec = JumiaScraper._build_record(
        {
            "href": "/samsung-galaxy-s24-67237290.html",
            "gtmBrand": "Samsung",
            "gtmId": "SA123",
            "gtmName": "Samsung Galaxy S24 256Go",
            "prcText": "8 499,00 Dhs",
            "oldText": "9 499,00 Dhs",
            "badge": "Jumia Express",
            "visibleText": "Jumia Express -10%",
            "outOfStock": False,
        },
        category_id=1,
        category_name="Smartphones",
        retailer_info={"id": 2, "retailer_name": "Jumia Morocco", "website_url": "https://www.jumia.ma/", "currency": "MAD"},
    )
    assert jumia_rec is not None
    assert jumia_rec["promo_badge"] is None  # non-promo fulfillment badge filtered
    assert jumia_rec["current_price"] == 8499.0

    mm_parsed = parse_marjane_card_data({
        "href": "/p/apple-iphone-15-128go-abc123",
        "imgAlt": "Apple iPhone 15 128Go Noir",
        "headingText": "",
        "oldText": "10 500 DH",
        "fullText": "Apple iPhone 15 128Go Noir\n9 499 DH\n10 500 DH\nVente Flash",
    })
    assert mm_parsed["current_price"] == 9499.0
    assert mm_parsed["regular_price"] == 10500.0
    assert mm_parsed["promo_badge"] == "Vente Flash"

    micro_parsed = parse_micro({
        "href": "/smartphones/item/88832-xiaomi-redmi-note-14",
        "imgAlt": "Xiaomi Redmi Note 14 256Go",
        "cardText": "Xiaomi Redmi Note 14 256Go\n2 199 DHs\n2 499 DHs",
        "textNodes": ["En stock"],
    })
    assert micro_parsed["current_price"] == 2199.0
    assert micro_parsed["regular_price"] == 2499.0

    nl_parsed = parse_nl({
        "name": "MSI GeForce RTX 4060 Ventus 2X 8Go",
        "metaBrand": "MSI",
        "priceText": "3 490,00 MAD",
        "regPriceText": "3 890,00 MAD",
        "flagsText": "En promo",
        "fullText": "",
    })
    assert nl_parsed["brand"] == "MSI"
    assert nl_parsed["current_price"] == 3490.0
    assert nl_parsed["promo_badge"] == "Promo"

    sg_parsed = parse_sg({
        "name": "Logitech G Pro X Superlight 2",
        "priceText": "1 690 MAD",
        "regPriceText": "",
        "badgeText": "Nouveau",
        "fullText": "Logitech G Pro X Superlight 2 1 690 MAD Nouveau",
    })
    assert sg_parsed["promo_badge"] is None
    assert sg_parsed["availability"] == "In Stock"


def test_base_scraper_inheritance_and_shared_helpers():
    """Verify all 6 scrapers inherit BaseScraper and shared helpers handle edge cases cleanly."""
    from src.collectors.base_scraper import (
        BaseScraper,
        normalize_promo_badge,
        normalize_url,
        parse_price,
    )
    from src.collectors.electroplanet_scraper import ElectroplanetScraper
    from src.collectors.jumia_scraper import JumiaScraper
    from src.collectors.marjan_mall_scraper import MarjaneMallScraper
    from src.collectors.micro_magma_scraper import MicroMagmaScraper
    from src.collectors.next_level_pc_scraper import NextLevelPCScraper
    from src.collectors.setup_game_scraper import SetupGameScraper

    for cls in (
        ElectroplanetScraper,
        JumiaScraper,
        MarjaneMallScraper,
        MicroMagmaScraper,
        NextLevelPCScraper,
        SetupGameScraper,
    ):
        assert issubclass(cls, BaseScraper)

    assert parse_price("10 499,00 MAD") == 10499.0
    assert parse_price("1,849.50 Dhs") == 1849.5
    assert normalize_url("https://example.com/item/123/?page=2#top") == "https://example.com/item/123"
    # 'PCI Express' in body text must not swallow a real Promo badge
    assert normalize_promo_badge(badge_text="", context_text="SSD NVMe PCI Express 4.0 Promo") == "Promo"
    assert normalize_promo_badge(badge_text="Jumia Express", context_text="Promo") is None


def test_open_page_fails_fast_on_anti_bot_block():
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from src.collectors.base_scraper import BlockedByAntiBotError, is_anti_bot_block
    from src.collectors.setup_game_scraper import SetupGameScraper

    assert is_anti_bot_block(403, "Any title") is True
    assert is_anti_bot_block(200, "Just a moment...") is True
    assert is_anti_bot_block(200, "PC Portable - Setup Game") is False

    scraper = SetupGameScraper()
    mock_page = MagicMock()
    mock_page.goto.return_value = SimpleNamespace(status=403)
    mock_page.title.return_value = "Just a moment..."

    with pytest.raises(BlockedByAntiBotError, match="HTTP 403"):
        scraper._open_page(mock_page, "https://setupgame.ma/categorie-produit/pc-gamer-maroc/", retries=2)

    # Fails fast on attempt 1 without waiting for selector or retrying
    assert mock_page.goto.call_count == 1
    mock_page.wait_for_selector.assert_not_called()
    assert scraper.blocked_urls == ["https://setupgame.ma/categorie-produit/pc-gamer-maroc/"]

    # Normal 404 still returns False cleanly without marking blocked_urls
    mock_page.reset_mock()
    mock_page.goto.return_value = SimpleNamespace(status=404)
    mock_page.title.return_value = "Page non trouvée - 404"
    assert scraper._open_page(mock_page, "https://setupgame.ma/missing/", retries=2) is False
    assert len(scraper.blocked_urls) == 1


def test_base_scraper_raises_when_cancel_event_set():
    import threading
    from unittest.mock import MagicMock
    from src.collectors.base_scraper import ScraperCancelledError
    from src.collectors.setup_game_scraper import SetupGameScraper

    ev = threading.Event()
    ev.set()
    scraper = SetupGameScraper()
    scraper._cancel_event = ev

    mock_page = MagicMock()
    with pytest.raises(ScraperCancelledError):
        scraper._open_page(mock_page, "https://example.com")
    mock_page.goto.assert_not_called()

