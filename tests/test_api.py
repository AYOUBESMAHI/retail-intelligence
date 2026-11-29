import threading
from fastapi.testclient import TestClient
import pandas as pd
import pytest

import src.api as api_mod
import src.services.pipeline_service as service_mod


@pytest.fixture(autouse=True)
def clear_api_jobs():
    with api_mod._jobs_lock:
        api_mod.jobs.clear()
    if api_mod._run_lock.locked():
        api_mod._run_lock.release()
    yield
    with api_mod._jobs_lock:
        api_mod.jobs.clear()
    if api_mod._run_lock.locked():
        api_mod._run_lock.release()


def test_root_and_health_endpoints():
    client = TestClient(api_mod.app)

    root_res = client.get("/")
    assert root_res.status_code == 200
    root_data = root_res.json()
    assert root_data["status"] == "online"
    assert "jumia" in root_data["supported_retailers"]

    health_res = client.get("/health")
    assert health_res.status_code == 200
    assert health_res.json()["status"] == "healthy"
    assert health_res.json()["active_jobs"] == 0


def test_scrape_endpoint_queues_and_completes_job(monkeypatch):
    client = TestClient(api_mod.app)

    called_with = {}

    def fake_scrape_job(**kwargs):
        called_with.update(kwargs)
        return {
            "total_scraped": 12,
            "total_clean": 10,
            "total_dropped": 2,
            "duration_seconds": 1.25,
            "retailers": [{"retailer": "jumia", "scraped": 12, "clean": 10, "dropped": 2, "status": "ok"}],
            "csv_path": None,
            "promotions": {"action": "process_daily_promotions", "status": "completed"},
            "promotions_error": None,
        }

    monkeypatch.setattr(api_mod, "run_scrape_job", fake_scrape_job)

    res = client.post(
        "/scrape",
        json={
            "retailers": ["jumia"],
            "max_pages": 2,
            "max_workers": 1,
            "save_db": True,
            "checkpoint_dir": "../evil",
            "save_csv_output": True,
            "csv_path": "../evil.csv",
        },
    )
    assert res.status_code == 202
    payload = res.json()
    job_id = payload["job_id"]
    assert payload["type"] == "scrape"

    status_res = client.get(f"/jobs/{job_id}")
    assert status_res.status_code == 200
    job_data = status_res.json()
    assert job_data["status"] == "done"
    assert job_data["result"]["total_clean"] == 10
    assert called_with["retailers"] == ["jumia"]
    assert called_with["max_pages"] == 2
    # API never writes CSV files or accepts path overrides, and defaults to bundled Chromium
    assert called_with["checkpoint_dir"] is None
    assert called_with["save_csv_output"] is False
    assert called_with["use_chrome_channel"] is False

    # Unsupported retailer yields validation error 422
    bad_res = client.post("/scrape", json={"retailers": ["unknown_shop"]})
    assert bad_res.status_code == 422


def test_promotions_endpoints_and_error_handling(monkeypatch):
    client = TestClient(api_mod.app)

    monkeypatch.setattr(
        api_mod,
        "run_daily_promotions",
        lambda: {"action": "process_daily_promotions", "status": "completed"},
    )
    daily_res = client.post("/promotions/process-daily")
    assert daily_res.status_code == 202
    daily_job = client.get(f"/jobs/{daily_res.json()['job_id']}").json()
    assert daily_job["status"] == "done"
    assert daily_job["result"]["action"] == "process_daily_promotions"

    def fail_init():
        raise RuntimeError("promotions is not empty. Run TRUNCATE promotions RESTART IDENTITY first.")

    monkeypatch.setattr(api_mod, "run_initialize_promotions", fail_init)
    init_res = client.post("/promotions/initialize")
    assert init_res.status_code == 202
    init_job = client.get(f"/jobs/{init_res.json()['job_id']}").json()
    assert init_job["status"] == "error"
    assert init_job["error"].startswith("RuntimeError: promotions is not empty")
    assert not api_mod._run_lock.locked()

    # List jobs & 404 check
    assert len(client.get("/jobs").json()) == 2
    assert client.get("/jobs/nonexistent-id").status_code == 404


