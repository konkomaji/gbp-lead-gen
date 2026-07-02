"""Per-listing DOM extraction using selectors.py's multi-selector fallback
pattern.

Design note (important for testability): the core extraction functions in
this module operate on plain HTML strings via BeautifulSoup, NOT on a live
Playwright Page/ElementHandle. This means listing_parser.py can be unit
tested against saved HTML fixtures (tests/fixtures/) with zero network or
browser dependency. The Playwright-facing glue (grabbing a card's
outerHTML / the full results-feed HTML) lives in maps_search.py, which
calls into these pure functions.

Every field lookup tries its selector list in order (see selectors.py):
a miss on selector[0] logs a warning and tries selector[1], etc. Total
failure on a field never raises - it just leaves that field None and logs
a warning, so one bad field doesn't kill extraction of the rest of the
listing.
"""
from __future__ import annotations

import re
from urllib.parse import unquote

from bs4 import BeautifulSoup
from bs4.element import Tag

from gbpleadgen.logging_conf import get_logger
from gbpleadgen.scraper import selectors as sel
from gbpleadgen.scraper.address_parser import parse_address
from gbpleadgen.schemas.models import BusinessSummary

log = get_logger(__name__)

_RATING_NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?)")
_REVIEW_COUNT_RE = re.compile(r"([\d,]+)\s*review", re.IGNORECASE)
_PHOTO_COUNT_RE = re.compile(r"([\d,]+)\s*photo", re.IGNORECASE)
_CID_RE = re.compile(r"[!&]1s(0x[0-9a-fA-F]+:0x[0-9a-fA-F]+)")
_FTID_RE = re.compile(r"ftid=([^&]+)")


def _try_selectors(card: Tag, selector_list: list[str], field_name: str) -> Tag | None:
    """Try each CSS selector in order against `card`. Returns the first
    match, or None (with a warning log) if every selector misses."""
    for i, css in enumerate(selector_list):
        try:
            found = card.select_one(css)
        except Exception as exc:  # malformed/unsupported selector - keep going
            log.warning(
                "selector_error",
                extra={"field": field_name, "selector": css, "index": i, "error": str(exc)},
            )
            continue
        if found is not None:
            if i > 0:
                log.warning(
                    "selector_fallback_used",
                    extra={"field": field_name, "selector_index": i, "selector": css},
                )
            return found
        log.debug("selector_miss", extra={"field": field_name, "selector": css, "index": i})
    log.warning("selector_all_missed", extra={"field": field_name, "selectors_tried": len(selector_list)})
    return None


def _text_or_none(tag: Tag | None) -> str | None:
    if tag is None:
        return None
    text = tag.get_text(strip=True)
    return text or None


def extract_place_id(card: Tag) -> str | None:
    """Best-effort place identifier extraction from the listing's href.
    Google Maps embeds either a CID (customer id, hex pair after !1s) or an
    ftid parameter in the place URL; we prefer CID, fall back to ftid, and
    finally fall back to the raw href itself as a last-resort stable-ish key."""
    link = _try_selectors(card, sel.PLACE_LINK_SELECTORS, "place_id_link")
    if link is None:
        return None
    href = link.get("href")
    if not href:
        return None
    href = unquote(str(href))
    cid_match = _CID_RE.search(href)
    if cid_match:
        return cid_match.group(1)
    ftid_match = _FTID_RE.search(href)
    if ftid_match:
        return ftid_match.group(1)
    return href


def extract_name(card: Tag) -> str | None:
    tag = _try_selectors(card, sel.NAME_SELECTORS, "name")
    if tag is None:
        return None
    text = _text_or_none(tag)
    if text:
        return text
    # aria-label fallback (e.g. on the <a class="hfpxzc"> link itself)
    aria = tag.get("aria-label")
    return str(aria) if aria else None


def extract_category(card: Tag) -> str | None:
    tag = _try_selectors(card, sel.CATEGORY_SELECTORS, "category")
    return _text_or_none(tag)


def extract_address_raw(card: Tag) -> str | None:
    tag = _try_selectors(card, sel.ADDRESS_SELECTORS, "address")
    return _text_or_none(tag)


def extract_phone_raw(card: Tag) -> str | None:
    tag = _try_selectors(card, sel.PHONE_SELECTORS, "phone")
    text = _text_or_none(tag)
    if text and not re.search(r"\d", text):
        # Selector matched something that isn't actually a phone number
        # (e.g. picked up the address span by mistake) - discard.
        return None
    return text


def extract_website(card: Tag) -> str | None:
    tag = _try_selectors(card, sel.WEBSITE_SELECTORS, "website")
    if tag is None:
        return None
    href = tag.get("href")
    return str(href) if href else None


