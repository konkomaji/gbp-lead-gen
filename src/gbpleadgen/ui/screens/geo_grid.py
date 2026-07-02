"""Geo-grid rank-tracking screen: submits a geo_grid_scan job via
job_manager.py, polls it to completion, then renders a color-coded grid
(v1 simplification of the plan's "heatmap" - a literal geographic heatmap
image is a stretch goal, not required for v1) of the target's rank at each
scanned point.
"""
from __future__ import annotations

import asyncio

import flet as ft

from gbpleadgen.config import get_settings
from gbpleadgen.db.engine import session_scope
from gbpleadgen.db.repository import find_geo_grid_scan_by_scrape_job_id, list_geo_grid_results
from gbpleadgen.jobs.job_manager import get_job_status, submit_geo_grid_job
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.scraper.geo_grid import generate_grid_points
from gbpleadgen.ui.state import AppState
from gbpleadgen.ui.theme import geo_grid_rank_color

log = get_logger(__name__)

_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_COORD_ROUND_PLACES = 6


def parse_float(text: str, *, default: float = 0.0) -> float:
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return default


def parse_grid_size(text: str, *, default: int = 3) -> int:
    try:
        value = int(str(text).strip())
    except (TypeError, ValueError):
        return default
    return value if value >= 1 else default


def parse_place_id_list(text: str) -> list[str]:
    """Comma-separated competitor place_ids TextField -> a clean list,
    dropping blanks from stray commas/whitespace."""
    return [part.strip() for part in str(text or "").split(",") if part.strip()]


def build_target_rank_by_point(result_rows: list[dict]) -> dict[tuple[float, float], int | None]:
    """Pure helper: reduces raw GeoGridResult rows (as plain dicts - one row
    per business per point) down to "the target's rank at each point",
    keyed by rounded (lat, lng) so it can be looked up against
    generate_grid_points' output regardless of float repr drift."""
    ranks: dict[tuple[float, float], int | None] = {}
    for row in result_rows:
        if not row.get("target_business_flag"):
            continue
        lat = row.get("grid_point_lat")
        lng = row.get("grid_point_lng")
        if lat is None or lng is None:
            continue
        key = (round(lat, _COORD_ROUND_PLACES), round(lng, _COORD_ROUND_PLACES))
        ranks[key] = row.get("rank_position")
    return ranks


def build_grid_cells(
    grid_points: list[tuple[float, float]], target_rank_by_point: dict[tuple[float, float], int | None]
) -> list[dict]:
    """Pure helper: pairs each generated grid point with its target rank (or
    None if the target wasn't found at that point / the scan hasn't reached
    it yet), the shape the GridView cell builder consumes."""
    cells = []
    for lat, lng in grid_points:
        key = (round(lat, _COORD_ROUND_PLACES), round(lng, _COORD_ROUND_PLACES))
        rank = target_rank_by_point.get(key)
        cells.append({"lat": lat, "lng": lng, "rank": rank})
    return cells


