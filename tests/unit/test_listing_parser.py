import pytest

from gbpleadgen.resilience.retry import BlockPageDetectedError
from gbpleadgen.scraper.listing_parser import (
    detect_block_page,
    parse_listing_card,
    parse_results_feed,
)


def test_parse_results_feed_from_fixture(fixtures_dir):
    html = (fixtures_dir / "sample_maps_results_feed.html").read_text(encoding="utf-8")
    results = parse_results_feed(html)

    assert len(results) == 3
    names = [r.name for r in results]
    assert names == ["Bhojohori Manna", "Corner Cafe", "No Name Eatery"]


def test_parse_results_feed_full_field_extraction(fixtures_dir):
    html = (fixtures_dir / "sample_maps_results_feed.html").read_text(encoding="utf-8")
    results = parse_results_feed(html)
    bhojohori = results[0]

    assert bhojohori.category_raw == "Bengali restaurant"
    assert bhojohori.rating == 4.3
    assert bhojohori.review_count == 2847
    assert bhojohori.phone_raw == "+91 98300 12345"
    assert bhojohori.address_pin_code == "700029"
    assert bhojohori.address_state == "West Bengal"
    assert bhojohori.claimed is None  # no "Claim this business" text present


def test_parse_results_feed_detects_unclaimed_listing(fixtures_dir):
    html = (fixtures_dir / "sample_maps_results_feed.html").read_text(encoding="utf-8")
    results = parse_results_feed(html)
    corner_cafe = next(r for r in results if r.name == "Corner Cafe")

    assert corner_cafe.claimed is False


def test_parse_results_feed_handles_missing_optional_fields(fixtures_dir):
    html = (fixtures_dir / "sample_maps_results_feed.html").read_text(encoding="utf-8")
    results = parse_results_feed(html)
    no_name_eatery = next(r for r in results if r.name == "No Name Eatery")

    # No phone/website markup in the fixture card for this listing.
    assert no_name_eatery.phone_raw is None
    assert no_name_eatery.website is None


def test_parse_listing_card_missing_name_returns_none():
    assert parse_listing_card("<div><span>no name here</span></div>") is None


def test_parse_listing_card_name_fallback_to_aria_label():
    # Primary NAME_SELECTORS ("div.qBF1Pd", "div.fontHeadlineSmall") miss;
    # falls back to the aria-label on the hfpxzc anchor.
    html = '<a class="hfpxzc" aria-label="Fallback Name Business"></a>'
    summary = parse_listing_card(html)
    assert summary is not None
    assert summary.name == "Fallback Name Business"


def test_detect_block_page_positive():
    assert detect_block_page("<html>Our systems have detected unusual traffic</html>") is True


def test_detect_block_page_negative(fixtures_dir):
    html = (fixtures_dir / "sample_maps_results_feed.html").read_text(encoding="utf-8")
    assert detect_block_page(html) is False


def test_parse_results_feed_raises_on_block_page():
    block_html = '<div role="feed">please solve this captcha to continue</div>'
    with pytest.raises(BlockPageDetectedError):
        parse_results_feed(block_html)


def test_parse_results_feed_empty_feed_returns_empty_list():
    assert parse_results_feed('<div role="feed"></div>') == []
