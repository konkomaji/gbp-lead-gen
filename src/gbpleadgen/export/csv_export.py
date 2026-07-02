"""Plain CSV export - same column set as xlsx_export.py, for lightweight
consumption (e.g. piping into another tool) without an XLSX dependency."""
from __future__ import annotations

import csv
from pathlib import Path

from gbpleadgen.db.models import Business

EXPORT_COLUMNS: list[str] = [
    "name",
    "category_raw",
    "business_size",
    "is_chain",
    "phone_raw",
    "website",
    "rating",
    "review_count",
    "claimed",
    "verified",
    "photo_count",
    "address_raw",
    "address_pin_code",
    "address_district",
    "address_city",
    "address_state",
    "place_id",
    "first_seen_at",
    "last_scraped_at",
]


def _row_for(business: Business) -> list[str]:
    return [
        business.name or "",
        business.category_raw or "",
        business.business_size or "",
        "yes" if business.is_chain else "no",
        business.phone_raw or "",
        business.website or "",
        business.rating if business.rating is not None else "",
        business.review_count if business.review_count is not None else "",
        "" if business.claimed is None else ("yes" if business.claimed else "no"),
        "" if business.verified is None else ("yes" if business.verified else "no"),
        business.photo_count if business.photo_count is not None else "",
        business.address_raw or "",
        business.address_pin_code or "",
        business.address_district or "",
        business.address_city or "",
        business.address_state or "",
        business.place_id or "",
        business.first_seen_at.isoformat() if business.first_seen_at else "",
        business.last_scraped_at.isoformat() if business.last_scraped_at else "",
    ]


def export_businesses_csv(businesses: list[Business], out_path: str | Path) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(EXPORT_COLUMNS)
        for business in businesses:
            writer.writerow(_row_for(business))
    return out_path
