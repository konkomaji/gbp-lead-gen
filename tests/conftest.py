"""Shared pytest fixtures: in-memory SQLite DB per test, isolated from any
on-disk gbpleadgen.db the CLI would otherwise use."""
from __future__ import annotations

from pathlib import Path

import pytest

from gbpleadgen.config import get_settings
from gbpleadgen.db.engine import get_session_factory, init_db, reset_engine_for_tests


@pytest.fixture
def db_session(monkeypatch):
    monkeypatch.setenv("GBPLEADGEN_DATABASE_URL", "sqlite:///:memory:")
    get_settings.cache_clear()
    reset_engine_for_tests()
    init_db()
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
        reset_engine_for_tests()
        get_settings.cache_clear()


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"
