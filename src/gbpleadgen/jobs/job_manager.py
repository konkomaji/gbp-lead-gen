"""Background execution for scrape_jobs.

MCP tool calls are request/response - they aren't built for the multi-minute
runtime of a real Google Maps scrape. Apify/Firecrawl solve this with a
job-ID + poll pattern (submit returns immediately, caller polls status
separately); this module is that pattern for gbpleadgen, backed by a small
in-process ThreadPoolExecutor rather than an external queue, since a single
desktop/agency install doesn't need more than that.
"""
from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy.orm import Session

from gbpleadgen.cli.main import _geogrid_async, _scrape_async
from gbpleadgen.config import get_settings
from gbpleadgen.db.engine import session_scope
from gbpleadgen.db.models import ScrapeJob
from gbpleadgen.db.repository import (
    compute_content_hash,
    count_businesses_by_normalized_name,
    create_scrape_job,
    get_or_create_workspace,
    mark_job_completed,
    mark_job_failed,
    mark_job_running,
    upsert_business,
)
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.scraper.geo_grid import generate_grid_points
from gbpleadgen.sizing.business_size import compute_business_size, detect_is_chain, normalize_business_name

log = get_logger(__name__)

# Statuses a job can already be in when run_scrape_job_sync picks it up if
# (and only if) it's being re-submitted rather than freshly created - running
# it again would double-scrape and clobber results, so these are a no-op.
_ALREADY_STARTED_STATUSES = {"running", "completed", "failed", "cancelled"}

_executor: ThreadPoolExecutor | None = None


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        settings = get_settings()
        _executor = ThreadPoolExecutor(
            max_workers=settings.job_manager_max_workers,
            thread_name_prefix="gbpleadgen-job",
        )
    return _executor


def reset_job_executor_for_tests() -> None:
    """Test helper: shut down and drop the singleton pool so a fresh one
    (respecting any monkeypatched job_manager_max_workers) is created next
    time a job is submitted."""
    global _executor
    if _executor is not None:
        _executor.shutdown(wait=True, cancel_futures=True)
    _executor = None


def submit_scrape_job(workspace_name: str, query: str, location: str, max_results: int) -> str:
    """Create the scrape_jobs row (status=pending) synchronously and hand the
    actual scrape off to the background pool, returning immediately with the
    job_id the caller can poll via get_job_status."""
    settings = get_settings()
    ceiling = settings.max_results_ceiling
    if max_results > ceiling:
        max_results = ceiling

    with session_scope() as session:
        workspace = get_or_create_workspace(session, workspace_name)
        job = create_scrape_job(
            session,
            workspace_id=workspace.id,
            job_type="keyword_search",
            query=query,
            location=location,
            max_results=max_results,
        )
        job_id = job.id

    log.info("scrape_job_submitted", extra={"job_id": job_id, "workspace_name": workspace_name, "query": query})
    _get_executor().submit(run_scrape_job_sync, job_id)
    return job_id


def run_scrape_job_sync(job_id: str) -> None:
    """Worker-thread entry point: reads the job's own params back out of the
    DB (submit_scrape_job already persisted them), drives the async scrape
    via asyncio.run, then persists + finalizes the job row. Any exception
    here - including ones raised by the scrape coroutine itself - is caught
    and written to scrape_jobs.error_message with status=failed, so a
    worker-thread crash never vanishes silently."""
    try:
        with session_scope() as session:
            job = session.get(ScrapeJob, job_id)
            if job is None:
                log.warning("scrape_job_not_found", extra={"job_id": job_id})
                return
            if job.status in _ALREADY_STARTED_STATUSES:
                log.info("scrape_job_already_started", extra={"job_id": job_id, "status": job.status})
                return
            mark_job_running(session, job)
            workspace_id = job.workspace_id
            query = job.query
            location = job.location
            max_results = job.max_results

        settings = get_settings()
        summaries, error_message = asyncio.run(
            _scrape_async(job_id, workspace_id, query, location, max_results, settings.headless)
        )

        with session_scope() as session:
            job = session.get(ScrapeJob, job_id)
            if job is None:
                log.warning("scrape_job_not_found", extra={"job_id": job_id})
                return

            if error_message and not summaries:
                mark_job_failed(session, job, error_message)
                return

            persisted_count = 0
            for summary in summaries:
                normalized = normalize_business_name(summary.name)
                existing_count = count_businesses_by_normalized_name(session, workspace_id, normalized)
                is_chain = detect_is_chain(existing_count + 1)
                summary.is_chain = is_chain
                summary.business_size = compute_business_size(summary.review_count, is_chain)
                summary.content_hash = compute_content_hash(summary)
                upsert_business(session, workspace_id=workspace_id, source_job_id=job_id, summary=summary)
                persisted_count += 1

            if error_message:
                job.error_message = error_message
            mark_job_completed(session, job, persisted_count)
    except Exception as exc:  # noqa: BLE001 - worker-thread boundary, must never vanish silently
        log.exception("scrape_job_worker_failed", extra={"job_id": job_id})
        try:
            with session_scope() as session:
                job = session.get(ScrapeJob, job_id)
                if job is not None:
                    mark_job_failed(session, job, str(exc))
        except Exception:  # noqa: BLE001 - last-resort: at least the exception above was logged
            log.exception("scrape_job_failure_write_failed", extra={"job_id": job_id})


