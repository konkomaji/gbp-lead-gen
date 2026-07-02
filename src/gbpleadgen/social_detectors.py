"""Social presence detection: does a business's website link out to a
Facebook or Instagram page? A weak-signal proxy for "how much digital
footprint does this business already have" (feeds digital_presence.py).

Detection is deliberately dumb - anchor href scanning, no login/API calls -
because most agency prospects link their socials from the homepage footer
or header, and anything fancier (crawling multiple pages, following
redirects through Facebook's own auth wall) is not worth the request budget
for a Phase 2 signal.
"""
from __future__ import annotations

import urllib.request
from urllib.error import HTTPError, URLError

from bs4 import BeautifulSoup
from tenacity import stop_after_attempt, wait_exponential_jitter

from gbpleadgen.logging_conf import get_logger
from gbpleadgen.resilience.retry import (
    DomNotReadyError,
    NotFoundError,
    RateLimitedError,
    RetryableError,
    TerminalError,
    network_retry,
)

log = get_logger(__name__)

FETCH_TIMEOUT_SECONDS = 10
USER_AGENT = "Mozilla/5.0 (compatible; gbpleadgen-lead-scoring/1.0)"

FACEBOOK_HOST_MARKER = "facebook.com"
INSTAGRAM_HOST_MARKER = "instagram.com"


def detect_social_links(html: str) -> dict:
    """Pure parse: scan every anchor href for a facebook.com / instagram.com
    outbound link. Returns the first match of each kind found in document
    order. No network calls - safe to unit test with inline HTML."""
    result = {
        "has_facebook": False,
        "facebook_url": None,
        "has_instagram": False,
        "instagram_url": None,
    }
    if not html:
        return result

    soup = BeautifulSoup(html, "lxml")
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if not href:
            continue
        lowered = href.lower()
        if not result["has_facebook"] and FACEBOOK_HOST_MARKER in lowered:
            result["has_facebook"] = True
            result["facebook_url"] = href
        if not result["has_instagram"] and INSTAGRAM_HOST_MARKER in lowered:
            result["has_instagram"] = True
            result["instagram_url"] = href
        if result["has_facebook"] and result["has_instagram"]:
            break

    return result


def _classify_fetch_exception(exc: BaseException) -> RetryableError | TerminalError:
    if isinstance(exc, HTTPError):
        if exc.code == 404:
            return NotFoundError(str(exc))
        if exc.code == 429:
            return RateLimitedError(str(exc))
        if exc.code >= 500:
            return RetryableError(str(exc))
        return TerminalError(str(exc))
    if isinstance(exc, URLError):
        return RetryableError(str(exc))
    return RetryableError(str(exc))


@network_retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=1.0, max=10))
def _fetch_html_sync(website_url: str) -> str:
    """Blocking HTML fetch via stdlib urllib - no new HTTP client dependency
    needed for a single homepage GET. Raises RetryableError/TerminalError
    subclasses per the resilience taxonomy so network_retry can act on it."""
    request = urllib.request.Request(website_url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset, errors="replace")
    except (HTTPError, URLError) as exc:
        raise _classify_fetch_exception(exc) from exc
    except TimeoutError as exc:
        raise DomNotReadyError(str(exc)) from exc


async def fetch_social_signals(website_url: str | None) -> dict:
    """Async wrapper: fetch the business homepage and detect social links.
    website_url=None (no site on the listing) short-circuits to an
    all-false/None result without making a request."""
    if not website_url:
        return {
            "has_facebook": False,
            "facebook_url": None,
            "has_instagram": False,
            "instagram_url": None,
        }

    import asyncio

    try:
        html = await asyncio.to_thread(_fetch_html_sync, website_url)
    except TerminalError as exc:
        log.warning("social_fetch_terminal_error", extra={"website_url": website_url, "error": str(exc)})
        return {
            "has_facebook": False,
            "facebook_url": None,
            "has_instagram": False,
            "instagram_url": None,
        }
    except Exception as exc:  # noqa: BLE001 - last-resort guard, this is a best-effort signal
        log.warning("social_fetch_failed", extra={"website_url": website_url, "error": str(exc)})
        return {
            "has_facebook": False,
            "facebook_url": None,
            "has_instagram": False,
            "instagram_url": None,
        }

    return detect_social_links(html)
