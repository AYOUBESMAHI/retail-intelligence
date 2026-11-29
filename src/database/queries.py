from functools import lru_cache
from typing import Dict, List, Optional, Tuple
from sqlalchemy import text, MetaData, Table
from sqlalchemy.dialects.postgresql import insert
from src.database.connection import engine
from src.utils import normalize_spec
import json
import pandas as pd

metadata = MetaData()

products_table = Table(
    "products",
    metadata,
    autoload_with=engine
)

retailer_products_table = Table(
    "retailer_products",
    metadata,
    autoload_with=engine
)

price_snapshots_table = Table(
    "price_snapshots",
    metadata,
    autoload_with=engine
)

@lru_cache(maxsize=16)
def get_retailer_by_id(id):
    query=text("""
     SELECT retailers.id,country_id,retailer_name,website_url,is_active,currency
    FROM retailers 
    JOIN countries ON countries.id=retailers.country_id
    WHERE country_id=1 AND retailers.id=:id;
    """)
    with engine.connect() as connection:
        result=connection.execute(query,{"id":id})
        row = result.fetchone()
        return dict(row._mapping) if row else None


@lru_cache(maxsize=1)
def get_categories() -> List[Dict]:
    """Retrieve all top-level main categories from the database."""
    query=text("""
     SELECT id,category_name
    FROM categories  
    WHERE parent_category_id IS NULL;
    """)
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]


@lru_cache(maxsize=1)
def get_subcategories() -> List[Dict]:
    """Retrieve all subcategories with their parent category details from the database."""
    query=text("""
    SELECT
    parent.id AS main_category_id,
    parent.category_name AS main_category,
    child.id AS subcategory_id,
    child.category_name AS subcategory
    FROM categories child
    JOIN categories parent
    ON child.parent_category_id = parent.id
    ORDER BY parent.id, child.category_name;
    """)
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]

@lru_cache(maxsize=1)
def get_subcategory_name_to_id() -> Dict[Tuple[str, str], int]:
    """Map (main category, subcategory) -> subcategory ID."""
    return {
        (row["main_category"], row["subcategory"]): row["subcategory_id"]
        for row in get_subcategories()
    }

@lru_cache(maxsize=1)
def get_category_id_to_name() -> Dict[int, str]:
    """Map category_id -> category_name from DB."""
    return {c["id"]: c["category_name"] for c in get_categories()}


@lru_cache(maxsize=1)
def get_category_name_to_id() -> Dict[str, int]:
    """Map category_name -> category_id from DB."""
    return {c["category_name"]: c["id"] for c in get_categories()}


@lru_cache(maxsize=1)
def get_subcategories_by_category() -> Dict[str, List[str]]:
    """Map main_category -> list of subcategory names from DB."""
    result: Dict[str, List[str]] = {}
    for row in get_subcategories():
        main = row["main_category"]
        sub = row["subcategory"]
        result.setdefault(main, []).append(sub)
    return result


def clear_taxonomy_caches() -> None:
    """Clear cached retailer, category, and subcategory lookups so DB changes take effect."""
    for fn in (
        get_retailer_by_id,
        get_categories,
        get_subcategories,
        get_subcategory_name_to_id,
        get_category_id_to_name,
        get_category_name_to_id,
        get_subcategories_by_category,
    ):
        fn.cache_clear()


def get_or_create_products_bulk(connection, products):
    if not products:
        return []

    unique_products = {}

    for product in products:
        product = {**product, "specifications": normalize_spec(product["specifications"])}

        identity = (
            product["category_id"],
            product["brand"],
            product["model"],
            json.dumps(product["specifications"], sort_keys=True)
        )

        unique_products[identity] = product

    products = [unique_products[k] for k in sorted(unique_products)]

    returned_products = []

    batch_size = 500

    for start in range(0, len(products), batch_size):
        batch = products[start:start + batch_size]

        query = insert(products_table).values(batch)

        query = query.on_conflict_do_update(
        index_elements=[
            "category_id",
            "brand",
            "model",
            "specifications"
        ],
        set_={"model": query.excluded.model}
         ).returning(
                products_table.c.id,
                products_table.c.category_id,
                products_table.c.brand,
                products_table.c.model,
                products_table.c.specifications
                )

        result = connection.execute(query)
        returned_products.extend(result.mappings().all())

    return returned_products


    
