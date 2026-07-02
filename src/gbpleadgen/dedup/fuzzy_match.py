"""Fuzzy near-duplicate detection for businesses within a workspace.

WHY: exact place_id/content_hash dedup (see db/repository.py's docstring)
misses re-scrapes where the same physical business drifts in captured
text - trailing whitespace, casing, punctuation in the name, or minor
address formatting differences (e.g. "St" vs "Street", an added PIN
code). This module is a *secondary*, opt-in pass, meant to run in
repository.py's upsert_business only after both the place_id lookup and
the content_hash lookup have already missed - see find_likely_duplicate's
docstring for the intended call site. Wiring it in is a separate task;
this module only needs to match correctly.

Trade-off, stated up front because it drives every threshold below: a
missed duplicate is a harmless extra row (a rare re-scrape artifact); a
false-positive merge silently conflates two different businesses (e.g.
two branches of the same chain, or two similarly-named but unrelated
shops), which corrupts client-facing lead data. Every threshold here is
tuned to fail closed - "no match found" is the safe default outcome.
"""
from __future__ import annotations

from typing import Protocol

from rapidfuzz import fuzz

from gbpleadgen.sizing.business_size import normalize_business_name

# Name similarity alone must clear this bar before a candidate is even
# considered - two token_sort_ratio-similar names below this are treated as
# "different businesses that happen to share some words" (e.g. "Corner Cafe"
# vs "Corner Bakery"), never a formatting variant of the same listing.
DEFAULT_NAME_THRESHOLD = 90.0

# When both records expose an address, the combined name+address score must
# also clear this bar. Equal weighting (see _combined_score) means a
# near-identical name at a *materially different* address (e.g. two branches
# of the same chain) fails this gate even though the name score alone is
# perfect - this is the guard against merging distinct physical locations.
DEFAULT_COMBINED_THRESHOLD = 85.0

_NAME_WEIGHT = 0.5
_ADDRESS_WEIGHT = 0.5


class _HasNameAndAddress(Protocol):
    name: str
    address_raw: str | None


def _combined_score(name_score: float, address_score: float) -> float:
    return _NAME_WEIGHT * name_score + _ADDRESS_WEIGHT * address_score


def find_likely_duplicate(
    candidate: _HasNameAndAddress,
    existing_businesses: list[_HasNameAndAddress],
    name_threshold: float = DEFAULT_NAME_THRESHOLD,
    combined_threshold: float = DEFAULT_COMBINED_THRESHOLD,
) -> _HasNameAndAddress | None:
    """Return the best-matching business in existing_businesses that is
    *likely* the same physical business as candidate, or None.

    Pure and DB-free: list-in, business-or-None-out. candidate and each
    item in existing_businesses only need to expose .name and
    .address_raw (BusinessSummary and the Business ORM model both
    qualify), so this stays trivially unit-testable without a Session.

    Intended call site (not wired here): repository.py's upsert_business,
    as an optional secondary pass *after* both the place_id lookup and the
    content_hash lookup have already missed for candidate within the
    current workspace. If this returns a business, the caller decides
    whether to update that row in place instead of inserting a new one.

    Algorithm: normalized rapidfuzz.fuzz.token_sort_ratio on the business
    name is a hard gate (name_threshold) - this alone rules out
    genuinely-different businesses with superficially similar names. If
    both sides also expose a non-empty address, a second gate combines
    name + address similarity (combined_threshold) so an identical name
    at a clearly different address (e.g. two branches of the same chain)
    is NOT treated as a duplicate. When an address is missing on either
    side we can't corroborate location, so the decision falls back to the
    (already strict) name-only gate. Conservative throughout, per the
    module docstring's false-positive-vs-false-negative trade-off.
    """
    best_match: _HasNameAndAddress | None = None
    best_score = -1.0

    norm_candidate_name = normalize_business_name(candidate.name)
    candidate_address = (candidate.address_raw or "").strip().lower()

    for existing in existing_businesses:
        norm_existing_name = normalize_business_name(existing.name)
        name_score = fuzz.token_sort_ratio(norm_candidate_name, norm_existing_name)
        if name_score < name_threshold:
            continue

        existing_address = (existing.address_raw or "").strip().lower()
        if candidate_address and existing_address:
            address_score = fuzz.token_sort_ratio(candidate_address, existing_address)
            score = _combined_score(name_score, address_score)
            if score < combined_threshold:
                continue
        else:
            score = name_score

        if score > best_score:
            best_score = score
            best_match = existing

    return best_match
