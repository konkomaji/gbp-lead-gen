"""Composite lead priority scoring (Phase 4 piece B).

Turns the three enrichment signals (digital_presence_score from Phase 2,
best_geo_rank from Phase 3, phone_confidence from Phase 2 phone extraction)
into a single lead_priority_score used to rank/filter the `get_hot_leads`
MCP tool's output.

IMPORTANT - inverted sense vs digital_presence_score: digital_presence_score
is LOWER-is-better (a low score means the business barely has any digital
footprint, i.e. a strong prospect for our agency). lead_priority_score here
is the opposite convention: HIGHER-is-better/more-actionable. A weak digital
presence, a poor geo-grid rank, and a confidently-identified phone number all
push lead_priority_score UP, because together they describe a business that
(a) badly needs our services and (b) we can actually reach.
"""
from __future__ import annotations

# --- Weight caps (points out of 100 each factor can contribute) ---
MAX_DIGITAL_PRESENCE_POINTS = 40.0
MAX_GEO_RANK_POINTS = 30.0
MAX_PHONE_CONFIDENCE_POINTS = 30.0

# digital_presence_score is 0-100, lower-is-better. When it's unknown (no
# enrichment run yet) we assume a neutral midpoint rather than crashing or
# assuming best/worst case - this yields a "half of MAX_DIGITAL_PRESENCE_POINTS"
# contribution, i.e. neither a strong nor a weak signal either way.
NEUTRAL_DIGITAL_PRESENCE_SCORE = 50.0

# A geo-grid rank at or worse than this position is treated as functionally
# "not ranking" for scoring purposes and earns the full MAX_GEO_RANK_POINTS.
# Rank 1 earns ~0 points on this factor (already dominating search results,
# i.e. a weak prospect on this signal). Chosen to match the plan's "not found
# in the top N" framing for geo-grid scans.
WORST_TRACKED_GEO_RANK = 20

_SCORE_MIN = 0.0
_SCORE_MAX = 100.0


def _clamp(value: float, low: float = _SCORE_MIN, high: float = _SCORE_MAX) -> float:
    return max(low, min(high, value))


def compute_lead_priority_score(
    digital_presence_score: float | None,
    best_geo_rank: int | None,
    phone_confidence: float | None,
) -> float:
    """Weighted composite, 0-100, HIGHER = better/more-actionable lead.

    All three inputs are optional - a business may not have geo-grid data or
    enrichment yet - and each degrades gracefully to a documented neutral/
    worst-case default rather than raising.
    """
    # Digital presence: weak (low) digital_presence_score => more points.
    # Unknown => neutral midpoint input, so it lands halfway between the
    # best-case (0 pts) and worst-case (MAX_DIGITAL_PRESENCE_POINTS) outcome.
    effective_digital_presence = (
        NEUTRAL_DIGITAL_PRESENCE_SCORE if digital_presence_score is None else digital_presence_score
    )
    digital_presence_points = (100.0 - effective_digital_presence) * (MAX_DIGITAL_PRESENCE_POINTS / 100.0)

    # Geo rank: worse rank number (further down results) or None (not found
    # at all, i.e. not ranking in the top N scanned) => more points. Rank 1
    # contributes ~0; rank >= WORST_TRACKED_GEO_RANK, or None, contributes
    # the full MAX_GEO_RANK_POINTS since "not found" is the worst outcome.
    if best_geo_rank is None:
        geo_rank_points = MAX_GEO_RANK_POINTS
    else:
        clamped_rank = min(max(best_geo_rank, 1), WORST_TRACKED_GEO_RANK)
        geo_rank_points = MAX_GEO_RANK_POINTS * (clamped_rank - 1) / (WORST_TRACKED_GEO_RANK - 1)

    # Phone confidence: higher confidence (0-1 scale, see BusinessPhone.confidence_score)
    # => more points. None (no phone found at all) defaults to 0 points - an
    # unreachable lead isn't very actionable no matter how weak their digital
    # presence is, so it should NOT get a neutral/midpoint boost here.
    if phone_confidence is None:
        phone_confidence_points = 0.0
    else:
        phone_confidence_points = phone_confidence * MAX_PHONE_CONFIDENCE_POINTS

    total = digital_presence_points + geo_rank_points + phone_confidence_points
    return _clamp(total)