def submit_geo_grid_job(
    workspace_name: str,
    keyword: str,
    center_lat: float,
    center_lng: float,
    radius_km: float,
    grid_size: int,
    target_place_id: str | None = None,
    competitor_place_ids: list[str] | None = None,
    max_results_per_point: int = 20,
) -> str:
    """Create the scrape_jobs row (job_type=geo_grid_scan, status=pending)
    synchronously and hand the actual scan off to the background pool,
    returning immediately with the job_id the caller can poll via
    get_job_status. Mirrors submit_scrape_job's job-ID + poll pattern for
    Phase 3's geo-grid scans.

    Raises ValueError up-front (before creating any job row) if grid_size/
    radius_km are invalid or grid_size**2 exceeds geo_grid_max_points - same
    validation the CLI's `geogrid` command runs before launching a browser.
    """
    generate_grid_points(center_lat, center_lng, radius_km, grid_size)
    competitor_place_ids = list(competitor_place_ids or [])

    with session_scope() as session:
        workspace = get_or_create_workspace(session, workspace_name)
        job = create_scrape_job(
            session,
            workspace_id=workspace.id,
            job_type="geo_grid_scan",
            query=keyword,
            location=None,
            max_results=max_results_per_point,
            params={
                "center_lat": center_lat,
                "center_lng": center_lng,
                "radius_km": radius_km,
                "grid_size": grid_size,
                "target_place_id": target_place_id,
                "competitor_place_ids": competitor_place_ids,
            },
        )
        job_id = job.id

    log.info(
        "geo_grid_job_submitted",
        extra={"job_id": job_id, "workspace_name": workspace_name, "keyword": keyword, "grid_size": grid_size},
    )
    _get_executor().submit(run_geo_grid_job_sync, job_id)
    return job_id


def run_geo_grid_job_sync(job_id: str) -> None:
    """Worker-thread entry point for a geo-grid scan job: reads the job's own
    params back out of scrape_jobs.params_json (submit_geo_grid_job already
    persisted them), drives the async scan via _geogrid_async (same coroutine
    the CLI's `geogrid` command uses - it persists GeoGridResult rows itself
    as it goes, so unlike run_scrape_job_sync there's no separate upsert pass
    here), then finalizes the job row. Any exception - including ones raised
    by the scan coroutine itself - is caught and written to
    scrape_jobs.error_message with status=failed, so a worker-thread crash
    never vanishes silently."""
    try:
        with session_scope() as session:
            job = session.get(ScrapeJob, job_id)
            if job is None:
                log.warning("geo_grid_job_not_found", extra={"job_id": job_id})
                return
            if job.status in _ALREADY_STARTED_STATUSES:
                log.info("geo_grid_job_already_started", extra={"job_id": job_id, "status": job.status})
                return
            mark_job_running(session, job)
            keyword = job.query
            max_results_per_point = job.max_results or 20
            params = json.loads(job.params_json) if job.params_json else {}
            center_lat = params.get("center_lat")
            center_lng = params.get("center_lng")
            radius_km = params.get("radius_km")
            grid_size = params.get("grid_size")
            target_place_id = params.get("target_place_id")
            competitor_place_ids = params.get("competitor_place_ids") or []

        settings = get_settings()
        point_ranks, error_message = asyncio.run(
            _geogrid_async(
                job_id,
                keyword,
                center_lat,
                center_lng,
                radius_km,
                grid_size,
                target_place_id,
                competitor_place_ids,
                max_results_per_point,
                settings.headless,
            )
        )

        with session_scope() as session:
            job = session.get(ScrapeJob, job_id)
            if job is None:
                log.warning("geo_grid_job_not_found", extra={"job_id": job_id})
                return

            if error_message and not point_ranks:
                mark_job_failed(session, job, error_message)
                return

            if error_message:
                job.error_message = error_message
            mark_job_completed(session, job, len(point_ranks))
    except Exception as exc:  # noqa: BLE001 - worker-thread boundary, must never vanish silently
        log.exception("geo_grid_job_worker_failed", extra={"job_id": job_id})
        try:
            with session_scope() as session:
                job = session.get(ScrapeJob, job_id)
                if job is not None:
                    mark_job_failed(session, job, str(exc))
        except Exception:  # noqa: BLE001 - last-resort: at least the exception above was logged
            log.exception("geo_grid_job_failure_write_failed", extra={"job_id": job_id})


def get_job_status(session: Session, job_id: str) -> dict:
    """Read status/result_count/error_message straight off the scrape_jobs
    row - everything a poller needs already lives there."""
    job = session.get(ScrapeJob, job_id)
    if job is None:
        return {"job_id": job_id, "status": "not_found", "result_count": 0, "error_message": None}
    return {
        "job_id": job.id,
        "status": job.status,
        "result_count": job.result_count,
        "error_message": job.error_message,
    }
