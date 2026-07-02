"""Flet desktop UI entry point (Phase 7). A single-window, multi-screen
app - NavigationRail on the left swaps a content area on the right rather
than routing between separate windows, since this is a small internal
agency tool rather than a public multi-page site.

Packaging note (per the Phase 7 plan): `flet build windows` (from the repo
root, with this module as the target) is expected to produce the single
native Windows installer - it discovers the entry point via
`ft.run(main)` below, the same structure `flet pack`/`flet build` expect
for any Flet app. That build step needs the full Flutter toolchain and a
display, so it is NOT run as part of this change - see the Phase 7 report
for what could/couldn't be verified in this headless environment.
"""
from __future__ import annotations

import flet as ft

from gbpleadgen.config import get_settings
from gbpleadgen.db.engine import init_db
from gbpleadgen.db.repository import get_or_create_workspace
from gbpleadgen.logging_conf import configure_logging, get_logger
from gbpleadgen.ui.screens import geo_grid, leads_table, scrape_form
from gbpleadgen.ui.state import AppState, load_initial_state, refresh_workspace_options
from gbpleadgen.ui.theme import build_theme

log = get_logger(__name__)

_DESTINATIONS = (
    ("New Scrape", ft.Icons.SEARCH, scrape_form.build),
    ("Geo-Grid", ft.Icons.MAP, geo_grid.build),
    ("Hot Leads", ft.Icons.LEADERBOARD, leads_table.build),
)


def main(page: ft.Page) -> None:
    configure_logging()
    init_db()

    page.title = "GBP Lead Gen"
    page.theme = build_theme()
    page.theme_mode = ft.ThemeMode.LIGHT  # v1 is light-mode only, per the Phase 7 plan
    page.window.width = 1200
    page.window.height = 800
    page.padding = 0

    state = load_initial_state()
    content_area = ft.Container(expand=True, padding=24)

    def render_screen(index: int) -> None:
        _label, _icon, builder = _DESTINATIONS[index]
        content_area.content = builder(page, state)
        page.update()

    nav_rail = ft.NavigationRail(
        selected_index=0,
        label_type=ft.NavigationRailLabelType.ALL,
        min_width=100,
        min_extended_width=200,
        destinations=[
            ft.NavigationRailDestination(icon=icon, label=label) for label, icon, _builder in _DESTINATIONS
        ],
        on_change=lambda e: render_screen(e.control.selected_index),
    )

    workspace_dropdown = ft.Dropdown(
        label="Workspace",
        value=state.workspace_id,
        options=[ft.DropdownOption(key=opt.id, text=opt.name) for opt in state.workspace_options],
        width=220,
    )
    new_workspace_field = ft.TextField(label="New workspace name", width=200)
    workspace_message = ft.Text("", size=11, color=ft.Colors.GREY_700)

    def switch_workspace(e: ft.ControlEvent) -> None:
        for opt in state.workspace_options:
            if opt.id == workspace_dropdown.value:
                state.workspace_id = opt.id
                state.workspace_name = opt.name
                break
        render_screen(nav_rail.selected_index or 0)

    def create_workspace(_: ft.ControlEvent) -> None:
        name = (new_workspace_field.value or "").strip()
        if not name:
            workspace_message.value = "Enter a name first."
            page.update()
            return
        from gbpleadgen.db.engine import session_scope  # local: only this handler touches the DB directly

        with session_scope() as session:
            workspace = get_or_create_workspace(session, name)
            state.workspace_id = workspace.id
            state.workspace_name = workspace.name
        refresh_workspace_options(state)
        workspace_dropdown.options = [ft.DropdownOption(key=opt.id, text=opt.name) for opt in state.workspace_options]
        workspace_dropdown.value = state.workspace_id
        new_workspace_field.value = ""
        workspace_message.value = f"Switched to workspace '{state.workspace_name}'."
        render_screen(nav_rail.selected_index or 0)

    workspace_dropdown.on_select = switch_workspace

    page.appbar = ft.AppBar(
        title=ft.Text("GBP Lead Gen"),
        center_title=False,
        actions=[
            ft.Row(
                controls=[
                    workspace_dropdown,
                    new_workspace_field,
                    ft.IconButton(icon=ft.Icons.ADD, tooltip="Create workspace", on_click=create_workspace),
                    workspace_message,
                ],
                spacing=8,
            ),
            ft.Container(width=12),
        ],
    )

    page.add(
        ft.Row(
            controls=[
                nav_rail,
                ft.VerticalDivider(width=1),
                content_area,
            ],
            expand=True,
        )
    )

    render_screen(0)


def run() -> None:
    """No-arg wrapper so this can be a console_scripts entry point (`ft.run`
    needs a callable it invokes with the live Page; console_scripts calls
    its target with zero args)."""
    ft.run(main)


if __name__ == "__main__":
    run()
