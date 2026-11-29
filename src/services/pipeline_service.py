"""Shared pipeline, persistence, and promotion orchestration services."""

import concurrent.futures
import importlib
import inspect
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from loguru import logger

from src.config import USE_CHROME_CHANNEL

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# --------------------------------------------------------------------------- #
# Retailer registry (name -> scraper class)
# --------------------------------------------------------------------------- #
PIPELINE: List[Dict[str, str]] = [
    {"key": "electroplanet", "module": "src.collectors.electroplanet_scraper", "class": "ElectroplanetScraper"},
    {"key": "jumia", "module": "src.collectors.jumia_scraper", "class": "JumiaScraper"},
    {"key": "marjan_mall", "module": "src.collectors.marjan_mall_scraper", "class": "MarjaneMallScraper"},
    {"key": "micro_magma", "module": "src.collectors.micro_magma_scraper", "class": "MicroMagmaScraper"},
    {"key": "next_level_pc", "module": "src.collectors.next_level_pc_scraper", "class": "NextLevelPCScraper"},
    {"key": "setup_game", "module": "src.collectors.setup_game_scraper", "class": "SetupGameScraper"},
]
RETAILER_KEYS: List[str] = [entry["key"] for entry in PIPELINE]

DEFAULT_WORKERS = 3

# Ctrl+C: let the running scraper return what it has, then stop before the next retailer
_stop = {"requested": False}

# Active API job cancellation tracking
_active_lock = threading.Lock()
_active_cancel_events: set[threading.Event] = set()
_active_executors: set[concurrent.futures.ProcessPoolExecutor] = set()


class JobCancelledError(RuntimeError):
    """Raised when a running pipeline/API job is cancelled."""


def cancel_active_jobs() -> Dict[str, int]:
    """Signal all running scrape pipelines to stop and terminate active worker processes."""
    with _active_lock:
        events = list(_active_cancel_events)
        executors = list(_active_executors)

    for ev in events:
        ev.set()

    alive_procs = []
    terminated = 0
    for ex in executors:
        for proc in list(getattr(ex, "_processes", {}).values()):
            try:
                if proc.is_alive():
                    proc.terminate()
                    alive_procs.append(proc)
                    terminated += 1
            except Exception as exc:
                logger.warning(f"Failed to terminate worker process: {exc}")

    # Give processes a brief moment to exit SIGTERM cleanly, then force kill stragglers
    if alive_procs:
        deadline = time.monotonic() + 0.3
        for proc in alive_procs:
            remaining = max(0.0, deadline - time.monotonic())
            proc.join(timeout=remaining)
            if proc.is_alive():
                try:
                    proc.kill()
                    proc.join(timeout=0.2)
                except Exception as exc:
                    logger.warning(f"Failed to kill worker process: {exc}")

    for ex in executors:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            logger.warning(f"Failed to shutdown executor: {exc}")

    return {"signalled_events": len(events), "terminated_processes": terminated}


def _on_sigint(signum, frame):
    _stop["requested"] = True
    signal.default_int_handler(signum, frame)


def clean_products(df: pd.DataFrame) -> pd.DataFrame:
    """
    Run a DataFrame of scraped rows through the cleaning stages, in this order:
      1. product_parser.clean_dataframe     - clean product_name, detect brand / model,
                                              auto-correct categories, drop empty models
      2. product_enricher.enrich_dataframe  - drop junk rows, normalise brand / model,
                                              add subcategory and specifications
      3. data_preparation.prepare_dataframe - map (category_name, subcategory) -> category_id
    """
    from src.cleaning.product_enricher import enrich_dataframe
    from src.cleaning.product_parser import clean_dataframe
    from src.processing.data_preparation import prepare_dataframe

    if df.empty:
        return df
    parsed = clean_dataframe(df)
    if parsed.empty:
        return parsed
    cleaned = enrich_dataframe(parsed, already_parsed=True)
    if cleaned.empty:
        return cleaned
    return prepare_dataframe(cleaned)