def test_overlapping_jobs_return_409_and_release_lock(monkeypatch):
    client = TestClient(api_mod.app)

    # Acquire _run_lock to simulate an active background job in flight
    assert api_mod._run_lock.acquire(blocking=False)
    try:
        for method_call in (
            lambda: client.post("/scrape", json={"retailers": ["jumia"]}),
            lambda: client.post("/promotions/process-daily"),
            lambda: client.post("/promotions/initialize"),
        ):
            res = method_call()
            assert res.status_code == 409
            assert res.json()["detail"] == "Another job is already running"
    finally:
        api_mod._run_lock.release()

    # After active job finishes / releases lock, new jobs succeed again
    monkeypatch.setattr(
        api_mod,
        "run_daily_promotions",
        lambda: {"action": "process_daily_promotions", "status": "completed"},
    )
    ok_res = client.post("/promotions/process-daily")
    assert ok_res.status_code == 202
    assert client.get(f"/jobs/{ok_res.json()['job_id']}").json()["status"] == "done"
    assert not api_mod._run_lock.locked()


def test_failed_job_logs_traceback(monkeypatch):
    client = TestClient(api_mod.app)
    logged_messages = []

    monkeypatch.setattr(api_mod.logger, "exception", lambda msg: logged_messages.append(msg))
    monkeypatch.setattr(
        api_mod,
        "run_daily_promotions",
        lambda: (_ for _ in ()).throw(ValueError("boom")),
    )

    res = client.post("/promotions/process-daily")
    assert res.status_code == 202
    job_id = res.json()["job_id"]
    job_data = client.get(f"/jobs/{job_id}").json()

    assert job_data["status"] == "error"
    assert job_data["error"] == "ValueError: boom"
    assert logged_messages == [f"Job {job_id} failed"]
    assert not api_mod._run_lock.locked()


def test_run_scrape_job_works_in_worker_thread_without_signal_error(tmp_path, monkeypatch):
    """Verify services.run_scrape_job runs cleanly off the main thread (as FastAPI BackgroundTasks does)."""
    sample = pd.DataFrame([{"brand": "Dell", "model": "XPS 13", "category_id": 18}])
    sample.attrs["summary"] = [{"retailer": "jumia", "scraped": 5, "clean": 4, "dropped": 1, "status": "ok"}]
    sample.attrs["seconds"] = 2.5

    monkeypatch.setattr(service_mod, "run_pipeline", lambda **kwargs: sample)
    monkeypatch.setattr(service_mod, "is_promotions_initialized", lambda: True)
    monkeypatch.setattr(
        service_mod,
        "run_daily_promotions",
        lambda: {"action": "process_daily_promotions", "status": "completed"},
    )

    csv_target = str(tmp_path / "api_out.csv")
    outcome = {}

    def worker():
        # Verify threading guard around signal.signal works in non-main threads
        outcome["result"] = service_mod.run_scrape_job(
            retailers=["jumia"],
            save_csv_output=True,
            csv_path=csv_target,
            save_db=True,
            process_promotions=True,
        )

    t = threading.Thread(target=worker)
    t.start()
    t.join()

    res = outcome["result"]
    assert res["total_scraped"] == 5
    assert res["total_clean"] == 4
    assert res["promotions"]["status"] == "completed"
    assert (tmp_path / "api_out.csv").exists()


