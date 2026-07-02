"""tenacity wrappers distinguishing retryable vs terminal errors.

Retryable: timeouts, HTTP 429, transient "DOM not ready" conditions
(Playwright TimeoutError on selector wait, or our own DomNotReadyError).
Terminal: HTTP 404, explicit block-page detection (BlockPageDetectedError) -
these should fail fast, not burn through retry budget.
"""
from __future__ import annotations

from typing import Callable, TypeVar

from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)
from tenacity.stop import stop_base
from tenacity.wait import wait_base

from gbpleadgen.config import get_settings
from gbpleadgen.logging_conf import get_logger

log = get_logger(__name__)

T = TypeVar("T")


class RetryableError(Exception):
    """Base class for errors worth retrying (timeout, 429, DOM not ready)."""


class TerminalError(Exception):
    """Base class for errors that should NOT be retried (404, block page)."""


class DomNotReadyError(RetryableError):
    """Raised when an expected DOM element never appeared within timeout."""


class RateLimitedError(RetryableError):
    """Raised on HTTP 429 / explicit rate-limit signal."""


class BlockPageDetectedError(TerminalError):
    """Raised when a CAPTCHA/block page is detected. Not retryable - the
    circuit breaker should trip on repeated occurrences of this."""


class NotFoundError(TerminalError):
    """Raised on HTTP 404 / resource confirmed absent."""


def _log_before_sleep(retry_state) -> None:  # type: ignore[no-untyped-def]
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    log.warning(
        "retry_attempt",
        extra={
            "attempt_number": retry_state.attempt_number,
            "exception_type": type(exc).__name__ if exc else None,
            "exception_message": str(exc) if exc else None,
        },
    )


def network_retry(
    stop: stop_base | None = None,
    wait: wait_base | None = None,
) -> Callable:
    """Decorator factory for network-call resilience.

    Retries only on RetryableError subclasses (and Playwright's own
    TimeoutError, imported lazily to avoid a hard dependency for callers
    that don't touch Playwright). TerminalError subclasses propagate
    immediately without retrying.
    """
    settings = get_settings()

    try:
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError
    except ImportError:  # pragma: no cover - playwright always installed in prod
        PlaywrightTimeoutError = RetryableError  # type: ignore[assignment,misc]

    return retry(
        stop=stop or stop_after_attempt(settings.max_retry_attempts),
        wait=wait or wait_exponential_jitter(initial=settings.retry_backoff_multiplier_seconds, max=30),
        retry=retry_if_exception_type((RetryableError, PlaywrightTimeoutError)),
        before_sleep=_log_before_sleep,
        reraise=True,
    )


def classify_playwright_exception(exc: BaseException) -> RetryableError | TerminalError:
    """Best-effort classification of a raw exception into our
    retryable/terminal taxonomy, for call sites that catch broad
    Playwright/network exceptions and need to decide what to do next."""
    message = str(exc).lower()
    if "404" in message or "not found" in message:
        return NotFoundError(str(exc))
    if "429" in message or "too many requests" in message or "rate limit" in message:
        return RateLimitedError(str(exc))
    if "captcha" in message or "unusual traffic" in message or "blocked" in message:
        return BlockPageDetectedError(str(exc))
    if "timeout" in message or "timed out" in message:
        return DomNotReadyError(str(exc))
    # Default to retryable: an unknown transient error is safer to retry
    # a bounded number of times than to silently drop.
    return RetryableError(str(exc))
