"""New-scrape screen: submits a keyword_search job via job_manager.py (so
the UI thread never blocks on a multi-minute Playwright run) and polls
scrape_jobs.status until it lands in a terminal state.
"""
from __future__ import annotations

import asyncio

import flet as ft

from gbpleadgen.config import get_settings
from gbpleadgen.db.engine import session_scope
from gbpleadgen.jobs.job_manager import get_job_status, submit_scrape_job
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.ui.state import AppState

log = get_logger(__name__)

_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_DEFAULT_MAX_RESULTS = 50


def parse_max_results(text: str, *, default: int = _DEFAULT_MAX_RESULTS, ceiling: int | None = None) -> int:
    """Pure parse/clamp helper for the max_results TextField - falls back to
    `default` on blank/non-numeric input rather than raising, since this
    runs on every keystroke-adjacent submit rather than a validated form."""
    try:
        value = int(str(text).strip())
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    if ceiling is not None and value > ceiling:
        return ceiling
    return value


def format_status_line(status: dict) -> str:
    """Pure formatter for the polling status indicator - kept separate from
    the widget-updating loop so it's unit-testable without a live Page."""
    job_status = status.get("status", "unknown")
    result_count = status.get("result_count", 0)
    error_message = status.get("error_message")
    line = f"Status: {job_status} - {result_count} businesses persisted"
    if error_message:
        line += f" - error: {error_message}"
    return line


def is_terminal_status(job_status: str) -> bool:
    return job_status in _TERMINAL_STATUSES


def build(page: ft.Page, state: AppState) -> ft.Control:
    settings = get_settings()

    query_field = ft.TextField(label="Search query", hint_text="e.g. dentist", width=320)
    location_field = ft.TextField(label="Location", hint_text="e.g. Kolkata, West Bengal", width=320)
    max_results_field = ft.TextField(label="Max results", value=str(_DEFAULT_MAX_RESULTS), width=160)

    status_text = ft.Text(f"Workspace: {state.workspace_name} - ready.", size=13)
    progress_ring = ft.ProgressRing(width=18, height=18, stroke_width=2, visible=False)

    async def _poll_job_status(job_id: str) -> None:
        progress_ring.visible = True
        page.update()
        elapsed = 0.0
        while elapsed < settings.ui_job_poll_timeout_seconds:
            with session_scope() as session:
                status = get_job_status(session, job_id)
            status_text.value = format_status_line(status)
            page.update()
            if is_terminal_status(status.get("status", "")):
                break
            await asyncio.sleep(settings.ui_poll_interval_seconds)
            elapsed += settings.ui_poll_interval_seconds
        else:
            status_text.value += " (still running - stopped polling after timeout, check the CLI/DB for final status)"
            page.update()
        progress_ring.visible = False
        page.update()

    def start_scrape(_: ft.ControlEvent) -> None:
        max_results = parse_max_results(max_results_field.value, ceiling=settings.max_results_ceiling)
        if not query_field.value or not location_field.value:
            status_text.value = "Query and location are both required."
            page.update()
            return
        job_id = submit_scrape_job(state.workspace_name, query_field.value, location_field.value, max_results)
        status_text.value = f"Job {job_id} submitted - running in the background."
        page.update()
        page.run_task(_poll_job_status, job_id)

    start_button = ft.Button(content="Start Scrape", icon=ft.Icons.SEARCH, on_click=start_scrape)

    return ft.Column(
        controls=[
            ft.Text("New Scrape", size=22, weight=ft.FontWeight.BOLD),
            ft.Text("Scrapes public Google Maps listings for a query/location and persists them to this workspace.", size=13),
            ft.Row(controls=[query_field, location_field, max_results_field], wrap=True),
            ft.Row(controls=[start_button, progress_ring]),
            status_text,
        ],
        spacing=16,
    )
