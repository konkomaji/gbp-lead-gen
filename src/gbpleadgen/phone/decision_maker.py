"""Contact-page phone discovery with decision-maker confidence tagging.

A generic "business_frontdesk" number is worth far less to an agency
prospecting workflow than a number sitting next to "Owner: ..." or
"Contact our Director" on a business's own contact/about page - this module
extracts phone candidates from that page's HTML and tags each one with a
role_tag + confidence_score so downstream scoring (Phase 2/3) can prioritize
outreach to the higher-value number.

Design mirrors scraper/listing_parser.py: extract_phones_from_html() is a
pure function operating on a plain HTML string via BeautifulSoup (unit
testable against inline HTML fixtures, zero network dependency), while
fetch_contact_page_phones() is the thin Playwright-facing glue that walks a
handful of likely contact-ish paths and feeds each page's HTML into the pure
function.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from playwright.async_api import Page
from tenacity import stop_after_attempt, wait_exponential_jitter

from gbpleadgen.config import get_settings
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.phone.normalize import normalize_phone
from gbpleadgen.resilience.retry import (
    NotFoundError,
    TerminalError,
    classify_playwright_exception,
    network_retry,
)

log = get_logger(__name__)

# Loose enough to catch "+91 98300 12345", "033-2461-2345", "(033) 2461 2345",
# etc. - deliberately over-permissive at the regex stage; the real filtering
# happens via normalize_phone()'s is_valid_number check below, which rejects
# random digit runs (dates, prices, PIN codes) that happen to match the shape.
_PHONE_CANDIDATE_RE = re.compile(r"(\+?\d[\d\-\s().]{6,16}\d)")
_MIN_CANDIDATE_DIGITS = 8
_MAX_CANDIDATE_DIGITS = 13

# How many characters of surrounding text to keep as context / scan for a
# decision-maker keyword near a regex-matched phone number.
_CONTEXT_WINDOW_CHARS = 80

_DECISION_MAKER_KEYWORDS = (
    "owner", "proprietor", "director", "manager", "founder", "ceo",
)

# Keyword-proximity -> confidence buckets (character distance between the
# phone's position and the nearest decision-maker keyword in its context).
_CLOSE_KEYWORD_DISTANCE = 20
_MEDIUM_KEYWORD_DISTANCE = 50
_CONFIDENCE_DECISION_MAKER_CLOSE = 0.9
_CONFIDENCE_DECISION_MAKER_MEDIUM = 0.8
_CONFIDENCE_DECISION_MAKER_FAR = 0.7
_CONFIDENCE_FRONTDESK = 0.4

# Contact-ish paths tried in priority order; "" means "the URL passed in,
# unmodified" (i.e. the homepage itself), tried last as a fallback.
CONTACT_PAGE_PATHS: tuple[str, ...] = ("/contact", "/contact-us", "/about", "")


def _score_role(context: str, anchor_pos: int) -> tuple[str, float]:
    """Classify a phone candidate as decision_maker vs business_frontdesk
    based on proximity of a decision-maker keyword within its context
    window. anchor_pos is the phone's approximate character offset inside
    `context`, used to measure keyword distance."""
    lowered = context.lower()
    best_distance: int | None = None
    for keyword in _DECISION_MAKER_KEYWORDS:
        start = 0
        while True:
            found = lowered.find(keyword, start)
            if found == -1:
                break
            distance = abs(found - anchor_pos)
            if best_distance is None or distance < best_distance:
                best_distance = distance
            start = found + 1

    if best_distance is None:
        return "business_frontdesk", _CONFIDENCE_FRONTDESK
    if best_distance <= _CLOSE_KEYWORD_DISTANCE:
        return "decision_maker", _CONFIDENCE_DECISION_MAKER_CLOSE
    if best_distance <= _MEDIUM_KEYWORD_DISTANCE:
        return "decision_maker", _CONFIDENCE_DECISION_MAKER_MEDIUM
    return "decision_maker", _CONFIDENCE_DECISION_MAKER_FAR


def _candidates_from_text(text: str) -> list[tuple[str, str, int]]:
    """Regex scan of plain page text. Returns (raw_phone, context,
    anchor_pos_within_context) tuples."""
    candidates: list[tuple[str, str, int]] = []
    for match in _PHONE_CANDIDATE_RE.finditer(text):
        raw = match.group(1)
        digit_count = sum(ch.isdigit() for ch in raw)
        if digit_count < _MIN_CANDIDATE_DIGITS or digit_count > _MAX_CANDIDATE_DIGITS:
            continue
        window_start = max(0, match.start() - _CONTEXT_WINDOW_CHARS)
        window_end = min(len(text), match.end() + _CONTEXT_WINDOW_CHARS)
        context = text[window_start:window_end]
        anchor_pos = match.start() - window_start
        candidates.append((raw, context, anchor_pos))
    return candidates


def _candidates_from_tel_links(soup: BeautifulSoup) -> list[tuple[str, str, int]]:
    """<a href="tel:...">Call Us</a> links carry the number in the href even
    when the visible text doesn't show it - pull those out separately since
    the text-scan regex would otherwise miss them entirely."""
    candidates: list[tuple[str, str, int]] = []
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"])
        if not href.lower().startswith("tel:"):
            continue
        raw = href.split(":", 1)[1]
        block = anchor.find_parent(["p", "li", "div", "td", "section", "header", "footer"]) or anchor
        context = block.get_text(" ", strip=True)
        anchor_text = anchor.get_text(strip=True)
        anchor_pos = context.find(anchor_text) if anchor_text else -1
        if anchor_pos == -1:
            anchor_pos = len(context) // 2
        candidates.append((raw, context, anchor_pos))
    return candidates


def extract_phones_from_html(html: str, page_url: str) -> list[dict]:
    """Pure extraction: parse `html`, find phone-like candidates (regex scan
    of visible text + tel: links), normalize each via normalize_phone(),
    drop anything that fails to normalize to a plausible number, and tag the
    survivors with a role_tag/confidence_score. Deduplicates by phone_e164,
    keeping the highest-confidence entry when the same number shows up more
    than once on the page.

    Each returned dict matches the business_phones columns: phone_e164,
    phone_type, source, role_tag, confidence_score, extracted_context.
    """
    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")
    text = soup.get_text(" ", strip=False)

    raw_candidates = _candidates_from_text(text) + _candidates_from_tel_links(soup)

    results_by_e164: dict[str, dict] = {}
    for raw, context, anchor_pos in raw_candidates:
        phone_e164, phone_type = normalize_phone(raw)
        if not phone_e164:
            log.debug("phone_candidate_rejected", extra={"raw": raw, "page_url": page_url})
            continue

        role_tag, confidence_score = _score_role(context, anchor_pos)
        entry = {
            "phone_e164": phone_e164,
            "phone_type": phone_type,
            "source": "website_contact_page",
            "role_tag": role_tag,
            "confidence_score": confidence_score,
            "extracted_context": context.strip(),
        }

        existing = results_by_e164.get(phone_e164)
        if existing is None or entry["confidence_score"] > existing["confidence_score"]:
            results_by_e164[phone_e164] = entry

    return list(results_by_e164.values())


@network_retry(stop=stop_after_attempt(2), wait=wait_exponential_jitter(initial=0.5, max=8))
async def _fetch_page_html(page: Page, url: str) -> str:
    settings = get_settings()
    try:
        response = await page.goto(url, timeout=settings.page_timeout_ms, wait_until="domcontentloaded")
    except Exception as exc:  # Playwright TimeoutError et al.
        raise classify_playwright_exception(exc) from exc
    if response is not None and response.status == 404:
        raise NotFoundError(f"Contact-page candidate returned 404: {url}")
    return await page.content()


async def fetch_contact_page_phones(page: Page, website_url: str) -> list[dict]:
    """Best-effort phone discovery on a business's own website: try each
    path in CONTACT_PAGE_PATHS (contact-ish pages first, homepage as the
    final fallback), stopping at the first page that yields any phone
    candidates. A single unreachable path (404, timeout, dead site) must not
    abort discovery on the others, so failures are logged and swallowed
    per-path rather than raised."""
    if not website_url:
        return []

    for path in CONTACT_PAGE_PATHS:
        candidate_url = urljoin(website_url, path) if path else website_url
        try:
            html = await _fetch_page_html(page, candidate_url)
        except TerminalError as exc:
            log.info("contact_page_unreachable", extra={"url": candidate_url, "error": str(exc)})
            continue
        except Exception as exc:  # retries already exhausted by network_retry
            log.warning("contact_page_fetch_failed", extra={"url": candidate_url, "error": str(exc)})
            continue

        phones = extract_phones_from_html(html, candidate_url)
        if phones:
            return phones

    return []
