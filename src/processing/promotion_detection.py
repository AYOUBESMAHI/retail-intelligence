import numpy as np
import pandas as pd
from sqlalchemy import MetaData, Table, text
from src.database.connection import engine
from src.database.queries import (
    are_promotions_initialized,
    get_all_active_promotions,
    insert_promotion,
    update_promotion,
    mark_daily_snapshots_processed_bulk,
    get_price_analysis,
    get_unprocessed_snapshots,
)

promotions_table = Table("promotions", MetaData(), autoload_with=engine)


def build_promotion_periods(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values(["retailer_product_id", "current_scraped_at"]).reset_index(drop=True)

    # Same rules as determine_promotion_type, vectorized
    df["promotion_type"] = np.select(
        [
            df["promotion_status"] == "ADVERTISED_PROMOTION",
            df["promotion_status"] == "UNADVERTISED_DISCOUNT",
            df["price_change_type"] == "PRICE_DECREASE",
        ],
        ["ADVERTISED_PROMOTION", "UNADVERTISED_DISCOUNT", "PRICE_DECREASE"],
        default="NONE",
    )

    # A new period starts whenever the type differs from the previous row
    # of the same retailer_product (first row of each group counts as a start)
    prev_type = df.groupby("retailer_product_id")["promotion_type"].shift()
    is_start = df["promotion_type"] != prev_type

    periods = df.loc[is_start, ["retailer_product_id", "promotion_type", "current_scraped_at"]].copy()
    periods = periods.rename(columns={"current_scraped_at": "start_date"})

    # A period ends where the next one begins (same product); the last one stays active
    periods["end_date"] = periods.groupby("retailer_product_id")["start_date"].shift(-1)
    periods["is_active"] = periods["end_date"].isna()

    # "NONE" periods only exist to close the previous promotion
    return periods[periods["promotion_type"] != "NONE"]


def initialize_promotions():
    with engine.begin() as connection:
        if are_promotions_initialized(connection):
            raise RuntimeError(
                "promotions is not empty. Run TRUNCATE promotions RESTART IDENTITY first."
            )

        df = get_price_analysis(connection)
        if df.empty:
            return

        periods = build_promotion_periods(df)

        records = (
            periods.astype(object)
            .where(periods.notna(), None)   # NaT -> None
            .to_dict("records")
        )
        for r in records:
            r["retailer_product_id"] = int(r["retailer_product_id"])

        batch_size = 5000
        for i in range(0, len(records), batch_size):
            connection.execute(promotions_table.insert(), records[i:i + batch_size])
        
        connection.execute(text(
            "UPDATE price_snapshots SET promotion_processed = TRUE"
        ))


    print(f"Historical promotion initialization completed: {len(df)} observations, "
          f"{len(records)} promotion periods inserted.")



def determine_promotion_type(row):
    status = row["promotion_status"]

    if status in ("ADVERTISED_PROMOTION", "UNADVERTISED_DISCOUNT"):
        return status
    if row["price_change_type"] == "PRICE_DECREASE":
        return "PRICE_DECREASE"
    return None



def process_promotion(connection, row, active_promotions):
    retailer_product_id = int(row["retailer_product_id"])
    observation_date = row["scraped_at"]

    new_type = determine_promotion_type(row)

    active_promotion = active_promotions.get(retailer_product_id)

    # No active promotion and no new event
    if active_promotion is None and new_type is None:
        return

    # Create a new promotion
    if active_promotion is None:
        promotion_id = insert_promotion(
            connection,
            retailer_product_id,
            new_type,
            observation_date
        )

        active_promotions[retailer_product_id] = {
            "id": promotion_id,
            "retailer_product_id": retailer_product_id,
            "promotion_type": new_type
        }
        return

    # Same promotion type: keep it active
    if active_promotion["promotion_type"] == new_type:
        return

    # Close the previous promotion
    update_promotion(
        connection,
        active_promotion["id"],
        observation_date,
        False
    )

    del active_promotions[retailer_product_id]

    # Create a new promotion if a new event exists
    if new_type is not None:
        promotion_id = insert_promotion(
            connection,
            retailer_product_id,
            new_type,
            observation_date
        )

        active_promotions[retailer_product_id] = {
            "id": promotion_id,
            "retailer_product_id": retailer_product_id,
            "promotion_type": new_type
        }


def process_promotions(connection, df):
    if df.empty:
        return

    active_promotions = get_all_active_promotions(connection)
    df = df.sort_values(by=["retailer_product_id", "scraped_at"])

    for _, row in df.iterrows():
        process_promotion(connection, row, active_promotions)

    mark_daily_snapshots_processed_bulk(
        connection,
        [int(x) for x in df["retailer_product_id"]],
        df["scrape_day"].tolist(),
    )




def process_daily_promotions():
    with engine.begin() as connection:
        df = get_unprocessed_snapshots(connection)

        if df.empty:
            print("No new observations to process.")
            return

        process_promotions(connection, df)

    print(f"Processed {len(df)} daily observations.")