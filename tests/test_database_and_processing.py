import json
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from tests.conftest import import_data_preparation_offline


def _import_db_and_promo_offline():
    with patch("sqlalchemy.Table", return_value=MagicMock()), patch("sqlalchemy.create_engine", return_value=MagicMock()):
        import src.database.database_pipeline as db_pipe
        import src.database.queries as queries
        import src.processing.promotion_detection as promo
    return db_pipe, queries, promo


def test_save_products_handles_float_int_spec_equivalence(monkeypatch):
    db_pipe, _, _ = _import_db_and_promo_offline()

    # Simulate DB returning int 15 in JSONB while DataFrame row has float 15.0
    def fake_bulk(connection, products):
        return [{
            "id": 101,
            "category_id": 68,
            "brand": "MSI",
            "model": "Modern 15",
            "specifications": {"screen_size_inch": 15, "ram_gb": 16},
        }]

    monkeypatch.setattr(db_pipe, "get_or_create_products_bulk", fake_bulk)

    df = pd.DataFrame([{
        "category_id": 68,
        "brand": "MSI",
        "model": "Modern 15",
        "specifications": {"screen_size_inch": 15.0, "ram_gb": 16.0},
    }])

    out = db_pipe.save_products(MagicMock(), df)
    assert list(out["product_id"]) == [101]


def test_promotion_detection_rules_and_idempotency_guard(monkeypatch):
    _, _, promo = _import_db_and_promo_offline()

    obs = pd.DataFrame([
        {"retailer_product_id": 1, "current_scraped_at": pd.Timestamp("2026-11-01"), "promotion_status": "NO_PROMOTION", "price_change_type": "FIRST_OBSERVATION"},
        {"retailer_product_id": 1, "current_scraped_at": pd.Timestamp("2026-11-02"), "promotion_status": "ADVERTISED_PROMOTION", "price_change_type": "PRICE_DECREASE"},
        {"retailer_product_id": 1, "current_scraped_at": pd.Timestamp("2026-11-03"), "promotion_status": "NO_PROMOTION", "price_change_type": "UNCHANGED"},
    ])
    periods = promo.build_promotion_periods(obs)
    assert len(periods) == 1
    assert periods.iloc[0]["promotion_type"] == "ADVERTISED_PROMOTION"
    assert bool(periods.iloc[0]["is_active"]) is False

    # Verify initialize_promotions raises RuntimeError if promotions table is already populated
    mock_conn = MagicMock()
    mock_conn.execute.return_value.scalar.return_value = True
    mock_ctx = MagicMock()
    mock_ctx.__enter__.return_value = mock_conn
    mock_ctx.__exit__.return_value = False
    monkeypatch.setattr(promo.engine, "begin", lambda: mock_ctx)

    with pytest.raises(RuntimeError, match="promotions is not empty"):
        promo.initialize_promotions()


def test_connection_sets_connect_timeout(monkeypatch):
    import importlib

    mock_create = MagicMock(return_value=MagicMock())
    monkeypatch.setattr("sqlalchemy.create_engine", mock_create)

    import src.database.connection as conn_mod
    importlib.reload(conn_mod)

    mock_create.assert_called_once()
    _, kwargs = mock_create.call_args
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["connect_args"]["sslmode"] == "require"
    assert kwargs["connect_args"]["connect_timeout"] == 10


def test_retailer_cache_size_and_clear_taxonomy_caches():
    _, queries, _ = _import_db_and_promo_offline()

    assert queries.get_retailer_by_id.cache_info().maxsize == 16
    queries.clear_taxonomy_caches()
    assert queries.get_retailer_by_id.cache_info().currsize == 0
    assert queries.get_categories.cache_info().currsize == 0
    assert queries.get_subcategories.cache_info().currsize == 0


def test_are_promotions_initialized_query():
    _, queries, _ = _import_db_and_promo_offline()

    mock_conn = MagicMock()
    mock_conn.execute.return_value.scalar.return_value = False
    assert queries.are_promotions_initialized(mock_conn) is False

    sql_text = str(mock_conn.execute.call_args[0][0])
    assert "EXISTS" in sql_text
    assert "FROM promotions" in sql_text
    assert "AS promotions_initialized" in sql_text

    mock_conn.execute.return_value.scalar.return_value = True
    assert queries.are_promotions_initialized(mock_conn) is True

