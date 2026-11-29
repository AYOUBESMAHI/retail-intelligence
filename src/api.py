"""
FastAPI service exposing asynchronous scraping and promotion processing jobs.

Note: Job history (`jobs`) and concurrency lock (`_run_lock`) live in process memory,
so run with a single worker (`uvicorn src.api:app --workers 1`).
"""

from datetime import datetime, timezone
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional
import uuid

from fastapi import BackgroundTasks, FastAPI, HTTPException
from loguru import logger
from pydantic import BaseModel, Field, field_validator

# Ensure both src and project root are in sys.path
_current_dir = Path(__file__).resolve().parent
_root_dir = _current_dir.parent
for d in (_current_dir, _root_dir):
    if str(d) not in sys.path:
        sys.path.insert(0, str(d))

from src.config import USE_CHROME_CHANNEL  # noqa: E402
from src.services.pipeline_service import (  # noqa: E402
    DEFAULT_WORKERS,
    RETAILER_KEYS,
    cancel_active_jobs,
    run_daily_promotions,
    run_initialize_promotions,
    run_scrape_job,
)

app = FastAPI(
    title="Retail Intelligence API",
    description="Asynchronous scraping, daily promotion detection, and historical promotion initialization API for Moroccan tech retailers.",
    version="1.0.0",
)

MAX_JOBS = 100
jobs: Dict[str, Dict[str, Any]] = {}  # job_id -> {"status": ..., "result": ..., "created_at": ...}
_jobs_lock = threading.Lock()
_run_lock = threading.Lock()


def _prune_jobs() -> None:
    """Keep all running jobs and trim oldest finished jobs when exceeding MAX_JOBS (caller holds _jobs_lock)."""
    if len(jobs) <= MAX_JOBS:
        return
    for jid in list(jobs.keys()):
        if len(jobs) <= MAX_JOBS:
            break
        if jobs[jid].get("status") != "running":
            del jobs[jid]