def extract_rating(card: Tag) -> float | None:
    tag = _try_selectors(card, sel.RATING_SELECTORS, "rating")
    text = _text_or_none(tag) or (str(tag.get("aria-label")) if tag is not None else None)
    if not text:
        return None
    match = _RATING_NUMBER_RE.search(text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def extract_review_count(card: Tag) -> int | None:
    tag = _try_selectors(card, sel.REVIEW_COUNT_SELECTORS, "review_count")
    text = _text_or_none(tag) or (str(tag.get("aria-label")) if tag is not None else None)
    if not text:
        return None
    match = _REVIEW_COUNT_RE.search(text) or _RATING_NUMBER_RE.search(text.replace(",", ""))
    if not match:
        return None
    digits = match.group(1).replace(",", "")
    try:
        return int(digits)
    except ValueError:
        return None


def extract_claimed(card: Tag) -> bool | None:
    """Google shows a literal 'Claim this business' prompt on unclaimed
    listings; presence of that text is a strong unclaimed signal. Absence
    is treated as "likely claimed" but reported as True only when we can't
    find the prompt AND we found other listing details (weak positive
    signal, not certain) - Phase 1 keeps this conservative and returns
    None when genuinely undeterminable."""
    text = card.get_text(" ", strip=True).lower()
    if "claim this business" in text:
        return False
    return None


def extract_photo_count(card: Tag) -> int | None:
    tag = _try_selectors(card, sel.PHOTO_COUNT_SELECTORS, "photo_count")
    text = _text_or_none(tag) or (str(tag.get("aria-label")) if tag is not None else None)
    if not text:
        return None
    match = _PHOTO_COUNT_RE.search(text)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def detect_block_page(html: str) -> bool:
    """Scan raw page HTML for known block-page/CAPTCHA text signals. Used
    by maps_search.py to raise BlockPageDetectedError (terminal, trips the
    circuit breaker) instead of silently returning an empty result set."""
    lowered = html.lower()
    return any(signal in lowered for signal in sel.BLOCK_PAGE_TEXT_SIGNALS)


def parse_listing_card(card_html: str) -> BusinessSummary | None:
    """Parse a single result-card's HTML into a BusinessSummary.

    Returns None only if the name field (the one truly required field)
    could not be extracted at all - every other field degrades gracefully
    to None rather than aborting the whole listing.
    """
    soup = BeautifulSoup(card_html, "lxml")
    card = soup.find(True)  # root element of the fragment
    if card is None:
        log.warning("listing_card_empty_fragment")
        return None

    name = extract_name(card)
    if not name:
        log.warning("listing_card_missing_name", extra={"html_snippet": card_html[:200]})
        return None

    address_raw = extract_address_raw(card)
    parsed_address = parse_address(address_raw)

    summary = BusinessSummary(
        place_id=extract_place_id(card),
        name=name,
        category_raw=extract_category(card),
        address_raw=parsed_address.raw or None,
        address_pin_code=parsed_address.pin_code,
        address_district=parsed_address.district,
        address_city=parsed_address.city,
        address_state=parsed_address.state,
        phone_raw=extract_phone_raw(card),
        website=extract_website(card),
        rating=extract_rating(card),
        review_count=extract_review_count(card),
        claimed=extract_claimed(card),
        photo_count=extract_photo_count(card),
    )
    return summary


def parse_results_feed(feed_html: str) -> list[BusinessSummary]:
    """Parse a full results-feed HTML blob into a list of BusinessSummary,
    one per result card found. Cards that fail to yield even a name are
    skipped (and logged) rather than aborting the whole feed - this mirrors
    the "one bad listing doesn't kill the batch" resilience requirement at
    the parsing layer (the job-level dead-letter queue handles the
    network/retry-exhaustion case; this handles the pure-parsing case)."""
    if detect_block_page(feed_html):
        from gbpleadgen.resilience.retry import BlockPageDetectedError

        raise BlockPageDetectedError("Block page / CAPTCHA text detected in results feed HTML")

    soup = BeautifulSoup(feed_html, "lxml")
    feed = None
    for css in sel.RESULTS_FEED_SELECTORS:
        feed = soup.select_one(css)
        if feed is not None:
            break
    if feed is None:
        log.warning("results_feed_not_found", extra={"selectors_tried": sel.RESULTS_FEED_SELECTORS})
        feed = soup  # fall back to scanning the whole document for cards

    cards: list[Tag] = []
    for css in sel.RESULT_CARD_SELECTORS:
        found = feed.select(css)
        if found:
            cards = found
            break

    results: list[BusinessSummary] = []
    for card in cards:
        try:
            summary = parse_listing_card(str(card))
        except Exception as exc:  # defensive: one malformed card must not kill the batch
            log.warning("listing_card_parse_failed", extra={"error": str(exc)})
            continue
        if summary is not None:
            results.append(summary)
    return results
