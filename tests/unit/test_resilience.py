import pytest

from gbpleadgen.config import get_settings
from gbpleadgen.resilience.circuit_breaker import (
    SearchCircuitOpenError,
    call_through_breaker,
    get_search_circuit_breaker,
    reset_circuit_breaker_for_tests,
)
from gbpleadgen.resilience.retry import (
    BlockPageDetectedError,
    DomNotReadyError,
    NotFoundError,
    RateLimitedError,
    RetryableError,
    classify_playwright_exception,
)


@pytest.fixture(autouse=True)
def _reset_breaker(monkeypatch):
    monkeypatch.setenv("GBPLEADGEN_CIRCUIT_BREAKER_FAIL_MAX", "3")
    get_settings.cache_clear()
    reset_circuit_breaker_for_tests()
    yield
    reset_circuit_breaker_for_tests()
    get_settings.cache_clear()


def test_classify_not_found():
    assert isinstance(classify_playwright_exception(Exception("404 not found")), NotFoundError)


def test_classify_rate_limited():
    assert isinstance(classify_playwright_exception(Exception("HTTP 429 too many requests")), RateLimitedError)


def test_classify_block_page():
    assert isinstance(
        classify_playwright_exception(Exception("captcha challenge detected")), BlockPageDetectedError
    )


def test_classify_timeout():
    assert isinstance(classify_playwright_exception(Exception("Timeout 30000ms exceeded")), DomNotReadyError)


def test_classify_unknown_defaults_to_retryable():
    exc = classify_playwright_exception(Exception("something weird happened"))
    assert type(exc) is RetryableError


def test_circuit_breaker_opens_after_fail_max():
    breaker = get_search_circuit_breaker()
    assert breaker.fail_max == 3

    def _always_fails():
        raise RuntimeError("search failed")

    # First fail_max-1 calls propagate the real error; the call that hits
    # the fail_max-th failure trips the breaker and pybreaker raises
    # CircuitBreakerError from *within* that same call.
    for _ in range(breaker.fail_max - 1):
        with pytest.raises(RuntimeError):
            call_through_breaker(_always_fails)

    with pytest.raises(SearchCircuitOpenError):
        call_through_breaker(_always_fails)

    # Breaker is now open - next call fails fast without invoking the func.
    with pytest.raises(SearchCircuitOpenError):
        call_through_breaker(_always_fails)


def test_circuit_breaker_stays_closed_on_success():
    breaker = get_search_circuit_breaker()
    result = call_through_breaker(lambda: "ok")
    assert result == "ok"
    assert breaker.current_state == "closed"
