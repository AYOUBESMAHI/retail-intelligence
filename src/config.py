import os
from pathlib import Path
from dotenv import load_dotenv 

load_dotenv()

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
DATABASE_URL = os.getenv("DATABASE_URL")

# --------------------------------------------------------------------------- #
# Scraping Defaults & Anti-bot Settings
# --------------------------------------------------------------------------- #
HEADLESS = True
USE_CHROME_CHANNEL = os.getenv("USE_CHROME_CHANNEL", "false").lower() in ("1", "true", "yes")
TIMEOUT = 30000
MAX_RETRIES = 3
HARD_PAGE_LIMIT = 300

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_LOCALE = "fr-FR"
DEFAULT_TIMEZONE = "Africa/Casablanca"

# --------------------------------------------------------------------------- #
# Market
# --------------------------------------------------------------------------- #
COUNTRY = "Morocco"
CURRENCY = "MAD"

# --------------------------------------------------------------------------- #
# Standard Snapshot CSV / DB Schema Fieldnames
# --------------------------------------------------------------------------- #
FIELDNAMES = [
    "retailer_id",
    "retailer_name",
    "category_id",
    "category_name",
    "brand",
    "model",
    "product_name",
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

from functools import lru_cache
from typing import Dict, List, Optional

# --------------------------------------------------------------------------- #
# Offline Fallbacks & Lazy Database Registry
# --------------------------------------------------------------------------- #
DEFAULT_RETAILERS: Dict[int, Dict] = {
    1: {
        "id": 1,
        "country_id": 1,
        "retailer_name": "Electroplanet",
        "website_url": "https://www.electroplanet.ma/",
        "currency": "MAD",
        "is_active": True,
    },
    2: {
        "id": 2,
        "country_id": 1,
        "retailer_name": "Jumia Morocco",
        "website_url": "https://www.jumia.ma/",
        "currency": "MAD",
        "is_active": True,
    },
    3: {
        "id": 3,
        "country_id": 1,
        "retailer_name": "Marjane Mall",
        "website_url": "https://www.marjanemall.ma/",
        "currency": "MAD",
        "is_active": True,
    },
    4: {
        "id": 4,
        "country_id": 1,
        "retailer_name": "Next Level PC",
        "website_url": "https://nextlevelpc.ma/",
        "currency": "MAD",
        "is_active": True,
    },
    5: {
        "id": 5,
        "country_id": 1,
        "retailer_name": "MicroMagma",
        "website_url": "https://micromagma.ma/",
        "currency": "MAD",
        "is_active": True,
    },
    6: {
        "id": 6,
        "country_id": 1,
        "retailer_name": "Setup Game",
        "website_url": "https://setupgame.ma/",
        "currency": "MAD",
        "is_active": True,
    },
}

DEFAULT_CATEGORIES: Dict[int, Dict] = {
    1: {"id": 1, "name": "Smartphones"},
    2: {"id": 2, "name": "Laptops"},
    3: {"id": 3, "name": "Desktop Computers"},
    4: {"id": 4, "name": "Computer Components"},
    5: {"id": 5, "name": "Gaming"},
    6: {"id": 6, "name": "Monitors"},
    7: {"id": 7, "name": "TVs"},
    8: {"id": 8, "name": "Tablets"},
    9: {"id": 9, "name": "Printers"},
    10: {"id": 10, "name": "Computer Accessories"},
    11: {"id": 11, "name": "Home Appliances"},
}

DEFAULT_SUBCATEGORIES_BY_CATEGORY: Dict[str, List[str]] = {
    "Smartphones": ["Android", "iOS"],
    "Laptops": ["Gaming Laptops", "Standard Laptops", "Ultrabooks & Business Laptops"],
    "Desktop Computers": ["Gaming Desktops", "Office Desktops"],
    "Monitors": ["Gaming Monitors", "Office Monitors"],
    "TVs": ["OLED TVs", "QLED TVs", "Smart TVs", "Standard LED TVs"],
    "Tablets": ["Android Tablets", "E-Readers", "iPads"],
    "Printers": ["Consumables (Inks & Toners)", "Inkjet Printers", "Laser Printers", "Scanners", "Thermal Printers"],
    "Gaming": [
        "Cables & Adapters", "Consoles", "Controllers", "Gaming Accessories", "Gaming Chairs",
        "Headsets & Audio", "Keyboards", "Mice", "Mouse Pads", "Power Adapters & Chargers",
        "Speakers & Soundbars", "Stands & Mounts", "Video Games", "Webcams & Microphones",
    ],
    "Computer Accessories": [
        "Bags & Cases", "Cables & Adapters", "Controllers", "External Storage & Memory Cards",
        "Headsets & Audio", "Keyboards", "Mice", "Mouse Pads", "Networking",
        "Other Accessories", "Speakers & Soundbars", "Stands & Mounts", "Video Games",
        "Webcams & Microphones",
    ],
    "Computer Components": [
        "Bags & Cases", "Cables & Adapters", "Cooling & Thermal Paste",
        "External Storage & Memory Cards", "Graphics Cards", "Headsets & Audio",
        "Internal Storage (SSDs & HDDs)", "Mice", "Motherboards", "Mouse Pads",
        "Networking", "Other Components", "Power Adapters & Chargers",
        "Power Supplies (PSUs)", "RAM (Memory)", "Stands & Mounts", "Video Games",
        "Webcams & Microphones",
    ],
}


@lru_cache(maxsize=1)
def _load_queries_module():
    """Import src.database.queries at most once; cache None if DB is offline."""
    try:
        import src.database.queries as queries_mod
        return queries_mod
    except Exception:
        return None


@lru_cache(maxsize=16)
def get_retailer_info(retailer_id: int) -> Dict:
    """Lazily load retailer metadata from DB with safe offline fallback."""
    queries_mod = _load_queries_module()
    if queries_mod is not None:
        try:
            info = queries_mod.get_retailer_by_id(retailer_id)
            if info and info.get("website_url"):
                return info
        except Exception:
            pass
    fallback = DEFAULT_RETAILERS.get(retailer_id)
    if not fallback:
        raise ValueError(f"Unknown retailer_id: {retailer_id}")
    return dict(fallback)


@lru_cache(maxsize=1)
def get_categories_map() -> dict:
    """Lazily return dictionary of categories keyed by id: {id: {'id': id, 'name': category_name}}."""
    queries_mod = _load_queries_module()
    if queries_mod is not None:
        try:
            db_cats = queries_mod.get_categories()
            if db_cats:
                return {c["id"]: {"id": c["id"], "name": c["category_name"]} for c in db_cats}
        except Exception:
            pass
    return {k: dict(v) for k, v in DEFAULT_CATEGORIES.items()}


@lru_cache(maxsize=1)
def get_category_id_to_name_safe() -> Dict[int, str]:
    """Lazily map category_id -> category_name with offline fallback."""
    queries_mod = _load_queries_module()
    if queries_mod is not None:
        try:
            res = queries_mod.get_category_id_to_name()
            if res:
                return res
        except Exception:
            pass
    return {c["id"]: c["name"] for c in DEFAULT_CATEGORIES.values()}


@lru_cache(maxsize=1)
def get_category_name_to_id_safe() -> Dict[str, int]:
    """Lazily map category_name -> category_id with offline fallback."""
    queries_mod = _load_queries_module()
    if queries_mod is not None:
        try:
            res = queries_mod.get_category_name_to_id()
            if res:
                return res
        except Exception:
            pass
    return {c["name"]: c["id"] for c in DEFAULT_CATEGORIES.values()}


@lru_cache(maxsize=1)
def get_subcategories_safe() -> List[Dict]:
    """Lazily fetch subcategory rows from DB, falling back to empty list offline."""
    queries_mod = _load_queries_module()
    if queries_mod is not None:
        try:
            return queries_mod.get_subcategories()
        except Exception:
            pass
    return []


@lru_cache(maxsize=1)
def get_subcategories_by_category_safe() -> Dict[str, List[str]]:
    """Lazily map main_category -> list of subcategory names with offline fallback."""
    queries_mod = _load_queries_module()
    if queries_mod is not None:
        try:
            res = queries_mod.get_subcategories_by_category()
            if res:
                return res
        except Exception:
            pass
    return {k: list(v) for k, v in DEFAULT_SUBCATEGORIES_BY_CATEGORY.items()}


# Offline-safe module constants (no DB connection triggered at import time)
CATEGORIES = {k: dict(v) for k, v in DEFAULT_CATEGORIES.items()}
CATEGORY_ID_TO_NAME = {c["id"]: c["name"] for c in DEFAULT_CATEGORIES.values()}
CATEGORY_NAME_TO_ID = {c["name"]: c["id"] for c in DEFAULT_CATEGORIES.values()}
SUBCATEGORIES: List[Dict] = []
SUBCATEGORIES_BY_CATEGORY = {k: list(v) for k, v in DEFAULT_SUBCATEGORIES_BY_CATEGORY.items()}


def _target(category_id: int, urls: list) -> dict:
    """Build a scraper category target without requiring DB access at import time."""
    return {
        "category_id": category_id,
        "category_name": CATEGORY_ID_TO_NAME.get(category_id, ""),
        "urls": urls,
    }


def resolve_targets(targets: List[Dict], category_ids: Optional[List[int]] = None) -> List[Dict]:
    """Filter scraper targets by category_ids and refresh names lazily from DB if available."""
    id_to_name = get_category_id_to_name_safe()
    selected = targets if not category_ids else [c for c in targets if c["category_id"] in category_ids]
    return [
        {
            "category_id": c["category_id"],
            "category_name": id_to_name.get(c["category_id"], c["category_name"]),
            "urls": list(c["urls"]),
        }
        for c in selected
    ]


# --------------------------------------------------------------------------- #
# Electroplanet Category Scrape Targets
# --------------------------------------------------------------------------- #
CATEGORIES_CONFIG_ELECTROPLANET = [
    _target(1, [
        "https://www.electroplanet.ma/smartphone-tablette-gps/smartphone/telephone-android",
        "https://www.electroplanet.ma/smartphone-tablette-gps/smartphone/iphone",
    ]),
    _target(2, [
        "https://www.electroplanet.ma/informatique/ordinateur-portable/hybride-2-en-1",
        "https://www.electroplanet.ma/informatique/ordinateur-portable/macbook",
        "https://www.electroplanet.ma/informatique/ordinateur-portable/notebook",
        "https://www.electroplanet.ma/informatique/ordinateur-portable/pc-gamer",
        "https://www.electroplanet.ma/informatique/ordinateur-portable/ultrabook"
    ]),
    _target(6, ["https://www.electroplanet.ma/informatique/ordinateur-bureau/ecran-pour-pc"]),
    _target(7, ["https://www.electroplanet.ma/tv-photo-video/televiseur/tous-les-televiseur"]),
    _target(8, [
        "https://www.electroplanet.ma/smartphone-tablette-gps/tablettes/ipad",
        "https://www.electroplanet.ma/smartphone-tablette-gps/tablettes/tablettes-android",
    ]),
    _target(9, [
        "https://www.electroplanet.ma/informatique/imprimantes-et-scanner/imprimante-jet-d-encre",
        "https://www.electroplanet.ma/informatique/imprimantes-et-scanner/imprimante-laser"
    ]),
]


# --------------------------------------------------------------------------- #
# Jumia Morocco Category Scrape Targets
# --------------------------------------------------------------------------- #
CATEGORIES_CONFIG_JUMIA = [
    _target(1, ["https://www.jumia.ma/smartphones/"]),
    _target(2, ["https://www.jumia.ma/pc-portables/"]),
    _target(3, ["https://www.jumia.ma/ordinateurs-pc/"]),
    _target(5, ["https://www.jumia.ma/jeux-videos-consoles/"]),
    _target(6, ["https://www.jumia.ma/ecrans-d-ordinateurs/"]),
    _target(7, ["https://www.jumia.ma/tvs/"]),
    _target(8, ["https://www.jumia.ma/tablettes-tactiles/"]),
    _target(10, ["https://www.jumia.ma/peripheriques-logiciels-accessoires/"]),
]

# --------------------------------------------------------------------------- #
# Marjane Mall Category Scrape Targets
# --------------------------------------------------------------------------- #
CATEGORIES_CONFIG_MARJAN_MALL = [
    _target(1, [
        "https://www.marjanemall.ma/telephone-objets-connectes/smartphone-telephone/smartphone#listing"
    ]),
    _target(2, [
        "https://www.marjanemall.ma/informatique-gaming/ordinateur/ordinateur-portable#listing"
    ]),
    _target(4, [
        "https://www.marjanemall.ma/informatique-gaming/accessoires-peripheriques#listing"
    ]),
    _target(5, [
        "https://www.marjanemall.ma/informatique-gaming/gaming#listing"
    ]),
    _target(7, [
        "https://www.marjanemall.ma/tv-son-photo/tv-home-cinema/televiseur#listing"
    ]),
    _target(9, [
        "https://www.marjanemall.ma/informatique-gaming/imprimante-scanner/imprimante-scanner?price.MAD.default=1190%3A&sortBy=magento2_prod_fr_products_price_default_asc"
    ]),
]

# --------------------------------------------------------------------------- #
# Next Level PC Category Scrape Targets
# --------------------------------------------------------------------------- #
CATEGORIES_CONFIG_NEXT_LEVEL_PC = [
    _target(2, ["https://nextlevelpc.ma/237-pc-portables"]),
    _target(3, ["https://nextlevelpc.ma/735-pc-gamer"]),
    _target(4, ["https://nextlevelpc.ma/143-composants"]),
    _target(5, [
        "https://nextlevelpc.ma/366-chaise-gamer",
        "https://nextlevelpc.ma/481-console-et-jeux",
    ]),
    _target(6, ["https://nextlevelpc.ma/189-ecran-pc"]),
    _target(7, ["https://nextlevelpc.ma/687-televiseur"]),
    _target(8, ["https://nextlevelpc.ma/9530-tablette-android"]),
    _target(10, ["https://nextlevelpc.ma/148-peripherique-pc"]),
]

# --------------------------------------------------------------------------- #
# MicroMagma Category Scrape Targets
# --------------------------------------------------------------------------- #
CATEGORIES_CONFIG_MICROMAGMA = [
    _target(1, ["https://micromagma.ma/smartphones"]),
    _target(2, ["https://micromagma.ma/laptops"]),
    _target(9, [
        "https://micromagma.ma/imprimantes",
        "https://micromagma.ma/consommables-imprimantes",
    ]),
    _target(10, ["https://micromagma.ma/autres-accessoires"]),
    _target(5, ["https://micromagma.ma/consoles"]),
    _target(7, ["https://micromagma.ma/tv"]),
    _target(8, ["https://micromagma.ma/tablettes"]),
]

# --------------------------------------------------------------------------- #
# Setup Game Category Scrape Targets
# --------------------------------------------------------------------------- #
CATEGORIES_CONFIG_SETUP_GAME = [
    _target(2, ["https://setupgame.ma/categorie-produit/pc-portable/"]),
    _target(3, [
        "https://setupgame.ma/categorie-produit/pc-gamer-maroc/",
        "https://setupgame.ma/categorie-produit/setup-gamer-complet/",
    ]),
    _target(4, ["https://setupgame.ma/categorie-produit/composants-gaming/"]),
    _target(5, [
        "https://setupgame.ma/categorie-produit/chaises-bureau-gaming/",
        "https://setupgame.ma/categorie-produit/peripheriques-pc/manettes-simulation/",
    ]),
    _target(6, [
        "https://setupgame.ma/categorie-produit/peripheriques-pc/ecrans-supports/moniteurs-pc/"
    ]),
    _target(10, ["https://setupgame.ma/categorie-produit/peripheriques-pc/"]),
]
