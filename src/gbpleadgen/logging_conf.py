"""Structured logging setup: stdlib logging + JSON formatter, with
job_id / workspace_id context threaded through every record via a
contextvars-backed logging.Filter.

Usage:
    from gbpleadgen.logging_conf import configure_logging, get_logger, log_context
    configure_logging()
    log = get_logger(__name__)
    with log_context(job_id="abc", workspace_id="ws1"):
        log.info("scrape_started", extra={"query": "restaurant"})
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, Iterator

_job_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("job_id", default=None)
_workspace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("workspace_id", default=None)

_RESERVED_LOG_RECORD_ATTRS = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "taskName",
}


class ContextFilter(logging.Filter):
    """Injects job_id / workspace_id from contextvars onto every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.job_id = _job_id_var.get()
        record.workspace_id = _workspace_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "job_id": getattr(record, "job_id", None),
            "workspace_id": getattr(record, "workspace_id", None),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED_LOG_RECORD_ATTRS and key not in payload and not key.startswith("_"):
                try:
                    json.dumps(value)
                    payload[key] = value
                except TypeError:
                    payload[key] = repr(value)
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        job_id = getattr(record, "job_id", None)
        workspace_id = getattr(record, "workspace_id", None)
        ctx = ""
        if job_id or workspace_id:
            ctx = f" [job={job_id} ws={workspace_id}]"
        base = f"{self.formatTime(record, '%Y-%m-%d %H:%M:%S')} {record.levelname:<8}{ctx} {record.name}: {record.getMessage()}"
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


_configured = False


def configure_logging(level: str | None = None, fmt: str | None = None) -> None:
    """Idempotent logging configuration. Reads from Settings if args omitted."""
    global _configured
    from gbpleadgen.config import get_settings

    settings = get_settings()
    level = level or settings.log_level
    fmt = fmt or settings.log_format

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # Clear any pre-existing handlers to keep this idempotent across re-configuration.
    for h in list(root.handlers):
        root.removeHandler(h)

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.addFilter(ContextFilter())
    handler.setFormatter(JsonFormatter() if fmt == "json" else ConsoleFormatter())
    root.addHandler(handler)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    if not _configured:
        configure_logging()
    return logging.getLogger(name)


@contextlib.contextmanager
def log_context(job_id: str | None = None, workspace_id: str | None = None) -> Iterator[None]:
    """Context manager that sets job_id/workspace_id for all log records emitted within."""
    job_token = _job_id_var.set(job_id) if job_id is not None else None
    ws_token = _workspace_id_var.set(workspace_id) if workspace_id is not None else None
    try:
        yield
    finally:
        if job_token is not None:
            _job_id_var.reset(job_token)
        if ws_token is not None:
            _workspace_id_var.reset(ws_token)
