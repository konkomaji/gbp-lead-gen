"""Keyword + location search against public/logged-out Google Maps, with
pagination via scroll.

Orchestrates: browser/context lifecycle (browser.py), navigation wrapped in
the search circuit breaker (resilience/circuit_breaker.py), scroll-driven
pagination with retry/backoff on each step (resilience/retry.py), per-batch
HTML capture -> listing_parser.parse_results_feed(), checkpointing every
`checkpoint_batch_size` listings (jobs/checkpoint.py), and dead-letter
logging for scroll batches that exhaust retries (so one bad batch doesn't
kill the whole job - it just contributes zero listings and gets logged).

This module owns the ONLY live-network code path in Phase 1; listing_parser
itself is pure/fixture-testable (see scraper/listing_parser.py docstring).
"""
from __future__ import annotations

import asyncio
from urllib.parse import quote_plus

from playwright.async_api import Page
from sqlalchemy.orm import Session
from tenacity import stop_after_attempt, wait_exponential_jitter

from gbpleadgen.config import get_settings
from gbpleadgen.db.models import ScrapeJob
from gbpleadgen.db.repository import write_dead_letter
from gbpleadgen.jobs.checkpoint import advance_checkpoint, load_checkpoint
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.resilience.circuit_breaker import SearchCircuitOpenError, call_through_breaker_async
from gbpleadgen.resilience.retry import (
    BlockPageDetectedError,
    DomNotReadyError,
    TerminalError,
    classify_playwright_exception,
    network_retry,
)
from gbpleadgen.scraper import selectors as sel
from gbpleadgen.scraper.anti_detection import human_pause, scroll_step_pixels
from gbpleadgen.scraper.listing_parser import parse_results_feed
from gbpleadgen.schemas.models import BusinessSummary

log = get_logger(__name__)

GOOGLE_MAPS_SEARCH_BASE = "https://www.google.com/maps/search/"


def build_search_url(
    query: str,
    location: str = "",
    *,
    center: tuple[float, float] | None = None,
    zoom: float = 14.0,
) -> str:
    """Build a properly URL-encoded Google Maps search URL from a free-text
    query and location, joined with a literal '+' per the plan's spec
    (`.../maps/search/{query}+{location}`). Each part is percent-encoded
    with quote_plus (spaces within a part become '+' too, matching Google's
    own URL convention for Maps search paths) before being joined.

    `center` adds geo-biasing for geo_grid.py's rank-tracking scans: Google
    Maps search URLs accept a trailing `/@{lat},{lng},{zoom}z` viewport
    segment that biases (in practice, centers) results on that point. When
    `center` is given, `location` is optional free text appended before the
    `@lat,lng` segment (may be left blank - a grid point's coordinates
    alone are usually a strong enough signal)."""
    query_enc = quote_plus(query.strip())
    if center is not None:
        lat, lng = center
        if location.strip():
            location_enc = quote_plus(location.strip())
            return f"{GOOGLE_MAPS_SEARCH_BASE}{query_enc}+{location_enc}/@{lat},{lng},{zoom}z"
        return f"{GOOGLE_MAPS_SEARCH_BASE}{query_enc}/@{lat},{lng},{zoom}z"
    location_enc = quote_plus(location.strip())
    return f"{GOOGLE_MAPS_SEARCH_BASE}{query_enc}+{location_enc}"


async def _wait_for_results_feed(page: Page) -> None:
    """Wait for the results panel to appear, trying each selector in
    selectors.RESULTS_FEED_SELECTORS in order. Raises DomNotReadyError
    (retryable) if none appear within the page timeout."""
    settings = get_settings()
    last_exc: Exception | None = None
    for css in sel.RESULTS_FEED_SELECTORS:
        try:
            await page.wait_for_selector(css, timeout=settings.page_timeout_ms)
            return
        except Exception as exc:  # PlaywrightTimeoutError et al.
            last_exc = exc
            continue
    raise DomNotReadyError(f"Results feed never appeared (tried {len(sel.RESULTS_FEED_SELECTORS)} selectors)") from last_exc


