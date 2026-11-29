r"""
Scrape every retailer -> clean with product_parser -> enrich with product_enricher -> persist incrementally -> process promotions.

Command line (run from the project root):
    python -m src.main                                   # all 6 retailers (parallel)
    python -m src.main --workers 1                       # sequential mode
    python -m src.main --retailers jumia next_level_pc   # only these retailers
    python -m src.main --categories 1 2                  # only category ids 1 and 2
    python -m src.main --max-pages 2                     # quick test (2 pages / scrolls per URL)
    python -m src.main --headed                          # watch the browsers
    python -m src.main --bundled                         # Playwright's Chromium instead of Chrome
    python -m src.main --output dataframe                # keep combined result in memory + checkpoints
    python -m src.main --output csv                      # also write combined data/products.csv
    python -m src.main --retailers jumia --output csv --csv-path jumia.csv
"""
import argparse
import sys
from pathlib import Path
from typing import List, Optional

import pandas as pd
from loguru import logger

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import USE_CHROME_CHANNEL  # noqa: E402
from src.services.pipeline_service import (  # noqa: E402
    DEFAULT_WORKERS,
    PIPELINE,
    RETAILER_KEYS,
    _on_sigint,
    _persist_checkpoint_csv,
    _persist_to_db,
    _run_retailer_worker,
    _stop,
    build_scraper,
    clean_products,
    run_daily_promotions,
    run_pipeline,
    save_csv,
)


def _run_daily_promotions() -> None:
    """Wrapper invoking shared daily promotion service."""
    run_daily_promotions()


def print_summary(df: pd.DataFrame) -> None:
    """Print per-retailer scrape/clean counts and totals to stdout."""
    rows = df.attrs.get("summary", [])
    header = f"{'retailer':<16}{'scraped':>9}{'clean':>9}{'dropped':>9}  status"
    lines = [header, "-" * len(header)]
    for r in rows:
        lines.append(f"{r['retailer']:<16}{r['scraped']:>9}{r['clean']:>9}{r['dropped']:>9}  {r['status']}")
    lines.append("-" * len(header))
    lines.append(
        f"{'TOTAL':<16}{sum(r['scraped'] for r in rows):>9}{sum(r['clean'] for r in rows):>9}"
        f"{sum(r['dropped'] for r in rows):>9}  {df.attrs.get('seconds', 0) / 60:.1f} min"
    )
    print("\n" + "\n".join(lines))
    print(f"\nFinal DataFrame: {df.shape[0]} rows x {df.shape[1]} columns")


def main(argv: Optional[List[str]] = None) -> pd.DataFrame:
    """CLI entrypoint for scraping, cleaning, persisting snapshots, and processing promotions."""
    parser = argparse.ArgumentParser(description="Scrape all retailers and clean the data")
    parser.add_argument("--retailers", nargs="*", choices=RETAILER_KEYS, help="retailers to run (default: all)")
    parser.add_argument("--categories", type=int, nargs="*", help="category_ids to scrape (default: all)")
    parser.add_argument("--max-pages", type=int, default=0, help="max pages (or scrolls) per URL, 0 = all")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="parallel retailer workers (1 = sequential)")
    parser.add_argument("--headed", action="store_true", help="show the browser windows")
    browser_group = parser.add_mutually_exclusive_group()
    browser_group.add_argument("--chrome", action="store_true", help="use local Google Chrome instead of Playwright's Chromium")
    browser_group.add_argument("--bundled", action="store_true", help="use Playwright's Chromium (default)")
    parser.add_argument(
        "--output", choices=["dataframe", "csv"], default="dataframe",
        help="dataframe (default): keep in memory + checkpoints | csv: also save combined CSV file",
    )
    parser.add_argument(
        "--csv-path", default="data/products.csv",
        help="where to write the CSV when --output csv (default: data/products.csv)",
    )
    parser.add_argument(
        "--checkpoint-dir", default="data/checkpoints",
        help="directory for per-retailer incremental clean CSV checkpoints",
    )
    parser.add_argument("--no-checkpoints", action="store_true", help="disable per-retailer CSV checkpoints")
    parser.add_argument("--no-db", action="store_true", help="skip saving scraped data to PostgreSQL")
    args = parser.parse_args(argv)

    ckpt_dir = None if args.no_checkpoints else (PROJECT_ROOT / args.checkpoint_dir)
    use_chrome = True if args.chrome else (False if args.bundled else USE_CHROME_CHANNEL)

    df = run_pipeline(
        retailers=args.retailers,
        category_ids=args.categories,
        max_pages=args.max_pages or None,
        headless=not args.headed,
        use_chrome_channel=use_chrome,
        max_workers=args.workers,
        checkpoint_dir=ckpt_dir,
        save_db=not args.no_db,
    )
    print_summary(df)

    # Write combined CSV backup BEFORE any final actions so a DB outage never blocks CSV export
    if args.output == "csv":
        save_csv(df, args.csv_path)

    if not args.no_db:
        try:
            _run_daily_promotions()
        except Exception as promo_err:
            logger.exception(f"Daily promotion processing failed: {promo_err}")

    return df


if __name__ == "__main__":
    df = main()