def get_or_create_retailer_products_bulk(connection, retailer_products):
    if not retailer_products:
        return []

    unique_products = {}

    for product in retailer_products:
        identity = (
        product["retailer_id"],
        product["product_url"]
        )

        if identity not in unique_products:
            unique_products[identity] = product

        elif unique_products[identity]["product_id"] != product["product_id"]:
            raise ValueError(
                f"Conflicting product mapping for retailer "
            f"{product['retailer_id']} and URL {product['product_url']}"
          )

    retailer_products = list(unique_products.values())

    returned_products = []
    batch_size = 500

    for start in range(0, len(retailer_products), batch_size):
        batch = retailer_products[start:start + batch_size]

        query = insert(retailer_products_table).values(batch)

        query = query.on_conflict_do_update(
            index_elements=["retailer_id", "product_url"],
            set_={
                "product_id": query.excluded.product_id,
                "retailer_sku": query.excluded.retailer_sku
            }
        ).returning(
            retailer_products_table.c.id,
            retailer_products_table.c.retailer_id,
            retailer_products_table.c.product_id,
            retailer_products_table.c.product_url
        )

        result = connection.execute(query)
        returned_products.extend(result.mappings().all())

    return returned_products



def insert_price_snapshots_bulk(connection, snapshots):
    if not snapshots:
        return []

    inserted_snapshots = []
    batch_size = 500

    for start in range(0, len(snapshots), batch_size):
        batch = snapshots[start:start + batch_size]

        query = insert(price_snapshots_table).on_conflict_do_nothing(
            index_elements=["retailer_product_id", "scraped_at"]
        ).returning(price_snapshots_table.c.id)

        result = connection.execute(query, batch)

        inserted_snapshots.extend(result.scalars().all())

    return inserted_snapshots



def get_active_promotion(connection, retailer_product_id):
    query = text("""
        SELECT
            id,
            retailer_product_id,
            promotion_type
        FROM promotions
        WHERE retailer_product_id = :retailer_product_id
          AND is_active = TRUE
    """)

    result = connection.execute(
        query,
        {"retailer_product_id": retailer_product_id}
    )

    return result.mappings().first()


def update_promotion(connection, promotion_id, end_date, new_status: bool):
    query = text("""
        UPDATE promotions
        SET
            is_active = :new_status,
            end_date = :end_date
        WHERE id = :promotion_id
          AND is_active = TRUE
    """)

    result = connection.execute(
        query,
        {
            "promotion_id": promotion_id,
            "end_date": end_date,
            "new_status": new_status
        }
    )

    return result.rowcount



def insert_promotion(connection, retailer_product_id, promotion_type, start_date):
    query = text("""
        INSERT INTO promotions (
            retailer_product_id,
            promotion_type,
            start_date,
            is_active
        )
        VALUES (
            :retailer_product_id,
            :promotion_type,
            :start_date,
            TRUE
        )
        RETURNING id
    """)

    result = connection.execute(
        query,
        {
            "retailer_product_id": retailer_product_id,
            "promotion_type": promotion_type,
            "start_date": start_date
        }
    )

    return result.scalar_one()




def get_price_analysis(connection):
    query = text("""
        WITH daily_snapshots AS (
    SELECT
        ps.id,
        ps.retailer_product_id,
        rp.retailer_id,
        r.retailer_name,
        rp.product_id,
        p.brand,
        p.model,
        ps.current_price,
        ps.regular_price,
        ps.availability,
        ps.promo_badge,
        ps.scraped_at,

        ROW_NUMBER() OVER (
            PARTITION BY
                ps.retailer_product_id,
                DATE(ps.scraped_at)
            ORDER BY ps.scraped_at DESC, ps.id DESC
        ) AS rn

    FROM price_snapshots ps

    JOIN retailer_products rp
        ON rp.id = ps.retailer_product_id

    JOIN products p
        ON p.id = rp.product_id

    JOIN retailers r
        ON r.id = rp.retailer_id
),

daily_prices AS (
    SELECT *
    FROM daily_snapshots
    WHERE rn = 1
),

price_comparison AS (
    SELECT
        *,
        LAG(current_price) OVER (
            PARTITION BY retailer_product_id
            ORDER BY scraped_at
        ) AS previous_price,

        LAG(scraped_at) OVER (
            PARTITION BY retailer_product_id
            ORDER BY scraped_at
        ) AS previous_scraped_at

    FROM daily_prices
)

SELECT
    id AS snapshot_id,
    retailer_product_id,
    retailer_id,
    retailer_name,
    product_id,
    brand,
    model,

    previous_scraped_at,
    scraped_at AS current_scraped_at,

    previous_price,
    current_price,

    current_price - previous_price AS price_change,

    ROUND(
        (
            (current_price - previous_price)
            / NULLIF(previous_price, 0)
        ) * 100,
        2
    ) AS price_change_percentage,

    CASE
        WHEN previous_price IS NULL THEN 'FIRST_OBSERVATION'
        WHEN current_price > previous_price THEN 'PRICE_INCREASE'
        WHEN current_price < previous_price THEN 'PRICE_DECREASE'
        ELSE 'UNCHANGED'
    END AS price_change_type,

    regular_price,
    availability,
    promo_badge,
    CASE
    WHEN promo_badge IS NOT NULL AND TRIM(promo_badge) <> ''
        THEN 'ADVERTISED_PROMOTION'
    WHEN current_price IS NULL OR regular_price IS NULL
        THEN 'UNKNOWN'
    WHEN current_price < regular_price
        THEN 'UNADVERTISED_DISCOUNT'
    WHEN current_price = regular_price
        THEN 'NO_PROMOTION'
    ELSE 'PRICE_ABOVE_REGULAR'
END AS promotion_status

FROM price_comparison

ORDER BY retailer_name, brand, model, scraped_at; 
    """)

    result = connection.execute(query)

    return pd.DataFrame(result.mappings().all())