def build_scraper(cls, headless: bool, use_chrome_channel: bool, max_pages: Optional[int]):
    """Create a scraper instance, passing only the options its constructor supports."""
    params = inspect.signature(cls.__init__).parameters
    kwargs = {"headless": headless, "use_chrome_channel": use_chrome_channel}
    if "max_pages_per_category" in params:
        kwargs["max_pages_per_category"] = max_pages or None
    elif "max_scrolls" in params:
        kwargs["max_scrolls"] = max_pages or None
    return cls(**{k: v for k, v in kwargs.items() if k in params})


def _persist_checkpoint_csv(df: pd.DataFrame, checkpoint_dir: Path, retailer_key: str) -> Path:
    """Write a per-retailer clean CSV checkpoint so completed work is never lost."""
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    out_path = checkpoint_dir / f"{retailer_key}_clean.csv"
    df.to_csv(out_path, index=False, encoding="utf-8-sig")
    logger.info(f"[{retailer_key}] Checkpoint CSV saved: {out_path} ({len(df)} rows)")
    return out_path


def _persist_to_db(df: pd.DataFrame, retailer_key: str) -> pd.DataFrame:
    """Lazily import save_to_database and persist one retailer's DataFrame."""
    from src.database.database_pipeline import save_to_database

    saved_df = save_to_database(df)
    inserted = saved_df.attrs.get("snapshots_inserted", len(saved_df))
    skipped = saved_df.attrs.get("snapshots_skipped", 0)
    logger.success(
        f"[{retailer_key}] Processed {len(saved_df)} rows: "
        f"{inserted} new snapshots, {skipped} duplicates skipped"
    )
    return saved_df


