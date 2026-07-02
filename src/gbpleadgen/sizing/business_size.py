"""business_size heuristic: review_count bucketing + chain detection.

Bucketing constants are named, not scattered magic numbers, per the plan's
explicit requirement. Chain detection flags is_chain=True when the same
normalized business name appears >= CHAIN_MIN_LOCATIONS times within the
workspace's scraped area; chains get bumped toward "large" regardless of
any single location's review count.
"""
from __future__ import annotations

import re
from typing import Literal

BusinessSize = Literal["small", "medium", "large"]

# Review-count bucket thresholds (inclusive lower bound for the named tier).
SMALL_MAX_REVIEW_COUNT = 29  # < 30 reviews => small
MEDIUM_MAX_REVIEW_COUNT = 200  # 30-200 reviews => medium; > 200 => large

# Chain detection: same normalized name appearing at least this many times
# within a workspace bumps every one of those locations to at least "large".
CHAIN_MIN_LOCATIONS = 3

_WHITESPACE_RE = re.compile(r"\s+")


def normalize_business_name(name: str) -> str:
    """Case/whitespace-insensitive normalization used for chain-name matching.
    Deliberately simple (no fuzzy matching here - that's rapidfuzz's job in
    Phase 2 dedup); this is a cheap exact-ish key for chain counting."""
    return _WHITESPACE_RE.sub(" ", name.strip().lower())


def bucket_by_review_count(review_count: int | None) -> BusinessSize:
    """Pure review_count -> size bucket, ignoring chain status."""
    if review_count is None:
        return "small"
    if review_count <= SMALL_MAX_REVIEW_COUNT:
        return "small"
    if review_count <= MEDIUM_MAX_REVIEW_COUNT:
        return "medium"
    return "large"


_SIZE_RANK: dict[BusinessSize, int] = {"small": 0, "medium": 1, "large": 2}


def compute_business_size(review_count: int | None, is_chain: bool) -> BusinessSize:
    """Combine review-count bucketing with chain detection. A chain location
    is never rated below "large" impact-wise for lead sizing, even if that
    specific branch has few reviews - the business as a whole (multi-location)
    is not a small target."""
    base = bucket_by_review_count(review_count)
    if is_chain and _SIZE_RANK[base] < _SIZE_RANK["large"]:
        return "large"
    return base


def detect_is_chain(location_count: int) -> bool:
    """location_count = how many businesses in this workspace share the same
    normalized name (see db/repository.py:count_businesses_by_normalized_name)."""
    return location_count >= CHAIN_MIN_LOCATIONS
