"""Hot leads screen: reads list_hot_leads (repository.py) filtered by
business_size/min score, sortable by lead_priority_score, with a one-click
XLSX export of the currently-filtered set.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import flet as ft

from gbpleadgen.config import get_settings
from gbpleadgen.db.engine import session_scope
from gbpleadgen.db.repository import list_businesses_by_ids, list_hot_leads
from gbpleadgen.export.xlsx_export import export_businesses_xlsx
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.ui.state import AppState
from gbpleadgen.ui.theme import lead_score_tint

log = get_logger(__name__)

_DEFAULT_LIMIT = 200
_BUSINESS_SIZE_OPTIONS = [("all", "All sizes"), ("small", "Small"), ("medium", "Medium"), ("large", "Large")]
_SORTABLE_COLUMNS = ("business_name", "business_size", "digital_presence_score", "best_geo_rank", "phone_confidence", "lead_priority_score")


def business_size_dropdown_options() -> list[ft.DropdownOption]:
    return [ft.DropdownOption(key=key, text=label) for key, label in _BUSINESS_SIZE_OPTIONS]


def parse_min_score(text: str, *, default: float = 0.0) -> float:
    try:
        value = float(str(text).strip())
    except (TypeError, ValueError):
        return default
    return max(0.0, min(100.0, value))


def sort_rows(rows: list[dict], column: str, ascending: bool) -> list[dict]:
    """Pure client-side sort - the fetched hot-leads set is small enough
    (repository.py already caps it at `limit`) that re-sorting in memory is
    simpler than a second DB round-trip per column click."""
    if column not in _SORTABLE_COLUMNS:
        return rows

    # None sorts last regardless of direction (partition rather than fold
    # into the sort key, since `reverse=True` would otherwise flip None to
    # the front on a descending sort).
    with_value = [row for row in rows if row.get(column) is not None]
    without_value = [row for row in rows if row.get(column) is None]
    with_value.sort(key=lambda row: row[column], reverse=not ascending)
    return with_value + without_value


def format_lead_row(row: dict) -> ft.DataRow:
    """Pure row builder: turns one plain-dict lead row into a styled
    DataRow, tinted green/yellow/red by lead_priority_score. Doesn't touch
    the DB or a live Page, so it's directly unit-testable."""
    tint = lead_score_tint(row.get("lead_priority_score"))
    return ft.DataRow(
        color=tint,
        cells=[
            ft.DataCell(ft.Text(row.get("business_name") or "")),
            ft.DataCell(ft.Text(row.get("business_size") or "-")),
            ft.DataCell(ft.Text(_fmt(row.get("digital_presence_score")))),
            ft.DataCell(ft.Text(_fmt(row.get("best_geo_rank")))),
            ft.DataCell(ft.Text(_fmt(row.get("phone_confidence")))),
            ft.DataCell(ft.Text(_fmt(row.get("lead_priority_score")))),
            ft.DataCell(ft.Text(row.get("status") or "-")),
        ],
    )


def _fmt(value) -> str:  # type: ignore[no-untyped-def]
    return "-" if value is None else str(value)


def build(page: ft.Page, state: AppState) -> ft.Control:
    settings = get_settings()

    size_dropdown = ft.Dropdown(label="Business size", value="all", options=business_size_dropdown_options(), width=180)
    min_score_field = ft.TextField(label="Min priority score", value="0", width=180)
    status_text = ft.Text(f"Workspace: {state.workspace_name}", size=13)
    export_text = ft.Text("", size=12, color=ft.Colors.GREY_700)

    table = ft.DataTable(
        columns=[
            ft.DataColumn(label=ft.Text("Business")),
            ft.DataColumn(label=ft.Text("Size")),
            ft.DataColumn(label=ft.Text("Digital Presence")),
            ft.DataColumn(label=ft.Text("Best Geo Rank")),
            ft.DataColumn(label=ft.Text("Phone Confidence")),
            ft.DataColumn(label=ft.Text("Priority Score")),
            ft.DataColumn(label=ft.Text("Status")),
        ],
        rows=[],
        sort_column_index=5,
        sort_ascending=False,
    )

    # Holds the last-fetched rows (plain dicts) + the underlying Business
    # objects' ids, so export/re-sort don't need another DB round-trip.
    _state_cache: dict = {"rows": []}

    def _load_rows() -> list[dict]:
        business_size = None if size_dropdown.value == "all" else size_dropdown.value
        min_score = parse_min_score(min_score_field.value)
        rows: list[dict] = []
        with session_scope() as session:
            leads = list_hot_leads(
                session, state.workspace_id, min_score=min_score, limit=_DEFAULT_LIMIT, business_size=business_size
            )
            for lead in leads:
                business = lead.business
                rows.append(
                    {
                        "lead_id": lead.id,
                        "business_id": lead.business_id,
                        "business_name": business.name if business else None,
                        "business_size": business.business_size if business else None,
                        "digital_presence_score": lead.digital_presence_score,
                        "best_geo_rank": lead.best_geo_rank,
                        "phone_confidence": lead.phone_confidence,
                        "lead_priority_score": lead.lead_priority_score,
                        "status": lead.status,
                    }
                )
        return rows

    def _render(rows: list[dict]) -> None:
        table.rows = [format_lead_row(row) for row in rows]
        status_text.value = f"Workspace: {state.workspace_name} - {len(rows)} leads"

    def apply_filters(_: ft.ControlEvent) -> None:
        rows = _load_rows()
        _state_cache["rows"] = rows
        _render(rows)
        page.update()

    def on_sort(e: ft.DataColumnSortEvent) -> None:
        column_names = ["business_name", "business_size", "digital_presence_score", "best_geo_rank", "phone_confidence", "lead_priority_score", "status"]
        column_name = column_names[e.column_index]
        rows = sort_rows(_state_cache["rows"], column_name, e.ascending)
        _state_cache["rows"] = rows
        table.sort_column_index = e.column_index
        table.sort_ascending = e.ascending
        _render(rows)
        page.update()

    for column in table.columns:
        column.on_sort = on_sort

    def export_xlsx(_: ft.ControlEvent) -> None:
        rows = _state_cache["rows"]
        if not rows:
            export_text.value = "Nothing to export - apply filters first."
            page.update()
            return
        business_ids = [row["business_id"] for row in rows if row.get("business_id")]
        with session_scope() as session:
            businesses = list_businesses_by_ids(session, business_ids)
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            out_dir = Path(settings.ui_export_dir)
            out_path = out_dir / f"leads_{state.workspace_name}_{timestamp}.xlsx"
            export_businesses_xlsx(businesses, out_path, sheet_title="Hot Leads")
        export_text.value = f"Exported {len(businesses)} leads to {out_path.resolve()}"
        page.update()

    export_button = ft.Button(content="Export XLSX", icon=ft.Icons.DOWNLOAD, on_click=export_xlsx)
    filter_button = ft.Button(content="Apply Filters", icon=ft.Icons.REFRESH, on_click=apply_filters)

    # Populate on first mount.
    initial_rows = _load_rows()
    _state_cache["rows"] = initial_rows
    _render(initial_rows)

    return ft.Column(
        controls=[
            ft.Text("Hot Leads", size=22, weight=ft.FontWeight.BOLD),
            ft.Row(controls=[size_dropdown, min_score_field, filter_button, export_button], wrap=True),
            status_text,
            export_text,
            ft.Container(content=table, padding=ft.Padding(0, 8, 0, 0)),
        ],
        spacing=16,
        scroll=ft.ScrollMode.AUTO,
    )
