from gbpleadgen.social_detectors import detect_social_links

HTML_BOTH = """
<html><body>
<header>
<a href="/menu">Menu</a>
<a href="https://www.facebook.com/somebusiness">Facebook</a>
<a href="https://instagram.com/somebusiness">Instagram</a>
</header>
</body></html>
"""

HTML_NEITHER = """
<html><body>
<a href="/contact">Contact</a>
<a href="https://twitter.com/somebusiness">Twitter</a>
</body></html>
"""

HTML_ONLY_FACEBOOK = """
<html><body>
<footer>
<a href="https://www.facebook.com/anotherbiz/">Follow us on Facebook</a>
</footer>
</body></html>
"""


def test_detect_social_links_both_present():
    result = detect_social_links(HTML_BOTH)
    assert result["has_facebook"] is True
    assert result["facebook_url"] == "https://www.facebook.com/somebusiness"
    assert result["has_instagram"] is True
    assert result["instagram_url"] == "https://instagram.com/somebusiness"


def test_detect_social_links_neither_present():
    result = detect_social_links(HTML_NEITHER)
    assert result["has_facebook"] is False
    assert result["facebook_url"] is None
    assert result["has_instagram"] is False
    assert result["instagram_url"] is None


def test_detect_social_links_only_facebook():
    result = detect_social_links(HTML_ONLY_FACEBOOK)
    assert result["has_facebook"] is True
    assert result["facebook_url"] == "https://www.facebook.com/anotherbiz/"
    assert result["has_instagram"] is False
    assert result["instagram_url"] is None


def test_detect_social_links_empty_html():
    result = detect_social_links("")
    assert result["has_facebook"] is False
    assert result["has_instagram"] is False


def test_detect_social_links_ignores_hrefless_anchors():
    html = '<html><body><a name="anchor-only">no href here</a></body></html>'
    result = detect_social_links(html)
    assert result["has_facebook"] is False
    assert result["has_instagram"] is False
