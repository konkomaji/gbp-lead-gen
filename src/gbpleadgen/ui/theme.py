"""Material 3 Expressive theme, light mode only (v1 has no dark-mode
toggle - see Phase 7 plan). Seeded from the Google Maps brand blue since
this whole tool is a Google Maps/GBP scraper; the other three Google brand
colors are repurposed as status accents rather than left as pure branding,
since the leads/geo-grid screens need a consistent good/warning/bad
color language anyway.
"""
from __future__ import annotations

import flet as ft

# Google brand palette (https://about.google/brand-resource-center/).
GOOGLE_BLUE = "#4285F4"
GOOGLE_RED = "#EA4335"
GOOGLE_YELLOW = "#FBBC05"
GOOGLE_GREEN = "#34A853"

# Semantic aliases so screen code reads by meaning, not by brand color name.
COLOR_HOT_LEAD = GOOGLE_GREEN
COLOR_BLOCKED_OR_ERROR = GOOGLE_RED
COLOR_WARNING_OR_PARTIAL = GOOGLE_YELLOW

# Light tints of the above, used as row/cell background fills so the
# accent reads as a status wash rather than a solid, hard-to-read block.
COLOR_HOT_LEAD_TINT = "#E6F4EA"
COLOR_BLOCKED_OR_ERROR_TINT = "#FDECEA"
COLOR_WARNING_OR_PARTIAL_TINT = "#FEF7E0"


def build_theme() -> ft.Theme:
    """Single Theme instance shared by every screen. Material3 is on by
    default in current Flet, but set explicitly since it's load-bearing
    for the "Expressive" look this app wants."""
    return ft.Theme(color_scheme_seed=GOOGLE_BLUE, use_material3=True)


def lead_score_color(lead_priority_score: float | None, *, hot_threshold: float = 70.0, warm_threshold: float = 40.0) -> str:
    """Maps a 0-100 lead_priority_score (see lead_scoring.py - higher is a
    better/more-actionable lead) to a status color: green >= hot_threshold,
    yellow >= warm_threshold, red otherwise (including unscored)."""
    if lead_priority_score is None:
        return COLOR_BLOCKED_OR_ERROR
    if lead_priority_score >= hot_threshold:
        return COLOR_HOT_LEAD
    if lead_priority_score >= warm_threshold:
        return COLOR_WARNING_OR_PARTIAL
    return COLOR_BLOCKED_OR_ERROR


def lead_score_tint(lead_priority_score: float | None, *, hot_threshold: float = 70.0, warm_threshold: float = 40.0) -> str:
    """Same tiering as lead_score_color, but the pale tint used for a table
    row's background fill instead of a solid accent color."""
    if lead_priority_score is None:
        return COLOR_BLOCKED_OR_ERROR_TINT
    if lead_priority_score >= hot_threshold:
        return COLOR_HOT_LEAD_TINT
    if lead_priority_score >= warm_threshold:
        return COLOR_WARNING_OR_PARTIAL_TINT
    return COLOR_BLOCKED_OR_ERROR_TINT


def geo_grid_rank_color(target_rank: int | None, *, good_rank: int = 3, ok_rank: int = 10) -> str:
    """Per-point color for the geo-grid heatmap-style grid (see
    screens/geo_grid.py): green means the target ranks well at that point,
    yellow a mediocre rank, red means not found in the scanned results at
    all - matches the plan's v1 "color-coded grid table" simplification."""
    if target_rank is None:
        return COLOR_BLOCKED_OR_ERROR
    if target_rank <= good_rank:
        return COLOR_HOT_LEAD
    if target_rank <= ok_rank:
        return COLOR_WARNING_OR_PARTIAL
    return COLOR_BLOCKED_OR_ERROR