async def _navigate_to_search(page: Page, url: str) -> None:
    """The single step wrapped by the circuit breaker: if this fails N
    consecutive times across calls, the breaker opens and the whole job
    fails fast with a clear error_message instead of retrying forever."""
    settings = get_settings()
    response = await page.goto(url, timeout=settings.page_timeout_ms, wait_until="domcontentloaded")
    if response is not None and response.status == 404:
        from gbpleadgen.resilience.retry import NotFoundError

        raise NotFoundError(f"Search URL returned 404: {url}")
    await _wait_for_results_feed(page)

    html = await page.content()
    from gbpleadgen.scraper.listing_parser import detect_block_page

    if detect_block_page(html):
        raise BlockPageDetectedError("Block page / CAPTCHA detected immediately after navigation")


@network_retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=1.0, max=15))
async def _navigate_with_retry(page: Page, url: str) -> None:
    try:
        await _navigate_to_search(page, url)
    except TerminalError:
        raise
    except Exception as exc:
        raise classify_playwright_exception(exc) from exc


async def navigate_to_search_via_breaker(page: Page, url: str) -> None:
    """Public entry point: navigation + first-load wait, wrapped in both
    retry (transient failures, handled inside _navigate_with_retry) and the
    circuit breaker (sustained failures -> fail the whole job fast instead
    of retrying forever against a block page)."""
    await call_through_breaker_async(_navigate_with_retry, page, url)


@network_retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=0.5, max=8))
async def _scroll_feed_once(page: Page) -> None:
    """One scroll step within the results feed, wrapped in retry since a
    transient DOM-not-ready (feed re-rendering mid-scroll) is common and
    should not abort the whole scrape."""
    settings = get_settings()
    feed_selector = None
    for css in sel.RESULTS_FEED_SELECTORS:
        if await page.locator(css).count() > 0:
            feed_selector = css
            break
    if feed_selector is None:
        raise DomNotReadyError("Results feed disappeared during scroll")

    try:
        await page.locator(feed_selector).first.evaluate(
            "(el, dy) => el.scrollBy(0, dy)", scroll_step_pixels()
        )
    except Exception as exc:
        raise classify_playwright_exception(exc) from exc
    await human_pause()
    # Give lazy-loaded cards a moment to attach before the next HTML capture.
    await page.wait_for_timeout(min(500, settings.page_timeout_ms))


async def _capture_feed_html(page: Page) -> str:
    for css in sel.RESULTS_FEED_SELECTORS:
        locator = page.locator(css)
        if await locator.count() > 0:
            return await locator.first.evaluate("el => el.outerHTML")
    # Fall back to full page content if the feed container itself can't be
    # located directly (listing_parser.parse_results_feed also has its own
    # document-wide fallback).
    return await page.content()


