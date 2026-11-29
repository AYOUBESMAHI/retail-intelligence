import json
from src.database.connection import engine   
from src.database.queries import get_or_create_products_bulk
from src.database.queries import get_or_create_retailer_products_bulk
from src.database.queries import insert_price_snapshots_bulk
from src.utils import normalize_spec
 

def save_products(connection, df):
    products = []

    for _, row in df.iterrows():
        products.append({
            "category_id": int(row["category_id"]),
            "brand": row["brand"],
            "model": row["model"],
            "specifications": row["specifications"],
            "product_name": f'{row["brand"]} {row["model"]}'
        })

    returned_products = get_or_create_products_bulk(connection, products)

    product_ids = {
        (
            product["category_id"],
            product["brand"],
            product["model"],
            json.dumps(normalize_spec(product["specifications"]), sort_keys=True)
        ): product["id"]
        for product in returned_products
    }

    df = df.copy()

    df["product_id"] = [
        product_ids[
            (
                int(row["category_id"]),
                row["brand"],
                row["model"],
                json.dumps(normalize_spec(row["specifications"]), sort_keys=True)
            )
        ]
        for _, row in df.iterrows()
    ]

    return df


def save_retailer_products(connection, df):
    retailer_products = []

    for _, row in df.iterrows():
        retailer_products.append({
            "retailer_id": int(row["retailer_id"]),
            "product_id": int(row["product_id"]),
            "product_url": row["product_url"],
            "retailer_sku": row["retailer_sku"]
        })

    returned_products = get_or_create_retailer_products_bulk(
        connection, retailer_products
    )

    retailer_product_ids = {
        (p["retailer_id"], p["product_url"]): p["id"]
        for p in returned_products
    }

    df = df.copy()

    df["retailer_product_id"] = [
        retailer_product_ids[(int(row["retailer_id"]), row["product_url"])]
        for _, row in df.iterrows()
    ]

    return df


def save_price_snapshots(connection, df):
    snapshots = []

    for _, row in df.iterrows():
        snapshots.append({
            "retailer_product_id": int(row["retailer_product_id"]),
            "regular_price": row["regular_price"],
            "current_price": row["current_price"],
            "discount_percentage": row["discount_percentage"],
            "currency": row["currency"],
            "availability": row["availability"], 
            "scraped_at": row["scraped_at"],
            "promo_badge": row["promo_badge"]
        })

    inserted_ids = insert_price_snapshots_bulk(connection, snapshots)

    df = df.copy()
    df.attrs["snapshots_inserted"] = len(inserted_ids)
    df.attrs["snapshots_skipped"] = len(snapshots) - len(inserted_ids)

    return df


def save_to_database(df):
    if df.empty:
        return df

    with engine.begin() as connection:
        df = save_products(connection, df)
        df = save_retailer_products(connection, df)
        df = save_price_snapshots(connection, df)

    return df