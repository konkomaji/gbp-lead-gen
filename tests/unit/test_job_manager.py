"""Background job manager: submit + poll pattern, since MCP tool calls can't
block for a multi-minute scrape. These tests stub out the actual scrape
coroutine so they run in milliseconds instead of touching Playwright."""
from __future__ import annotations

import asyncio
import time

import pytest

from gbpleadgen.jobs import job_manager
from gbpleadgen.schemas.models import BusinessSummary


def _poll_until(db_session, job_id, target_statuses, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    status = job_manager.get_job_status(db_session, job_id)
    while status["status"] not in target_statuses:
        if time.monotonic() > deadline:
            raise AssertionError(f"job {job_id} never reached {target_statuses}, stuck at {status}")
        time.sleep(interval)
        status = job_manager.get_job_status(db_session, job_id)
    return status


@pytest.fixture(autouse=True)
def _reset_executor():
    job_manager.reset_job_executor_for_tests()
    yield
    job_manager.reset_job_executor_for_tests()


def test_submit_scrape_job_completes(db_session, monkeypatch):
    async def _fake_scrape_async(job_id, workspace_id, query, location, max_results, headless):
        await asyncio.sleep(0.05)
        summary = BusinessSummary(place_id="p1", name="Fake Biz", content_hash="")
        return [summary], None

    monkeypatch.setattr(job_manager, "_scrape_async", _fake_scrape_async)

    job_id = job_manager.submit_scrape_job("acme", "restaurant", "Kolkata", 10)

    status = _poll_until(db_session, job_id, {"completed", "failed"})

    assert status["status"] == "completed"
    assert status["result_count"] == 1
    assert status["error_message"] is None


def test_submit_scrape_job_failure_path_records_error(db_session, monkeypatch):
    async def _fake_scrape_async_raises(job_id, workspace_id, query, location, max_results, headless):
        await asyncio.sleep(0.02)
        raise RuntimeError("browser exploded")

    monkeypatch.setattr(job_manager, "_scrape_async", _fake_scrape_async_raises)

    job_id = job_manager.submit_scrape_job("acme", "restaurant", "Kolkata", 10)

    status = _poll_until(db_session, job_id, {"completed", "failed"})

    assert status["status"] == "failed"
    assert status["error_message"] is not None
    assert "browser exploded" in status["error_message"]


def test_get_job_status_unknown_job_returns_not_found(db_session):
    status = job_manager.get_job_status(db_session, "nonexistent-id")
    assert status["status"] == "not_found"
    assert status["result_count"] == 0