class ScrapeJobRequest(BaseModel):
    """Parameters for triggering an asynchronous multi-retailer scrape job."""

    retailers: Optional[List[str]] = Field(
        default=None,
        examples=[["jumia", "setup_game"]],
        description=f"Retailers to scrape (null = all). Supported: {', '.join(RETAILER_KEYS)}",
    )
    category_ids: Optional[List[int]] = Field(
        default=None,
        examples=[[1, 2]],
        description="Category IDs to scrape (null = all)",
    )
    max_pages: Optional[int] = Field(
        default=None,
        ge=1,
        examples=[2],
        description="Max pages (or scrolls) per category URL (null = all)",
    )
    headless: bool = Field(default=True, description="Run Playwright browsers in headless mode")
    use_chrome_channel: bool = Field(
        default=USE_CHROME_CHANNEL,
        description="Use local Chrome channel instead of Playwright's bundled Chromium",
    )
    max_workers: int = Field(
        default=DEFAULT_WORKERS,
        ge=1,
        le=6,
        description="Number of parallel retailer worker processes",
    )
    save_db: bool = Field(default=True, description="Persist scraped products and price snapshots to PostgreSQL")
    process_promotions: bool = Field(
        default=False,
        description="Run daily promotion detection after DB persistence (only applies when save_db is true)",
    )

    @field_validator("retailers")
    @classmethod
    def validate_retailers(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        if value is None:
            return value
        invalid = [r for r in value if r not in RETAILER_KEYS]
        if invalid:
            raise ValueError(f"Unsupported retailers: {invalid}. Supported: {RETAILER_KEYS}")
        return value


def _execute_job(job_id: str, fn: Callable[[], Any]) -> None:
    """Run a background task and record its completion result, cancellation, or error."""
    try:
        with _jobs_lock:
            if jobs[job_id].get("cancel_requested"):
                jobs[job_id]["status"] = "cancelled"
                jobs[job_id]["completed_at"] = datetime.now(timezone.utc).isoformat()
                return

        result = fn()
        with _jobs_lock:
            if jobs[job_id].get("cancel_requested") or (
                isinstance(result, dict) and result.get("status") == "cancelled"
            ):
                jobs[job_id]["status"] = "cancelled"
            elif isinstance(result, dict) and result.get("status") == "completed_with_errors":
                jobs[job_id]["status"] = "done_with_errors"
            else:
                jobs[job_id]["status"] = "done"
            jobs[job_id]["completed_at"] = datetime.now(timezone.utc).isoformat()
            jobs[job_id]["result"] = result
    except Exception as exc:
        with _jobs_lock:
            if jobs[job_id].get("cancel_requested"):
                logger.warning(f"Job {job_id} stopped after cancel request ({type(exc).__name__}: {exc})")
                jobs[job_id]["status"] = "cancelled"
                jobs[job_id]["completed_at"] = datetime.now(timezone.utc).isoformat()
            else:
                logger.exception(f"Job {job_id} failed")
                jobs[job_id]["status"] = "error"
                jobs[job_id]["completed_at"] = datetime.now(timezone.utc).isoformat()
                jobs[job_id]["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        _run_lock.release()


def _enqueue_job(
    background_tasks: BackgroundTasks,
    job_type: str,
    fn: Callable[[], Any],
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Create a job entry, schedule background execution, and return job metadata."""
    if not _run_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Another job is already running")
    try:
        job_id = str(uuid.uuid4())
        with _jobs_lock:
            jobs[job_id] = {
                "job_id": job_id,
                "type": job_type,
                "status": "running",
                "params": params or {},
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            _prune_jobs()
        background_tasks.add_task(_execute_job, job_id, fn)
    except Exception:
        _run_lock.release()
        raise
    return {
        "job_id": job_id,
        "type": job_type,
        "status": "running",
        "check_status_url": f"/jobs/{job_id}",
    }


@app.get("/", tags=["General"])
def root():
    """Return service metadata and supported retailers."""
    return {
        "service": "Retail Intelligence API",
        "status": "online",
        "version": "1.0.0",
        "docs_url": "/docs",
        "supported_retailers": RETAILER_KEYS,
    }


@app.get("/health", tags=["General"])
def health_check():
    """Report service health and currently running background jobs."""
    with _jobs_lock:
        active = sum(1 for j in jobs.values() if j.get("status") in ("running", "cancelling"))
    return {
        "status": "healthy",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "active_jobs": active,
    }


@app.post("/scrape", tags=["Scraping"], status_code=202)
def create_scrape_job(job: ScrapeJobRequest, background_tasks: BackgroundTasks):
    """Queue an asynchronous scrape + clean (+ optional DB/promotions) job without writing CSV files."""
    params = job.model_dump()
    return _enqueue_job(
        background_tasks,
        job_type="scrape",
        fn=lambda: run_scrape_job(**params, checkpoint_dir=None, save_csv_output=False),
        params=params,
    )


@app.post("/promotions/process-daily", tags=["Promotions"], status_code=202)
def trigger_daily_promotions(background_tasks: BackgroundTasks):
    """Queue an asynchronous daily promotion detection job on unprocessed snapshots."""
    return _enqueue_job(
        background_tasks,
        job_type="process_daily_promotions",
        fn=run_daily_promotions,
    )


@app.post("/promotions/initialize", tags=["Promotions"], status_code=202)
def trigger_initialize_promotions(background_tasks: BackgroundTasks):
    """Queue an asynchronous historical promotion backfill (requires empty promotions table)."""
    return _enqueue_job(
        background_tasks,
        job_type="initialize_promotions",
        fn=run_initialize_promotions,
    )


@app.post("/jobs/cancel", tags=["Jobs"])
def cancel_all_running_jobs():
    """Cancel all currently running jobs, terminate worker processes, and wait briefly for lock release."""
    now = datetime.now(timezone.utc).isoformat()
    with _jobs_lock:
        cancelled_ids = []
        for jid, job in jobs.items():
            if job.get("status") in ("running", "cancelling"):
                job["cancel_requested"] = True
                job["status"] = "cancelling"
                job["cancel_requested_at"] = now
                cancelled_ids.append(jid)

    if not cancelled_ids:
        return {
            "status": "no_running_jobs",
            "cancelled_job_ids": [],
            "count": 0,
            "signalled_events": 0,
            "terminated_processes": 0,
        }

    stats = cancel_active_jobs()

    # Wait briefly for cancelled worker loop to finish unwinding and release _run_lock
    deadline = time.monotonic() + 3.0
    while _run_lock.locked() and time.monotonic() < deadline:
        time.sleep(0.05)

    with _jobs_lock:
        still_cancelling = any(
            jobs.get(jid, {}).get("status") in ("running", "cancelling") for jid in cancelled_ids
        )

    return {
        "status": "cancelling" if still_cancelling else "cancelled",
        "cancelled_job_ids": cancelled_ids,
        "count": len(cancelled_ids),
        **stats,
    }


@app.get("/jobs", tags=["Jobs"])
def list_jobs():
    """List all tracked background jobs."""
    with _jobs_lock:
        return list(jobs.values())


@app.get("/jobs/{job_id}", tags=["Jobs"])
def get_job_status(job_id: str):
    """Retrieve current status, parameters, and result/error for one job."""
    with _jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job ID not found")
        return dict(job)

