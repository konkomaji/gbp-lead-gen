"""Digital presence scoring: a single 0-100 number summarizing how much
online footprint a business already has, used to prioritize agency
outreach (weak footprint = a business that actually needs the agency's
services = a better lead).

SCORING DIRECTION (read this before touching the weights): score is
0-100 where LOWER = BETTER LEAD. A business with a strong existing
digital footprint (both socials linked, GBP claimed, lots of photos)
scores HIGH (near 100) because it needs us less. A business with a weak
footprint (no socials, unclaimed GBP, few/no photos) scores LOW (near 0)
because it is the more promising prospect. It is easy to flip this
backwards by accident - the weights below ADD for presence of each
strong-footprint signal, not for absence.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

# Weighted-sum components, each contributing up to this many points toward
# a HIGH (strong-footprint) score. Must sum to 100.
FACEBOOK_PRESENCE_WEIGHT = 25
INSTAGRAM_PRESENCE_WEIGHT = 25
GBP_CLAIMED_WEIGHT = 25
PHOTO_COUNT_WEIGHT = 25

# photo_count_signal is scaled linearly up to this many photos before the
# photo component maxes out at PHOTO_COUNT_WEIGHT.
PHOTO_COUNT_SATURATION = 20

SCORE_MIN = 0.0
SCORE_MAX = 100.0


def _get(business: Any, key: str) -> Any:
    """Attribute-or-dict access so this works with the SQLAlchemy Business
    ORM object, a plain namespace, or a dict fixture in tests."""
    if isinstance(business, dict):
        return business.get(key)
    return getattr(business, key, None)


def _compute_review_velocity(review_count: int | None, first_seen_at: datetime | None) -> float | None:
    """Reviews-per-day-since-first-seen. Phase 1 only has a single snapshot
    per business (no historical trend data yet), so this is an honest proxy,
    not a real velocity - returns None rather than fabricating a trend when
    either input is missing."""
    if review_count is None or first_seen_at is None:
        return None

    now = datetime.now(timezone.utc)
    first_seen = first_seen_at
    if first_seen.tzinfo is None:
        first_seen = first_seen.replace(tzinfo=timezone.utc)

    days_since_first_seen = (now - first_seen).total_seconds() / 86400
    return review_count / max(days_since_first_seen, 1.0)


def compute_digital_presence_score(business: Any, social_signals: dict) -> dict:
    """Pure/sync scoring function - caller fetches social_signals separately
    (via social_detectors.fetch_social_signals) and passes the result in, so
    this function never touches the network.

    business: SQLAlchemy Business ORM object, or a dict/namespace exposing
    claimed, photo_count, review_count, first_seen_at.
    social_signals: dict from detect_social_links/fetch_social_signals
    (has_facebook, facebook_url, has_instagram, instagram_url).
    """
    has_facebook = bool(social_signals.get("has_facebook"))
    facebook_url = social_signals.get("facebook_url")
    has_instagram = bool(social_signals.get("has_instagram"))
    instagram_url = social_signals.get("instagram_url")

    gbp_claimed_signal = bool(_get(business, "claimed"))
    photo_count = _get(business, "photo_count")
    review_count = _get(business, "review_count")
    first_seen_at = _get(business, "first_seen_at")

    score = 0.0
    if has_facebook:
        score += FACEBOOK_PRESENCE_WEIGHT
    if has_instagram:
        score += INSTAGRAM_PRESENCE_WEIGHT
    if gbp_claimed_signal:
        score += GBP_CLAIMED_WEIGHT

    photo_count_signal = photo_count if photo_count is not None else 0
    photo_ratio = min(photo_count_signal / PHOTO_COUNT_SATURATION, 1.0)
    score += photo_ratio * PHOTO_COUNT_WEIGHT

    score = max(SCORE_MIN, min(SCORE_MAX, score))

    return {
        "score": score,
        "has_facebook": has_facebook,
        "facebook_url": facebook_url,
        "has_instagram": has_instagram,
        "instagram_url": instagram_url,
        "gbp_claimed_signal": gbp_claimed_signal,
        "review_velocity": _compute_review_velocity(review_count, first_seen_at),
        "photo_count_signal": photo_count_signal,
        "computed_at": datetime.now(timezone.utc),
    }
