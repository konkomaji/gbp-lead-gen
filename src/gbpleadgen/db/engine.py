"""SQLAlchemy 2.0 engine/session factory. SQLite by default (see config.py),
Postgres-swappable later since nothing here is SQLite-specific except the
connect_args tweak for same-thread checking.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from gbpleadgen.config import get_settings
from gbpleadgen.db.models import Base

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings = get_settings()
        connect_args = {}
        kwargs = {}
        if settings.database_url.startswith("sqlite"):
            connect_args = {"check_same_thread": False}
            if ":memory:" in settings.database_url:
                # A plain in-memory sqlite DB is per-connection: without
                # StaticPool, the job_manager's background thread pool
                # would each get its own empty DB instead of sharing the
                # one created by init_db() on the main thread.
                kwargs["poolclass"] = StaticPool
        _engine = create_engine(settings.database_url, connect_args=connect_args, future=True, **kwargs)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    return _SessionLocal


def init_db() -> None:
    """Create all tables if they don't exist. Used by CLI bootstrap and tests;
    production schema evolution should go through Alembic migrations."""
    Base.metadata.create_all(get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provide a transactional scope around a series of operations."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_engine_for_tests() -> None:
    """Test helper: force re-creation of engine/session factory (e.g. after
    changing GBPLEADGEN_DATABASE_URL between tests)."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None
