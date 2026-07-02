"""Real openpyxl XLSX export - styled header row, sane column widths,
all scraped fields as columns (not a placeholder/raw dump).
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from gbpleadgen.db.models import Business

# (header label, attribute name, column width, value transform)
_HEADER_FILL = PatternFill(start_color="1A73E8", end_color="1A73E8", fill_type="solid")  # Google blue
_HEADER_FONT = Font(color="FFFFFF", bold=True)
_HEADER_ALIGNMENT = Alignment(horizontal="left", vertical="center")


def _bool_label(value: bool | None) -> str:
    if value is None:
        return ""
    return "Yes" if value else "No"


COLUMNS: list[tuple[str, str, int]] = [
    ("Name", "name", 32),
    ("Category", "category_raw", 22),
    ("Business Size", "business_size", 14),
    ("Is Chain", "is_chain", 10),
    ("Phone", "phone_raw", 16),
    ("Website", "website", 32),
    ("Rating", "rating", 8),
    ("Review Count", "review_count", 12),
    ("Claimed", "claimed", 10),
    ("Verified", "verified", 10),
    ("Photo Count", "photo_count", 12),
    ("Address (Raw)", "address_raw", 45),
    ("PIN Code", "address_pin_code", 10),
    ("District", "address_district", 18),
    ("City", "address_city", 18),
    ("State", "address_state", 18),
    ("Place ID", "place_id", 30),
    ("First Seen", "first_seen_at", 20),
    ("Last Scraped", "last_scraped_at", 20),
]

_BOOL_FIELDS = {"is_chain", "claimed", "verified"}
_DATETIME_FIELDS = {"first_seen_at", "last_scraped_at"}


def _cell_value(business: Business, attr: str):  # type: ignore[no-untyped-def]
    value = getattr(business, attr, None)
    if attr in _BOOL_FIELDS:
        return _bool_label(value)
    if attr in _DATETIME_FIELDS:
        return value.replace(tzinfo=None).isoformat(sep=" ", timespec="minutes") if value else ""
    if value is None:
        return ""
    return value


def _write_header(ws: Worksheet) -> None:
    for col_idx, (label, _attr, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = _HEADER_ALIGNMENT
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}1"


def export_businesses_xlsx(businesses: list[Business], out_path: str | Path, sheet_title: str = "Leads") -> Path:
    """Write a real, formatted XLSX: styled header row, sane column widths,
    frozen header + autofilter, one row per business with all scraped
    fields as columns."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title[:31] if sheet_title else "Leads"  # Excel sheet name limit

    _write_header(ws)

    for row_idx, business in enumerate(businesses, start=2):
        for col_idx, (_label, attr, _width) in enumerate(COLUMNS, start=1):
            ws.cell(row=row_idx, column=col_idx, value=_cell_value(business, attr))

    # A lightweight summary row count, useful when opening a large export.
    ws2 = wb.create_sheet("Summary")
    ws2.cell(row=1, column=1, value="Total leads exported").font = Font(bold=True)
    ws2.cell(row=1, column=2, value=len(businesses))
    ws2.column_dimensions["A"].width = 24

    wb.save(out_path)
    return out_path
