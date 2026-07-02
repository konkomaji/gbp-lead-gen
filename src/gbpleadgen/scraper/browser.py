"""Playwright browser/context lifecycle management with best-effort stealth.

Stealth here means: override navigator.webdriver (the most common headless
detection flag), use a realistic rotating viewport/UA, and disable a couple
of automation-only browser flags. This is NOT a CAPTCHA/bot-detection
bypass - if Google serves a block page anyway, listing_parser/selectors
detect it and the circuit breaker takes over (see resilience/circuit_breaker.py).
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from gbpleadgen.config import get_settings
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.scraper.anti_detection import pick_user_agent, pick_viewport
from gbpleadgen.scraper.proxy_pool import ProxyPool

log = get_logger(__name__)

# Injected before any page script runs. Overrides the most common headless
# fingerprinting signal (navigator.webdriver === true).
STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = window.chrome || { runtime: {} };
Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
"""

# Launch args that reduce obvious automation fingerprints without attempting
# to defeat server-side bot detection.
LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
]


@asynccontextmanager
async def launch_browser(headless: bool | None = None) -> AsyncIterator[Browser]:
    settings = get_settings()
    effective_headless = settings.headless if headless is None else headless
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=effective_headless, args=LAUNCH_ARGS)
        log.info("browser_launched", extra={"headless": effective_headless})
        try:
            yield browser
        finally:
            await browser.close()
            log.info("browser_closed")


@asynccontextmanager
async def new_stealth_context(
    browser: Browser,
    proxy_pool: ProxyPool | None = None,
) -> AsyncIterator[tuple[BrowserContext, str | None]]:
    """Create a fresh browser context with rotated UA/viewport and the
    stealth init script applied. Returns (context, proxy_url_used) so the
    caller can report success/failure back to the proxy pool."""
    settings = get_settings()
    proxy_url = proxy_pool.get_proxy() if proxy_pool else None

    context_kwargs: dict = {
        "user_agent": pick_user_agent(),
        "viewport": pick_viewport(),
        "locale": "en-IN",
        "timezone_id": "Asia/Kolkata",
    }
    if proxy_url:
        context_kwargs["proxy"] = {"server": proxy_url}

    context = await browser.new_context(**context_kwargs)
    context.set_default_timeout(settings.page_timeout_ms)
    await context.add_init_script(STEALTH_INIT_SCRIPT)
    try:
        yield context, proxy_url
    finally:
        await context.close()


async def new_page(context: BrowserContext) -> Page:
    return await context.new_page()
