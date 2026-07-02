"""Shared UI-session state: which workspace the other screens should read/
write against. Deliberately a plain mutable object rather than a Pydantic
model - this never crosses a module boundary (it's UI-only, in-memory,
per-session), so schemas/models.py's DTO convention doesn't apply here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from gbpleadgen.config import get_settings
from gbpleadgen.db.engine import session_scope
from gbpleadgen.db.repository import get_or_create_workspace, list_workspaces


@dataclass
class WorkspaceOption:
    id: str
    name: str


@dataclass
class AppState:
    """Holds the currently-selected workspace plus the full option list for
    the workspace-switcher dropdown. Screens read `workspace_id`/
    `workspace_name` at build time; app.py rebuilds the active screen
    whenever the dropdown changes so nothing needs a pub/sub layer."""

    workspace_id: str
    workspace_name: str
    workspace_options: list[WorkspaceOption] = field(default_factory=list)


def load_initial_state() -> AppState:
    """Ensures the configured default workspace exists, then loads the full
    workspace list for the switcher. Runs at app startup, before the first
    screen is built."""
    settings = get_settings()
    with session_scope() as session:
        default_workspace = get_or_create_workspace(session, settings.default_workspace_name)
        options = [WorkspaceOption(id=w.id, name=w.name) for w in list_workspaces(session)]
        return AppState(
            workspace_id=default_workspace.id,
            workspace_name=default_workspace.name,
            workspace_options=options,
        )


def refresh_workspace_options(state: AppState) -> None:
    """Re-reads the workspace list in place (e.g. after the switcher creates
    a brand-new workspace) without disturbing the currently-selected one."""
    with session_scope() as session:
        state.workspace_options = [WorkspaceOption(id=w.id, name=w.name) for w in list_workspaces(session)]