def test_run_pipeline_in_background_thread_skips_signal_handler(monkeypatch):
    from types import SimpleNamespace

    class EmptyScraper:
        def __init__(self, **kwargs):
            pass

        def run(self, category_ids=None):
            return []

    monkeypatch.setattr(
        service_mod,
        "PIPELINE",
        [{"key": "dummy", "module": "fake.dummy", "class": "EmptyScraper"}],
    )
    orig_import = service_mod.importlib.import_module
    monkeypatch.setattr(
        service_mod.importlib,
        "import_module",
        lambda name, *a, **kw: SimpleNamespace(EmptyScraper=EmptyScraper) if name == "fake.dummy" else orig_import(name, *a, **kw),
    )

    out = {}

    def run_in_thread():
        out["df"] = service_mod.run_pipeline(retailers=["dummy"], max_workers=1)

    t = threading.Thread(target=run_in_thread)
    t.start()
    t.join()

    assert out["df"].empty
    assert out["df"].attrs["summary"][0]["status"] == "no products"


def test_jobs_store_is_pruned_at_max_jobs(monkeypatch):
    monkeypatch.setattr(api_mod, "MAX_JOBS", 3)
    monkeypatch.setattr(
        api_mod,
        "run_daily_promotions",
        lambda: {"action": "process_daily_promotions", "status": "completed"},
    )
    client = TestClient(api_mod.app)

    created_ids = []
    for _ in range(5):
        res = client.post("/promotions/process-daily")
        assert res.status_code == 202
        created_ids.append(res.json()["job_id"])

    with api_mod._jobs_lock:
        assert len(api_mod.jobs) == 3
        assert created_ids[0] not in api_mod.jobs
        assert created_ids[-1] in api_mod.jobs


def test_run_scrape_job_initializes_promotions_only_when_empty(monkeypatch):
    sample = pd.DataFrame([{"brand": "Apple", "model": "iPhone 15", "category_id": 46}])
    sample.attrs["summary"] = [{"retailer": "jumia", "scraped": 1, "clean": 1, "dropped": 0, "status": "ok"}]
    sample.attrs["seconds"] = 1.0

    monkeypatch.setattr(service_mod, "run_pipeline", lambda **kwargs: sample)

    calls = []
    monkeypatch.setattr(service_mod, "run_initialize_promotions", lambda: calls.append("init") or {"action": "initialize_promotions", "status": "completed"})
    monkeypatch.setattr(service_mod, "run_daily_promotions", lambda: calls.append("daily") or {"action": "process_daily_promotions", "status": "completed"})

    # When promotions table is empty (False) -> initialize_promotions
    monkeypatch.setattr(service_mod, "is_promotions_initialized", lambda: False)
    res_empty = service_mod.run_scrape_job(retailers=["jumia"], save_db=True, process_promotions=True)
    assert calls == ["init"]
    assert res_empty["promotions"]["action"] == "initialize_promotions"

    # When promotions table already has data (True) -> process_daily_promotions
    calls.clear()
    monkeypatch.setattr(service_mod, "is_promotions_initialized", lambda: True)
    res_populated = service_mod.run_scrape_job(retailers=["jumia"], save_db=True, process_promotions=True)
    assert calls == ["daily"]
    assert res_populated["promotions"]["action"] == "process_daily_promotions"


