"""Dedicated XLSX export for geo-grid rank-tracking scans (Phase 3).

Geo-grid data (one row per grid point: lat/lng + target rank + each
competitor's rank) doesn't fit the Business-row columns in xlsx_export.py,
so it gets its own small, differently-shaped export here - same styling
conventions (blue header row, frozen header, autofilter, Summary sheet) as
xlsx_export.py, applied to a different row shape.
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from gbpleadgen.schemas.models import GeoGridPointRank

_HEADER_FILL = PatternFill(start_color="1A73E8", end_color="1A73E8", fill_type="solid")  # Google blue
_HEADER_FONT = Font(color="FFFFFF", bold=True)
_HEADER_ALIGNMENT = Alignment(horizontal="left", vertical="center")


def _rank_label(rank: int | None) -> str:
    return str(rank) if rank is not None else "not ranked"


def export_geo_grid_rank_summary(
    point_ranks: list[GeoGridPointRank],
    target_place_id: str | None,
    competitor_place_ids: list[str],
    out_path: str | Path,
    *,
    keyword: str = "",
    sheet_title: str = "Geo Grid Ranks",
) -> Path:
    """Write one row per scanned grid point: point number, lat, lng, the
    target's rank_position (if a target_place_id was given), then one
    column per tracked competitor's rank_position."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title[:31] if sheet_title else "Geo Grid Ranks"

    headers = ["Grid Point #", "Latitude", "Longitude"]
    if target_place_id:
        headers.append(f"Target Rank ({target_place_id})")
    for competitor_place_id in competitor_place_ids:
        headers.append(f"Competitor Rank ({competitor_place_id})")

    for col_idx, label in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = _HEADER_ALIGNMENT

    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 14
    ws.column_dimensions["C"].width = 14
    for extra_col in range(4, len(headers) + 1):
        ws.column_dimensions[get_column_letter(extra_col)].width = 28

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}1"

    for row_idx, point in enumerate(point_ranks, start=2):
        col_idx = 1
        ws.cell(row=row_idx, column=col_idx, value=row_idx - 1)
        col_idx += 1
        ws.cell(row=row_idx, column=col_idx, value=point.grid_lat)
        col_idx += 1
        ws.cell(row=row_idx, column=col_idx, value=point.grid_lng)
        col_idx += 1
        if target_place_id:
            ws.cell(row=row_idx, column=col_idx, value=_rank_label(point.target_rank))
            col_idx += 1
        for competitor_place_id in competitor_place_ids:
            ws.cell(row=row_idx, column=col_idx, value=_rank_label(point.competitor_ranks.get(competitor_place_id)))
            col_idx += 1

    ws2 = wb.create_sheet("Summary")
    ws2.cell(row=1, column=1, value="Keyword").font = Font(bold=True)
    ws2.cell(row=1, column=2, value=keyword)
    ws2.cell(row=2, column=1, value="Grid points scanned").font = Font(bold=True)
    ws2.cell(row=2, column=2, value=len(point_ranks))
    ws2.column_dimensions["A"].width = 24

    wb.save(out_path)
    return out_path
