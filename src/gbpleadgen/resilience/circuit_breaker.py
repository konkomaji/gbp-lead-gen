"""pybreaker wrapper around the search-page-load step.

If N consecutive searches fail (block page, captcha wall, repeated
timeouts), the breaker opens and the job is marked status="failed" with a
clear error_message instead of hanging or burning through retry budget
against a block that isn't going away.
"""
from __future__ import annotations

import pybreaker

from gbpleadgen.config import get_settings
from gbpleadgen.logging_conf import get_logger

log = get_logger(__name__)


class SearchCircuitOpenError(Exception):
    """Raised when the search circuit breaker is open - caller should stop
    retrying and mark the job failed with a clear message."""


class _LoggingListener(pybreaker.CircuitBreakerListener):
    def state_change(self, cb, old_state, new_state):  # type: ignore[no-untyped-def]
        log.warning(
            "circuit_breaker_state_change",
            extra={"breaker": cb.name, "old_state": old_state.name, "new_state": new_state.name},
        )

    def failure(self, cb, exc):  # type: ignore[no-untyped-def]
        log.warning("circuit_breaker_failure_recorded", extra={"breaker": cb.name, "exception": str(exc)})


_search_breaker: pybreaker.CircuitBreaker | None = None


def get_search_circuit_breaker() -> pybreaker.CircuitBreaker:
    """Lazily-constructed singleton breaker, sized from Settings so tests
    can override GBPLEADGEN_CIRCUIT_BREAKER_FAIL_MAX without a code change."""
    global _search_breaker
    if _search_breaker is None:
        settings = get_settings()
        _search_breaker = pybreaker.CircuitBreaker(
            fail_max=settings.circuit_breaker_fail_max,
            reset_timeout=settings.circuit_breaker_reset_timeout_seconds,
            name="maps_search",
            listeners=[_LoggingListener()],
        )
    return _search_breaker


def reset_circuit_breaker_for_tests() -> None:
    global _search_breaker
    _search_breaker = None


def call_through_breaker(func, *args, **kwargs):  # type: ignore[no-untyped-def]
    """Call sync func(*args, **kwargs) through the search circuit breaker,
    translating pybreaker's CircuitBreakerError into our own
    SearchCircuitOpenError so callers don't need to import pybreaker."""
    breaker = get_search_circuit_breaker()
    try:
        return breaker.call(func, *args, **kwargs)
    except pybreaker.CircuitBreakerError as exc:
        raise SearchCircuitOpenError(
            f"Search circuit breaker is open after {breaker.fail_counter} consecutive failures; "
            f"backing off instead of hammering a likely block page."
        ) from exc


async def call_through_breaker_async(func, *args, **kwargs):  # type: ignore[no-untyped-def]
    """Call async func(*args, **kwargs) through the search circuit breaker
    (pybreaker's native call_async, backed by tornado's coroutine adapter -
    awaitable directly under asyncio), translating CircuitBreakerError into
    our own SearchCircuitOpenError."""
    breaker = get_search_circuit_breaker()
    try:
        return await breaker.call_async(func, *args, **kwargs)
    except pybreaker.CircuitBreakerError as exc:
        raise SearchCircuitOpenError(
            f"Search circuit breaker is open after {breaker.fail_counter} consecutive failures; "
            f"backing off instead of hammering a likely block page."
        ) from exc
