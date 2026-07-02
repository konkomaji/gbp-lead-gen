"""Centralized CSS/XPath selectors for Google Maps listing extraction.

Every field is a LIST of selectors, tried in order. When Google changes a
class name (which happens often - these are unstable, unversioned,
obfuscated classes), the parser falls through to selector[1], [2], etc.
before giving up on that field. A miss on selector[0] is logged as a
warning (selector_miss); total failure on a field leaves it null and logs
a warning - it never kills the whole listing extraction.

Selectors here target the DOM shape of the logged-out Google Maps search
results feed as of 2024-2025 (role="feed" results panel, role="article"
result cards, jsaction-based detail panels). Because this DOM is unstable
by design, favor resilient attribute-based / role-based / text-pattern
selectors over brittle generated class names wherever possible.
"""
from __future__ import annotations

# The scrollable results feed container (left panel in search results).
RESULTS_FEED_SELECTORS: list[str] = [
    'div[role="feed"]',
    'div[aria-label*="Results for"]',
    "div.m6QErb[aria-label]",
]

# Individual result "card" within the feed.
RESULT_CARD_SELECTORS: list[str] = [
    'div[role="feed"] > div > div[jsaction]',
    "a.hfpxzc",
    "div.Nv2PK",
]

# --- Per-field selectors, scoped to a result card element ---

NAME_SELECTORS: list[str] = [
    "div.qBF1Pd",
    "div.fontHeadlineSmall",
    "a.hfpxzc[aria-label]",  # aria-label carries the name as fallback text
]

CATEGORY_SELECTORS: list[str] = [
    "div.W4Efsd > span:first-child > span:first-child",
    'span[jsan*="category"]',
    "div.W4Efsd:nth-of-type(1) span",
]

ADDRESS_SELECTORS: list[str] = [
    "div.W4Efsd > span.W4Efsd",
]

PHONE_SELECTORS: list[str] = [
    'span[jsan*="phone"]',
    "div.W4Efsd span:last-of-type",
]

WEBSITE_SELECTORS: list[str] = [
    'a[data-value="Website"]',
    'a[aria-label^="Visit"]',
]

RATING_SELECTORS: list[str] = [
    "span.MW4etd",
    'span[role="img"][aria-label*="stars"]',
]

REVIEW_COUNT_SELECTORS: list[str] = [
    "span.UY7F9",
    'span[aria-label*="reviews"]',
]

HOURS_SELECTORS: list[str] = [
    "div.ZDu9vd",
    'span[jsan*="hours"]',
]

CLAIMED_SELECTORS: list[str] = [
    'span:has-text("Claim this business")',
]

PHOTO_COUNT_SELECTORS: list[str] = [
    'button[aria-label*="photo"]',
    'button[jsaction*="photo"]',
]

# Link that carries the place_id-bearing URL / data-cid attribute.
PLACE_LINK_SELECTORS: list[str] = [
    "a.hfpxzc[href]",
    "a[href*='/maps/place/']",
]

# Block-page / CAPTCHA detection signals (terminal, not retryable).
BLOCK_PAGE_TEXT_SIGNALS: list[str] = [
    "unusual traffic",
    "our systems have detected",
    "captcha",
    "recaptcha",
]