def _run_retailer_worker(
    entry: Dict[str, str],
    category_ids: Optional[List[int]],
    max_pages: Optional[int],
    headless: bool,
    use_chrome_channel: bool,
    checkpoint_dir: Optional[str] = None,
    save_db: bool = False,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[Dict[str, Any], pd.DataFrame]:
    """
    Execute scraping, cleaning, checkpointing, and optional DB persistence for one retailer.
    Top-level & picklable for ProcessPoolExecutor parallel execution (when cancel_event is None).
    """
    from src.collectors.base_scraper import ScraperCancelledError

    key = entry["key"]
    row: Dict[str, Any] = {"retailer": key, "scraped": 0, "clean": 0, "dropped": 0, "status": "ok"}
    clean_df = pd.DataFrame()
    logger.info(f"===== {key} =====")

    try:
        if cancel_event is not None and cancel_event.is_set():
            row["status"] = "cancelled"
            return row, clean_df

        module = importlib.import_module(entry["module"])
        scraper = build_scraper(getattr(module, entry["class"]), headless, use_chrome_channel, max_pages)
        if cancel_event is not None and hasattr(scraper, "_cancel_event"):
            scraper._cancel_event = cancel_event
        products = scraper.run(category_ids=category_ids or None)
        if cancel_event is not None and cancel_event.is_set():
            row["status"] = "cancelled"
            return row, pd.DataFrame()
        blocked_urls = getattr(scraper, "blocked_urls", [])
        if not products:
            if blocked_urls:
                row["status"] = f"FAILED: BlockedByAntiBotError ({len(blocked_urls)} URLs)"
                logger.error(f"[{key}] blocked by anti-bot verification on {len(blocked_urls)} URL(s)")
            else:
                row["status"] = "no products"
                logger.warning(f"[{key}] scraper returned no products")
            return row, clean_df

        raw_df = pd.DataFrame(products)
        row["scraped"] = len(raw_df)
        clean_df = clean_products(raw_df)
        row.update(clean=len(clean_df), dropped=len(raw_df) - len(clean_df))

        if clean_df.empty:
            row["status"] = "all rows dropped"
            logger.warning(f"[{key}] every row was dropped by the cleaning step")
            return row, clean_df

        logger.success(
            f"[{key}] {row['scraped']} raw -> {row['clean']} clean rows ({row['dropped']} dropped)"
        )

        # Save CSV checkpoint BEFORE DB persistence so DB failures cannot cause data loss
        if checkpoint_dir:
            _persist_checkpoint_csv(clean_df, Path(checkpoint_dir), key)

        if save_db:
            try:
                clean_df = _persist_to_db(clean_df, key)
            except Exception as db_err:
                logger.exception(f"[{key}] database save failed (CSV checkpoint preserved): {db_err}")
                row["status"] = f"ok (db failed: {type(db_err).__name__})"

        if blocked_urls and row["status"] == "ok":
            row["status"] = f"partial (blocked: {len(blocked_urls)} URLs)"
            logger.warning(f"[{key}] completed with {len(blocked_urls)} blocked URL(s)")

    except ScraperCancelledError:
        row["status"] = "cancelled"
        clean_df = pd.DataFrame()
        logger.warning(f"[{key}] cancelled")
    except KeyboardInterrupt:
        row["status"] = "interrupted"
        raise
    except Exception as e:
        logger.exception(f"[{key}] failed: {e}")
        row["status"] = f"FAILED: {type(e).__name__}"

    return row, clean_df


def run_pipeline(
    retailers: Optional[List[str]] = None,
    category_ids: Optional[List[int]] = None,
    max_pages: Optional[int] = None,
    headless: bool = True,
    use_chrome_channel: bool = USE_CHROME_CHANNEL,
    max_workers: int = DEFAULT_WORKERS,
    checkpoint_dir: Optional[Path] = None,
    save_db: bool = False,
    cancel_event: Optional[threading.Event] = None,
) -> pd.DataFrame:
    """
    Scrape the selected retailers (default: all) concurrently across separate processes,
    clean + enrich each retailer's rows, optionally persist checkpoints & DB per retailer,
    and return ONE combined DataFrame.

    The per-retailer summary is stored in df.attrs["summary"].
    """
    selected = [e for e in PIPELINE if not retailers or e["key"] in retailers]
    if not selected:
        df = pd.DataFrame()
        df.attrs["summary"] = []
        df.attrs["seconds"] = 0.0
        return df

    # signal.signal only works in the main thread; skip when called from FastAPI background threads
    if threading.current_thread() is threading.main_thread():
        _stop["requested"] = False
        signal.signal(signal.SIGINT, _on_sigint)

    ckpt_str = str(checkpoint_dir) if checkpoint_dir else None
    started = time.time()

    results_by_key: Dict[str, Tuple[Dict[str, Any], pd.DataFrame]] = {}
    worker_count = max(1, min(max_workers, len(selected)))

    if worker_count == 1:
        try:
            for entry in selected:
                key = entry["key"]
                if cancel_event is not None and cancel_event.is_set():
                    results_by_key[key] = (
                        {"retailer": key, "scraped": 0, "clean": 0, "dropped": 0, "status": "cancelled"},
                        pd.DataFrame(),
                    )
                    continue
                try:
                    row, clean_df = _run_retailer_worker(
                        entry,
                        category_ids,
                        max_pages,
                        headless,
                        use_chrome_channel,
                        ckpt_str,
                        save_db,
                        cancel_event=cancel_event,
                    )
                    results_by_key[key] = (row, clean_df)
                except KeyboardInterrupt:
                    results_by_key[key] = (
                        {"retailer": key, "scraped": 0, "clean": 0, "dropped": 0, "status": "interrupted"},
                        pd.DataFrame(),
                    )
                    break
                if _stop["requested"]:
                    logger.warning("Stopped by user - remaining retailers skipped.")
                    break
        except KeyboardInterrupt:
            logger.warning("Interrupted by user.")
    else:
        logger.info(f"Running {len(selected)} retailers in parallel with {worker_count} worker processes...")
        executor = concurrent.futures.ProcessPoolExecutor(max_workers=worker_count)
        with _active_lock:
            _active_executors.add(executor)
        try:
            future_to_entry = {
                executor.submit(
                    _run_retailer_worker,
                    entry,
                    category_ids,
                    max_pages,
                    headless,
                    use_chrome_channel,
                    ckpt_str,
                    save_db,
                ): entry
                for entry in selected
            }
            pending = set(future_to_entry.keys())
            try:
                while pending:
                    if cancel_event is not None and cancel_event.is_set():
                        for f in pending:
                            f.cancel()
                            entry = future_to_entry[f]
                            results_by_key.setdefault(
                                entry["key"],
                                ({"retailer": entry["key"], "scraped": 0, "clean": 0, "dropped": 0, "status": "cancelled"}, pd.DataFrame()),
                            )
                        break

                    done, pending = concurrent.futures.wait(
                        pending, timeout=0.5, return_when=concurrent.futures.FIRST_COMPLETED
                    )
                    for future in done:
                        entry = future_to_entry[future]
                        key = entry["key"]
                        try:
                            row, clean_df = future.result()
                        except Exception as e:
                            if cancel_event is not None and cancel_event.is_set():
                                row = {"retailer": key, "scraped": 0, "clean": 0, "dropped": 0, "status": "cancelled"}
                            else:
                                logger.exception(f"[{key}] worker process crashed: {e}")
                                row = {"retailer": key, "scraped": 0, "clean": 0, "dropped": 0, "status": f"FAILED: {type(e).__name__}"}
                            clean_df = pd.DataFrame()
                        results_by_key[key] = (row, clean_df)
            except KeyboardInterrupt:
                logger.warning("Interrupted by user - cancelling pending workers.")
                for f in future_to_entry:
                    f.cancel()
        finally:
            with _active_lock:
                _active_executors.discard(executor)
            is_cancelled = cancel_event is not None and cancel_event.is_set()
            executor.shutdown(wait=not is_cancelled, cancel_futures=True)

    # Preserve original PIPELINE ordering
    frames: List[pd.DataFrame] = []
    summary: List[Dict[str, Any]] = []
    for entry in selected:
        key = entry["key"]
        if key in results_by_key:
            row, clean_df = results_by_key[key]
            summary.append(row)
            if not clean_df.empty:
                frames.append(clean_df)

    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    df.attrs["summary"] = summary
    df.attrs["seconds"] = time.time() - started
    return df


def save_csv(df: pd.DataFrame, path: str) -> Optional[Path]:
    """Write the final DataFrame to a CSV file (utf-8-sig so Excel reads accents correctly)."""
    if df.empty:
        logger.warning("DataFrame is empty - no CSV written.")
        return None
    out = Path(path)
    if not out.is_absolute():
        out = PROJECT_ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False, encoding="utf-8-sig")
    logger.success(f"CSV saved: {out} ({len(df)} rows)")
    return out