def build(page: ft.Page, state: AppState) -> ft.Control:
    settings = get_settings()

    keyword_field = ft.TextField(label="Keyword", hint_text="e.g. plumber", width=220)
    center_lat_field = ft.TextField(label="Center latitude", width=160)
    center_lng_field = ft.TextField(label="Center longitude", width=160)
    radius_field = ft.TextField(label="Radius (km)", value="2", width=140)
    grid_size_field = ft.TextField(label="Grid size", value="3", width=120)
    target_place_id_field = ft.TextField(label="Target place_id", width=260)
    competitor_ids_field = ft.TextField(label="Competitor place_ids (comma-separated)", width=340)

    status_text = ft.Text(f"Workspace: {state.workspace_name} - ready.", size=13)
    progress_ring = ft.ProgressRing(width=18, height=18, stroke_width=2, visible=False)
    grid_view = ft.GridView(runs_count=3, spacing=6, run_spacing=6, child_aspect_ratio=1.0)
    legend = ft.Row(
        controls=[
            ft.Row(controls=[ft.Container(width=14, height=14, bgcolor=geo_grid_rank_color(1)), ft.Text("Ranks well", size=11)]),
            ft.Row(controls=[ft.Container(width=14, height=14, bgcolor=geo_grid_rank_color(5)), ft.Text("Mediocre rank", size=11)]),
            ft.Row(controls=[ft.Container(width=14, height=14, bgcolor=geo_grid_rank_color(None)), ft.Text("Not found", size=11)]),
        ],
        spacing=16,
    )

    def _render_grid(grid_size: int, cells: list[dict]) -> None:
        grid_view.runs_count = grid_size
        grid_view.controls = [
            ft.Container(
                content=ft.Text(str(cell["rank"]) if cell["rank"] is not None else "-", color="#FFFFFF", size=12),
                bgcolor=geo_grid_rank_color(cell["rank"]),
                alignment=ft.Alignment(0, 0),
                border_radius=4,
                tooltip=f"{cell['lat']:.5f}, {cell['lng']:.5f}",
            )
            for cell in cells
        ]

    async def _poll_job_status(job_id: str, grid_size: int, center_lat: float, center_lng: float, radius_km: float) -> None:
        progress_ring.visible = True
        page.update()
        elapsed = 0.0
        final_status = "running"
        while elapsed < settings.ui_job_poll_timeout_seconds:
            with session_scope() as session:
                job_status = get_job_status(session, job_id)
            final_status = job_status.get("status", "unknown")
            status_text.value = f"Status: {final_status} - {job_status.get('result_count', 0)} points recorded"
            page.update()
            if final_status in _TERMINAL_STATUSES:
                break
            await asyncio.sleep(settings.ui_poll_interval_seconds)
            elapsed += settings.ui_poll_interval_seconds

        if final_status == "completed":
            grid_points = generate_grid_points(center_lat, center_lng, radius_km, grid_size)
            with session_scope() as session:
                scan = find_geo_grid_scan_by_scrape_job_id(session, job_id)
                result_rows = []
                if scan is not None:
                    result_rows = [
                        {
                            "grid_point_lat": r.grid_point_lat,
                            "grid_point_lng": r.grid_point_lng,
                            "target_business_flag": r.target_business_flag,
                            "rank_position": r.rank_position,
                        }
                        for r in list_geo_grid_results(session, scan.id)
                    ]
            target_rank_by_point = build_target_rank_by_point(result_rows)
            cells = build_grid_cells(grid_points, target_rank_by_point)
            _render_grid(grid_size, cells)

        progress_ring.visible = False
        page.update()

    def run_scan(_: ft.ControlEvent) -> None:
        center_lat = parse_float(center_lat_field.value)
        center_lng = parse_float(center_lng_field.value)
        radius_km = parse_float(radius_field.value, default=2.0)
        grid_size = parse_grid_size(grid_size_field.value)
        competitor_ids = parse_place_id_list(competitor_ids_field.value)

        try:
            job_id = submit_geo_grid_job(
                state.workspace_name,
                keyword_field.value or "",
                center_lat,
                center_lng,
                radius_km,
                grid_size,
                target_place_id=target_place_id_field.value or None,
                competitor_place_ids=competitor_ids,
            )
        except ValueError as exc:
            status_text.value = f"Invalid scan parameters: {exc}"
            page.update()
            return

        status_text.value = f"Job {job_id} submitted - running in the background."
        page.update()
        page.run_task(_poll_job_status, job_id, grid_size, center_lat, center_lng, radius_km)

    run_button = ft.Button(content="Run Scan", icon=ft.Icons.MAP, on_click=run_scan)

    return ft.Column(
        controls=[
            ft.Text("Geo-Grid Rank Tracking", size=22, weight=ft.FontWeight.BOLD),
            ft.Text(
                "Scans a lattice of points around a center coordinate and records the target's rank at each - "
                "green means it ranks well, yellow mediocre, red means not found in the scanned results.",
                size=13,
            ),
            ft.Row(controls=[keyword_field, center_lat_field, center_lng_field, radius_field, grid_size_field], wrap=True),
            ft.Row(controls=[target_place_id_field, competitor_ids_field], wrap=True),
            ft.Row(controls=[run_button, progress_ring]),
            status_text,
            legend,
            ft.Container(content=grid_view, width=420, height=420),
        ],
        spacing=16,
        scroll=ft.ScrollMode.AUTO,
    )
