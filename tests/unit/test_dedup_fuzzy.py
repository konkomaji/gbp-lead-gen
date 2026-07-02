from gbpleadgen.dedup.fuzzy_match import find_likely_duplicate
from gbpleadgen.schemas.models import BusinessSummary


def _biz(name: str, address_raw: str | None = None) -> BusinessSummary:
    return BusinessSummary(name=name, address_raw=address_raw)


def test_matches_whitespace_and_casing_name_variants():
    existing = [_biz("Bhojohori Manna")]

    assert find_likely_duplicate(_biz("Bhojohori   Manna"), existing) is existing[0]
    assert find_likely_duplicate(_biz("BHOJOHORI MANNA"), existing) is existing[0]
    assert find_likely_duplicate(_biz("  bhojohori manna  "), existing) is existing[0]


def test_matches_minor_address_formatting_difference():
    existing = [
        _biz("Bhojohori Manna", "123 Main St, Kolkata, WB 700001"),
    ]
    candidate = _biz(
        "Bhojohori Manna", "123, Main Street, Kolkata, West Bengal 700001"
    )

    assert find_likely_duplicate(candidate, existing) is existing[0]


def test_similar_name_different_address_does_not_match():
    # Same chain name, two different branches - must NOT be merged.
    existing = [
        _biz("Bhojohori Manna", "123 Park Street, Kolkata, WB 700016"),
    ]
    candidate = _biz("Bhojohori Manna", "45 Salt Lake Sector 5, Kolkata, WB 700091")

    assert find_likely_duplicate(candidate, existing) is None


def test_genuinely_different_business_similar_name_does_not_match():
    existing = [_biz("Corner Bakery")]

    assert find_likely_duplicate(_biz("Corner Cafe"), existing) is None


def test_empty_existing_businesses_returns_none():
    assert find_likely_duplicate(_biz("Anything"), []) is None


def test_picks_best_match_among_multiple_candidates():
    existing = [
        _biz("Corner Bakery"),
        _biz("Corner Cafe"),
        _biz("corner  cafe"),
    ]
    candidate = _biz("CORNER CAFE")

    match = find_likely_duplicate(candidate, existing)

    assert match is not None
    assert match.name.lower().replace("  ", " ") == "corner cafe"