async def run_keyword_search(
    session: Session,
    job: ScrapeJob,
    *,
    page: Page,
    query: str,
    location: str,
    max_results: int,
) -> list[BusinessSummary]:
    """Full scrape orchestration for a single keyword_search job: navigate,
    scroll-paginate up to max_results, parse each batch, checkpoint every
    `checkpoint_batch_size` listings, dead-letter any batch whose retries
    are exhausted (job still completes with partial results).

    Returns the deduplicated list of BusinessSummary extracted. Caller
    (cli/main.py) is responsible for persisting them via db/repository.py
    and marking the job completed/failed.
    """
    settings = get_settings()
    checkpoint = load_checkpoint(job)
    seen_place_ids: set[str] = set(checkpoint.seen_place_ids)
    collected: list[BusinessSummary] = []
    collected_by_key: dict[str, BusinessSummary] = {}

    url = build_search_url(query, location)
    log.info("scrape_navigating", extra={"job_id": job.id, "url": url})

    try:
        await navigate_to_search_via_breaker(page, url)
    except SearchCircuitOpenError as exc:
        log.error("scrape_circuit_open", extra={"job_id": job.id, "error": str(exc)})
        raise
    except TerminalError as exc:
        log.error("scrape_terminal_navigation_error", extra={"job_id": job.id, "error": str(exc)})
        raise

    max_scroll_attempts = max(20, (max_results // 5) + 10)
    since_checkpoint = 0

    for attempt in range(max_scroll_attempts):
        if len(collected_by_key) >= max_results:
            break
        try:
            html = await _capture_feed_html(page)
            batch = parse_results_feed(html)
        except BlockPageDetectedError as exc:
            log.error("scrape_block_page_detected", extra={"job_id": job.id, "scroll_attempt": attempt})
            raise
        except Exception as exc:
            classified = classify_playwright_exception(exc)
            log.warning(
                "scroll_batch_failed",
                extra={"job_id": job.id, "scroll_attempt": attempt, "error": str(classified)},
            )
            write_dead_letter(
                session,
                scrape_job_id=job.id,
                item_context={"scroll_attempt": attempt, "url": url},
                failure_reason=str(classified),
                attempt_count=1,
            )
            batch = []

        new_ids: list[str] = []
        for summary in batch:
            key = summary.place_id or summary.content_hash or summary.name
            if key in collected_by_key or key in seen_place_ids:
                continue
            collected_by_key[key] = summary
            collected.append(summary)
            if summary.place_id:
                new_ids.append(summary.place_id)
                seen_place_ids.add(summary.place_id)
            since_checkpoint += 1

        if since_checkpoint >= settings.checkpoint_batch_size:
            checkpoint = advance_checkpoint(
                session, job, checkpoint, new_place_ids=new_ids, scroll_position=attempt
            )
            since_checkpoint = 0

        if len(collected_by_key) >= max_results:
            break

        try:
            await _scroll_feed_once(page)
        except TerminalError:
            log.warning("scroll_terminated_by_terminal_error", extra={"job_id": job.id})
            break
        except DomNotReadyError:
            log.warning("scroll_stopped_feed_not_ready", extra={"job_id": job.id, "scroll_attempt": attempt})
            break

    # Final checkpoint flush for anything collected since the last save.
    if since_checkpoint > 0:
        advance_checkpoint(session, job, checkpoint, new_place_ids=[], scroll_position=max_scroll_attempts)

    return collected[:max_results]


async def search_near_point(
    page: Page,
    *,
    query: str,
    center: tuple[float, float],
    max_results: int,
    zoom: float = 14.0,
) -> list[BusinessSummary]:
    """Single-shot, geo-biased search for one geo-grid point (see
    scraper/geo_grid.py's run_geo_grid_scan). Unlike run_keyword_search this
    does NOT checkpoint against a ScrapeJob - a geo-grid scan makes many
    short-lived searches (one per grid point) rather than one long
    paginated scrape, so seen-place-id dedup is scoped to this single call
    only (carrying it across points via the job's checkpoint would make a
    business found at an earlier point invisible - and therefore
    unrankable - at every later point).

    Reuses the same navigate-through-breaker, block-page-detection, and
    feed-parsing pipeline as run_keyword_search, so a geo-grid scan gets
    identical resilience guarantees without duplicating that logic.
    """
    url = build_search_url(query, location="", center=center, zoom=zoom)
    await navigate_to_search_via_breaker(page, url)

    collected: list[BusinessSummary] = []
    seen_keys: set[str] = set()
    max_scroll_attempts = max(3, (max_results // 5) + 2)

    for _ in range(max_scroll_attempts):
        if len(collected) >= max_results:
            break

        html = await _capture_feed_html(page)
        batch = parse_results_feed(html)  # raises BlockPageDetectedError - propagates to caller
        for summary in batch:
            key = summary.place_id or summary.content_hash or summary.name
            if key in seen_keys:
                continue
            seen_keys.add(key)
            collected.append(summary)

        if len(collected) >= max_results:
            break

        try:
            await _scroll_feed_once(page)
        except TerminalError:
            break
        except DomNotReadyError:
            break

    return collected[:max_results]
