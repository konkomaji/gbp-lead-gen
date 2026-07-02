"""Headless smoke test for the Phase 7 Flet UI. There is no display in this
environment, so nothing here starts a real ft.run()/live Page - it only
covers what's genuinely coverable without one: every ui module imports
cleanly, and the pure (page/DB-independent) helper functions - theme
color logic, TextField parsing/validation, row/grid-cell builders that
construct plain Flet control objects from plain data - behave correctly.
The `build(page, state)` glue functions in each screen module (event
wiring, DB session calls, page.update()) are NOT exercised here; they need
a live Page and should be checked by hand on a machine with a display
before shipping.
"""
from __future__ import annotations

import flet as ft

from gbpleadgen.ui import app, state, theme
from gbpleadgen.ui.screens import geo_grid, leads_table, scrape_form


def test_ui_modules_import_cleanly():
    # Import-time is where a bad Flet API call (renamed control/kwarg) would
    # blow up first - just resolving these attributes is a real check.
    assert callable(app.main)
    assert callable(app.run)
    assert callable(theme.build_theme)
    assert callable(state.load_initial_state)
    assert callable(scrape_form.build)
    assert callable(geo_grid.build)
    assert callable(leads_table.build)


def test_build_theme_seeds_google_blue():
    t = theme.build_theme()
    assert isinstance(t, ft.Theme)
    assert t.color_scheme_seed == theme.GOOGLE_BLUE
    assert t.use_material3 is True


def test_lead_score_color_tiers():
    assert theme.lead_score_color(90) == theme.COLOR_HOT_LEAD
    assert theme.lead_score_color(50) == theme.COLOR_WARNING_OR_PARTIAL
    assert theme.lead_score_color(10) == theme.COLOR_BLOCKED_OR_ERROR
    assert theme.lead_score_color(None) == theme.COLOR_BLOCKED_OR_ERROR


def test_geo_grid_rank_color_tiers():
    assert theme.geo_grid_rank_color(1) == theme.COLOR_HOT_LEAD
    assert theme.geo_grid_rank_color(7) == theme.COLOR_WARNING_OR_PARTIAL
    assert theme.geo_grid_rank_color(15) == theme.COLOR_BLOCKED_OR_ERROR
    assert theme.geo_grid_rank_color(None) == theme.COLOR_BLOCKED_OR_ERROR


def test_app_state_defaults_and_workspace_option():
    opt = state.WorkspaceOption(id="w1", name="acme")
    s = state.AppState(workspace_id="w1", workspace_name="acme", workspace_options=[opt])
    assert s.workspace_id == "w1"
    assert s.workspace_options[0].name == "acme"


def test_scrape_form_parse_max_results():
    assert scrape_form.parse_max_results("25") == 25
    assert scrape_form.parse_max_results("not a number") == scrape_form._DEFAULT_MAX_RESULTS
    assert scrape_form.parse_max_results("") == scrape_form._DEFAULT_MAX_RESULTS
    assert scrape_form.parse_max_results("-5") == scrape_form._DEFAULT_MAX_RESULTS
    assert scrape_form.parse_max_results("9999", ceiling=500) == 500


def test_scrape_form_status_formatting():
    line = scrape_form.format_status_line({"status": "completed", "result_count": 12, "error_message": None})
    assert "completed" in line
    assert "12" in line
    error_line = scrape_form.format_status_line({"status": "failed", "result_count": 0, "error_message": "boom"})
    assert "boom" in error_line
    assert scrape_form.is_terminal_status("completed")
    assert scrape_form.is_terminal_status("failed")
    assert not scrape_form.is_terminal_status("running")


def test_geo_grid_parsing_helpers():
    assert geo_grid.parse_float("22.57") == 22.57
    assert geo_grid.parse_float("nope", default=1.0) == 1.0
    assert geo_grid.parse_grid_size("5") == 5
    assert geo_grid.parse_grid_size("0") == 3  # falls back to default, grid_size must be >= 1
    assert geo_grid.parse_place_id_list("abc, def ,, ghi") == ["abc", "def", "ghi"]
    assert geo_grid.parse_place_id_list("") == []


def test_geo_grid_target_rank_and_cell_builders():
    result_rows = [
        {"grid_point_lat": 22.5, "grid_point_lng": 88.3, "target_business_flag": True, "rank_position": 2},
        {"grid_point_lat": 22.5, "grid_point_lng": 88.3, "target_business_flag": False, "rank_position": 1},
        {"grid_point_lat": 22.6, "grid_point_lng": 88.4, "target_business_flag": False, "rank_position": None},
    ]
    ranks = geo_grid.build_target_rank_by_point(result_rows)
    assert ranks[(22.5, 88.3)] == 2
    assert (22.6, 88.4) not in ranks

    grid_points = [(22.5, 88.3), (22.6, 88.4)]
    cells = geo_grid.build_grid_cells(grid_points, ranks)
    assert cells[0] == {"lat": 22.5, "lng": 88.3, "rank": 2}
    assert cells[1] == {"lat": 22.6, "lng": 88.4, "rank": None}


def test_leads_table_parse_min_score_clamps():
    assert leads_table.parse_min_score("50") == 50.0
    assert leads_table.parse_min_score("-10") == 0.0
    assert leads_table.parse_min_score("500") == 100.0
    assert leads_table.parse_min_score("garbage") == 0.0


def test_leads_table_sort_rows_handles_missing_values():
    rows = [
        {"business_name": "B", "lead_priority_score": 50.0},
        {"business_name": "A", "lead_priority_score": None},
        {"business_name": "C", "lead_priority_score": 80.0},
    ]
    ascending = leads_table.sort_rows(rows, "lead_priority_score", ascending=True)
    assert [r["business_name"] for r in ascending] == ["B", "C", "A"]  # None always last
    descending = leads_table.sort_rows(rows, "lead_priority_score", ascending=False)
    assert [r["business_name"] for r in descending] == ["C", "B", "A"]  # None still last


def test_leads_table_format_lead_row_builds_data_row():
    row = {
        "business_name": "Cafe One",
        "business_size": "small",
        "digital_presence_score": 20.0,
        "best_geo_rank": 3,
        "phone_confidence": 0.8,
        "lead_priority_score": 85.0,
        "status": "new",
    }
    data_row = leads_table.format_lead_row(row)
    assert isinstance(data_row, ft.DataRow)
    assert data_row.color == theme.COLOR_HOT_LEAD_TINT
    assert len(data_row.cells) == 7


def test_leads_table_business_size_dropdown_options():
    options = leads_table.business_size_dropdown_options()
    assert all(isinstance(opt, ft.DropdownOption) for opt in options)
    assert {opt.key for opt in options} == {"all", "small", "medium", "large"}
