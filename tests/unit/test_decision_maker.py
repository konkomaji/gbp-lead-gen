from gbpleadgen.phone.decision_maker import extract_phones_from_html

_SYNTHETIC_HTML = """
<html><body>
<header><h1>Ghosh Electricals - Kolkata</h1></header>
<div class="team-section">
  <p>Ghosh Electricals has served Kolkata for over twenty five years with dedicated service.</p>
  <p>Owner: Mr. Subrata Ghosh can be reached directly at +91 98300 12345 for urgent business
  queries and partnership enquiries.</p>
</div>
<div class="hours-section">
  <p>Store hours are Monday through Saturday, ten in the morning until seven in the evening,
  closed on all national holidays and festivals.</p>
  <p>General enquiries and support line: 033-2461-2345, our staff will be happy to assist you
  with product availability.</p>
</div>
<div class="director-section">
  <a href="tel:+919830099999">Call our Director Anjali Roy directly</a>
</div>
<div class="junk-section">
  <p>Invoice #12345678 dated 2024-01-01, order reference 87654321.</p>
</div>
</body></html>
"""


def _find_by_e164(results: list[dict], e164: str) -> dict:
    matches = [r for r in results if r["phone_e164"] == e164]
    assert matches, f"expected {e164} in results, got {[r['phone_e164'] for r in results]}"
    return matches[0]


def test_extracts_all_normalizable_phones():
    results = extract_phones_from_html(_SYNTHETIC_HTML, "https://example.com/contact")
    e164s = {r["phone_e164"] for r in results}
    assert e164s == {"+919830012345", "+913324612345", "+919830099999"}


def test_owner_keyword_tagged_decision_maker_with_high_confidence():
    results = extract_phones_from_html(_SYNTHETIC_HTML, "https://example.com/contact")
    owner_phone = _find_by_e164(results, "+919830012345")
    assert owner_phone["role_tag"] == "decision_maker"
    assert owner_phone["phone_type"] == "mobile"
    assert owner_phone["source"] == "website_contact_page"
    assert 0.7 <= owner_phone["confidence_score"] <= 0.9


def test_tel_link_near_director_keyword_is_high_confidence_decision_maker():
    results = extract_phones_from_html(_SYNTHETIC_HTML, "https://example.com/contact")
    director_phone = _find_by_e164(results, "+919830099999")
    assert director_phone["role_tag"] == "decision_maker"
    assert director_phone["confidence_score"] >= 0.8


def test_generic_support_line_tagged_business_frontdesk_with_lower_confidence():
    results = extract_phones_from_html(_SYNTHETIC_HTML, "https://example.com/contact")
    frontdesk_phone = _find_by_e164(results, "+913324612345")
    assert frontdesk_phone["role_tag"] == "business_frontdesk"
    assert frontdesk_phone["phone_type"] == "landline"
    assert 0.3 <= frontdesk_phone["confidence_score"] <= 0.5


def test_non_phone_digit_sequences_are_not_extracted():
    results = extract_phones_from_html(_SYNTHETIC_HTML, "https://example.com/contact")
    # Invoice/order/date numbers must not normalize into fake phone entries.
    assert len(results) == 3


def test_empty_html_returns_empty_list():
    assert extract_phones_from_html("", "https://example.com/contact") == []


def test_duplicate_phone_keeps_highest_confidence_entry():
    html = """
    <html><body>
      <p>Owner Mr. Ghosh: +91 98300 12345</p>
      <p>Also reach the shop directly on 9830012345 during business hours only please.</p>
    </body></html>
    """
    results = extract_phones_from_html(html, "https://example.com/contact")
    matches = [r for r in results if r["phone_e164"] == "+919830012345"]
    assert len(matches) == 1
    assert matches[0]["role_tag"] == "decision_maker"