def run_daily_promotions() -> Dict[str, Any]:
    """Lazily import and run daily promotion detection on unprocessed snapshots."""
    from src.processing.promotion_detection import process_daily_promotions

    logger.info("Processing daily promotions...")
    result = process_daily_promotions()
    if isinstance(result, dict):
        return result
    return {"action": "process_daily_promotions", "status": "completed"}


def run_initialize_promotions() -> Dict[str, Any]:
    """Lazily import and run historical promotion initialization."""
    from src.processing.promotion_detection import initialize_promotions

    logger.info("Initializing historical promotions...")
    result = initialize_promotions()
    if isinstance(result, dict):
        return result
    return {"action": "initialize_promotions", "status": "completed"}


def is_promotions_initialized() -> bool:
    """Lazily check whether the promotions table already has rows."""
    from src.database.queries import are_promotions_initialized

    return are_promotions_initialized()


def refresh_loaded_caches() -> None:
    """Clear in-memory taxonomy caches on already-loaded modules so DB updates take effect."""
    queries_mod = sys.modules.get("src.database.queries")
    if queries_mod is not None and hasattr(queries_mod, "clear_taxonomy_caches"):
        queries_mod.clear_taxonomy_caches()

    cfg_mod = sys.modules.get("src.config")
    if cfg_mod is not None:
        for fn_name in (
            "get_retailer_info",
            "get_categories_map",
            "get_category_id_to_name_safe",
            "get_category_name_to_id_safe",
            "get_subcategories_safe",
            "get_subcategories_by_category_safe",
        ):
            fn = getattr(cfg_mod, fn_name, None)
            if fn is not None and hasattr(fn, "cache_clear"):
                fn.cache_clear()


