"""Flet desktop UI (Phase 7) - a thin presentation layer over the
repository/job_manager modules built in Phases 1-6. No business logic
lives here beyond formatting/color-coding for display; every DB read or
scrape/geo-grid trigger delegates to the existing db/repository.py and
jobs/job_manager.py functions so the UI can never drift from what the
CLI/MCP server already do.
"""
from __future__ import annotations