def test_cancel_all_running_jobs_endpoint(monkeypatch):
    client = TestClient(api_mod.app)

    # Calling cancel with no running jobs returns clean idle response
    idle_res = client.post("/jobs/cancel")
    assert idle_res.status_code == 200
    assert idle_res.json()["status"] == "no_running_jobs"
    assert idle_res.json()["count"] == 0

    # Simulate an active job running in a worker thread waiting on cancel_event
    started_event = threading.Event()
    finished_event = threading.Event()

    def slow_run_pipeline(cancel_event=None, **kwargs):
        started_event.set()
        cancel_event.wait(timeout=5)
        df = pd.DataFrame()
        df.attrs["summary"] = [{"retailer": "jumia", "scraped": 0, "clean": 0, "dropped": 0, "status": "cancelled"}]
        df.attrs["seconds"] = 0.05
        return df

    monkeypatch.setattr(service_mod, "run_pipeline", slow_run_pipeline)

    job_id = "active-job-1"
    assert api_mod._run_lock.acquire(blocking=False)
    with api_mod._jobs_lock:
        api_mod.jobs[job_id] = {
            "job_id": job_id,
            "type": "scrape",
            "status": "running",
            "params": {},
            "created_at": "2026-11-26T00:00:00Z",
        }

    def run_bg():
        try:
            api_mod._execute_job(job_id, lambda: service_mod.run_scrape_job(retailers=["jumia"], save_db=False))
        finally:
            finished_event.set()

    t = threading.Thread(target=run_bg)
    t.start()
    assert started_event.wait(timeout=2)

    assert client.get("/health").json()["active_jobs"] == 1

    cancel_res = client.post("/jobs/cancel")
    assert cancel_res.status_code == 200
    cancel_data = cancel_res.json()
    assert cancel_data["status"] == "cancelled"
    assert cancel_data["cancelled_job_ids"] == [job_id]
    assert cancel_data["count"] == 1
    assert cancel_data["signalled_events"] >= 1

    t.join(timeout=3)
    assert finished_event.is_set()
    assert not api_mod._run_lock.locked()

    status_data = client.get(f"/jobs/{job_id}").json()
    assert status_data["status"] == "cancelled"
    assert status_data["result"]["status"] == "cancelled"


class DummySleepingScraper:
    """Top-level picklable scraper for testing real ProcessPoolExecutor cancellation."""

    def __init__(self, **kwargs):
        pass

    def run(self, category_ids=None):
        import time

        time.sleep(30)
        return []


def test_cancel_terminates_real_process_pool_executor_and_releases_lock(monkeypatch):
    import time

    client = TestClient(api_mod.app)
    monkeypatch.setattr(
        service_mod,
        "PIPELINE",
        [
            {"key": "sleep_a", "module": "tests.test_api", "class": "DummySleepingScraper"},
            {"key": "sleep_b", "module": "tests.test_api", "class": "DummySleepingScraper"},
        ],
    )

    job_id = "proc-job-1"
    finished_event = threading.Event()
    assert api_mod._run_lock.acquire(blocking=False)
    with api_mod._jobs_lock:
        api_mod.jobs[job_id] = {
            "job_id": job_id,
            "type": "scrape",
            "status": "running",
            "params": {},
            "created_at": "2026-11-26T00:00:00Z",
        }

    def run_bg():
        try:
            api_mod._execute_job(
                job_id,
                lambda: service_mod.run_scrape_job(
                    retailers=["sleep_a", "sleep_b"],
                    max_workers=2,
                    save_db=False,
                    process_promotions=False,
                ),
            )
        finally:
            finished_event.set()

    t = threading.Thread(target=run_bg)
    t.start()

    # Wait until ProcessPoolExecutor has spawned at least one worker process
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        with service_mod._active_lock:
            executors = list(service_mod._active_executors)
        if executors and any(getattr(ex, "_processes", {}) for ex in executors):
            break
        time.sleep(0.05)

    started_cancel = time.monotonic()
    cancel_res = client.post("/jobs/cancel")
    elapsed = time.monotonic() - started_cancel

    assert cancel_res.status_code == 200
    cancel_data = cancel_res.json()
    assert cancel_data["status"] == "cancelled"
    assert cancel_data["terminated_processes"] >= 1
    assert elapsed < 4.0

    t.join(timeout=3)
    assert finished_event.is_set()
    assert not api_mod._run_lock.locked()
    assert client.get(f"/jobs/{job_id}").json()["status"] == "cancelled"

    # Subsequent /scrape immediately succeeds instead of returning 409 Conflict
    monkeypatch.setattr(api_mod, "run_scrape_job", lambda **kw: {"status": "completed", "total_clean": 0})
    next_res = client.post("/scrape", json={"retailers": ["jumia"]})
    assert next_res.status_code == 202
    assert client.get(f"/jobs/{next_res.json()['job_id']}").json()["status"] == "done"