def run_scrape_job(
    retailers: Optional[List[str]] = None,
    category_ids: Optional[List[int]] = None,
    max_pages: Optional[int] = None,
    headless: bool = True,
    use_chrome_channel: bool = USE_CHROME_CHANNEL,
    max_workers: int = DEFAULT_WORKERS,
    checkpoint_dir: Optional[str] = None,
    save_csv_output: bool = False,
    csv_path: str = "data/products.csv",
    save_db: bool = True,
    process_promotions: bool = True,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Execute a complete scrape + clean + optional CSV/DB/promotion run and return a JSON summary."""
    refresh_loaded_caches()

    ev = cancel_event or threading.Event()
    with _active_lock:
        _active_cancel_events.add(ev)
    try:
        ckpt_path: Optional[Path] = None
        if checkpoint_dir:
            ckpt = Path(checkpoint_dir)
            ckpt_path = ckpt if ckpt.is_absolute() else (PROJECT_ROOT / ckpt)

        df = run_pipeline(
            retailers=retailers,
            category_ids=category_ids,
            max_pages=max_pages,
            headless=headless,
            use_chrome_channel=use_chrome_channel,
            max_workers=max_workers,
            checkpoint_dir=ckpt_path,
            save_db=save_db,
            cancel_event=ev,
        )

        if ev.is_set():
            summary = df.attrs.get("summary", [])
            return {
                "status": "cancelled",
                "failed_retailers": [],
                "total_scraped": sum(r["scraped"] for r in summary),
                "total_clean": sum(r["clean"] for r in summary),
                "total_dropped": sum(r["dropped"] for r in summary),
                "duration_seconds": round(float(df.attrs.get("seconds", 0.0)), 2),
                "retailers": summary,
                "csv_path": None,
                "promotions": None,
                "promotions_error": None,
            }

        written_csv: Optional[Path] = None
        if save_csv_output:
            written_csv = save_csv(df, csv_path)

        promo_result: Optional[Dict[str, Any]] = None
        promo_error: Optional[str] = None
        if save_db and process_promotions:
            try:
                if not is_promotions_initialized():
                    promo_result = run_initialize_promotions()
                else:
                    promo_result = run_daily_promotions()
            except Exception as exc:
                logger.exception(f"Promotion processing failed: {exc}")
                promo_error = str(exc)

        summary = df.attrs.get("summary", [])
        failed = [r["retailer"] for r in summary if r["status"] not in ("ok", "no products")]

        return {
            "status": "completed_with_errors" if (failed or promo_error) else "completed",
            "failed_retailers": failed,
            "total_scraped": sum(r["scraped"] for r in summary),
            "total_clean": sum(r["clean"] for r in summary),
            "total_dropped": sum(r["dropped"] for r in summary),
            "duration_seconds": round(float(df.attrs.get("seconds", 0.0)), 2),
            "retailers": summary,
            "csv_path": str(written_csv) if written_csv else None,
            "promotions": promo_result,
            "promotions_error": promo_error,
        }
    finally:
        with _active_lock:
            _active_cancel_events.discard(ev)

