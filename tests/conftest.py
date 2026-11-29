import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Force offline DB URL for tests so .env / real PostgreSQL is never contacted
os.environ["DATABASE_URL"] = "postgresql://test:test@127.0.0.1:59999/retail_test"


SUBCATEGORY_MAP_FIXTURE = {
    ("Computer Accessories", "Bags & Cases"): 70,
    ("Computer Accessories", "Cables & Adapters"): 62,
    ("Computer Accessories", "Controllers"): 43,
    ("Computer Accessories", "External Storage & Memory Cards"): 76,
    ("Computer Accessories", "Headsets & Audio"): 56,
    ("Computer Accessories", "Keyboards"): 55,
    ("Computer Accessories", "Mice"): 15,
    ("Computer Accessories", "Mouse Pads"): 53,
    ("Computer Accessories", "Networking"): 23,
    ("Computer Accessories", "Other Accessories"): 73,
    ("Computer Accessories", "Speakers & Soundbars"): 29,
    ("Computer Accessories", "Stands & Mounts"): 74,
    ("Computer Accessories", "Video Games"): 69,
    ("Computer Accessories", "Webcams & Microphones"): 72,
    ("Computer Components", "Bags & Cases"): 21,
    ("Computer Components", "Cables & Adapters"): 22,
    ("Computer Components", "Cooling & Thermal Paste"): 47,
    ("Computer Components", "External Storage & Memory Cards"): 12,
    ("Computer Components", "Graphics Cards"): 45,
    ("Computer Components", "Headsets & Audio"): 33,
    ("Computer Components", "Internal Storage (SSDs & HDDs)"): 67,
    ("Computer Components", "Mice"): 75,
    ("Computer Components", "Motherboards"): 54,
    ("Computer Components", "Mouse Pads"): 32,
    ("Computer Components", "Networking"): 60,
    ("Computer Components", "Other Components"): 36,
    ("Computer Components", "Power Adapters & Chargers"): 59,
    ("Computer Components", "Power Supplies (PSUs)"): 48,
    ("Computer Components", "RAM (Memory)"): 28,
    ("Computer Components", "Stands & Mounts"): 17,
    ("Computer Components", "Video Games"): 20,
    ("Computer Components", "Webcams & Microphones"): 14,
    ("Desktop Computers", "Gaming Desktops"): 57,
    ("Desktop Computers", "Office Desktops"): 77,
    ("Gaming", "Cables & Adapters"): 58,
    ("Gaming", "Consoles"): 78,
    ("Gaming", "Controllers"): 19,
    ("Gaming", "Gaming Accessories"): 41,
    ("Gaming", "Gaming Chairs"): 40,
    ("Gaming", "Headsets & Audio"): 63,
    ("Gaming", "Keyboards"): 64,
    ("Gaming", "Mice"): 38,
    ("Gaming", "Mouse Pads"): 66,
    ("Gaming", "Power Adapters & Chargers"): 37,
    ("Gaming", "Speakers & Soundbars"): 35,
    ("Gaming", "Stands & Mounts"): 50,
    ("Gaming", "Video Games"): 49,
    ("Gaming", "Webcams & Microphones"): 51,
    ("Laptops", "Gaming Laptops"): 24,
    ("Laptops", "Standard Laptops"): 68,
    ("Laptops", "Ultrabooks & Business Laptops"): 18,
    ("Monitors", "Gaming Monitors"): 71,
    ("Monitors", "Office Monitors"): 26,
    ("Printers", "Consumables (Inks & Toners)"): 13,
    ("Printers", "Inkjet Printers"): 16,
    ("Printers", "Laser Printers"): 34,
    ("Printers", "Scanners"): 27,
    ("Printers", "Thermal Printers"): 61,
    ("Smartphones", "Android"): 30,
    ("Smartphones", "iOS"): 46,
    ("TVs", "OLED TVs"): 65,
    ("TVs", "QLED TVs"): 52,
    ("TVs", "Smart TVs"): 42,
    ("TVs", "Standard LED TVs"): 25,
    ("Tablets", "Android Tablets"): 31,
    ("Tablets", "E-Readers"): 44,
    ("Tablets", "iPads"): 39,
}


@pytest.fixture(autouse=True)
def block_live_db_calls(monkeypatch):
    """Ensure no test ever makes a real network connection to PostgreSQL."""
    fake_engine = MagicMock()
    fake_engine.connect.side_effect = ConnectionError("Offline test mode")
    if "src.database.connection" in sys.modules:
        conn_mod = sys.modules["src.database.connection"]
        monkeypatch.setattr(conn_mod, "engine", fake_engine)
    monkeypatch.setattr("sqlalchemy.create_engine", MagicMock(return_value=fake_engine))


@pytest.fixture
def mock_subcategory_map():
    return dict(SUBCATEGORY_MAP_FIXTURE)


def import_data_preparation_offline():
    """Import src.processing.data_preparation without touching a live database."""
    if "src.processing.data_preparation" in sys.modules:
        return sys.modules["src.processing.data_preparation"]
    with patch("sqlalchemy.Table", return_value=MagicMock()), patch("sqlalchemy.create_engine", return_value=MagicMock()):
        import src.processing.data_preparation as dp
    return dp