def get_all_active_promotions(connection):
    query = text("""
        SELECT
            id,
            retailer_product_id,
            promotion_type
        FROM promotions
        WHERE is_active = TRUE
    """)

    result = connection.execute(query)

    return {
        row["retailer_product_id"]: dict(row)
        for row in result.mappings().all()
    }

def get_unprocessed_snapshots(connection):
    query = text("""
        WITH daily_snapshots AS (
            SELECT
                ps.id,
                ps.retailer_product_id,
                ps.current_price,
                ps.regular_price,
                ps.availability,
                ps.promo_badge,
                ps.scraped_at,
                DATE(ps.scraped_at) AS scrape_day,
                ps.promotion_processed,
                ROW_NUMBER() OVER (
                    PARTITION BY
                        ps.retailer_product_id,
                        DATE(ps.scraped_at)
                    ORDER BY ps.scraped_at DESC, ps.id DESC
                ) AS rn
            FROM price_snapshots ps
        ),

        daily_prices AS (
            SELECT *
            FROM daily_snapshots
            WHERE rn = 1
        ),

        price_comparison AS (
            SELECT
                *,
                LAG(current_price) OVER (
                    PARTITION BY retailer_product_id
                    ORDER BY scraped_at
                ) AS previous_price
            FROM daily_prices
        )

        SELECT
            *,
            CASE
                WHEN previous_price IS NULL THEN 'FIRST_OBSERVATION'
                WHEN current_price > previous_price THEN 'PRICE_INCREASE'
                WHEN current_price < previous_price THEN 'PRICE_DECREASE'
                ELSE 'UNCHANGED'
            END AS price_change_type,

            CASE
                WHEN promo_badge IS NOT NULL
                     AND TRIM(promo_badge) <> ''
                    THEN 'ADVERTISED_PROMOTION'
                WHEN current_price IS NULL OR regular_price IS NULL
                    THEN 'UNKNOWN'
                WHEN current_price < regular_price
                    THEN 'UNADVERTISED_DISCOUNT'
                WHEN current_price = regular_price
                    THEN 'NO_PROMOTION'
                ELSE 'PRICE_ABOVE_REGULAR'
            END AS promotion_status

        FROM price_comparison
        WHERE rn = 1
          AND promotion_processed = FALSE
        ORDER BY retailer_product_id, scraped_at;
    """)

    result = connection.execute(query)

    return pd.DataFrame(result.mappings().all())


def mark_daily_snapshots_processed_bulk(connection, retailer_product_ids, days):
    if not retailer_product_ids:
        return 0

    query = text("""
        UPDATE price_snapshots ps
        SET promotion_processed = TRUE
        FROM (
            SELECT
                UNNEST(CAST(:rp_ids AS bigint[])) AS rp_id,
                UNNEST(CAST(:days AS date[])) AS day
        ) t
        WHERE ps.retailer_product_id = t.rp_id
          AND ps.scraped_at >= t.day
          AND ps.scraped_at <  t.day + 1
    """)

    return connection.execute(
        query,
        {"rp_ids": retailer_product_ids, "days": days}
    ).rowcount


def are_promotions_initialized(connection=None) -> bool:
    """Return True if the promotions table already contains at least one row."""
    query = text("""
        SELECT
            EXISTS (
                SELECT 1 FROM promotions
            ) AS promotions_initialized
    """)
    if connection is not None:
        return bool(connection.execute(query).scalar())
    with engine.connect() as conn:
        return bool(conn.execute(query).scalar())