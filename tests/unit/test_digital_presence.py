from datetime import datetime, timedelta, timezone

from gbpleadgen.digital_presence import compute_digital_presence_score

NO_SOCIAL = {"has_facebook": False, "facebook_url": None, "has_instagram": False, "instagram_url": None}
BOTH_SOCIAL = {
    "has_facebook": True,
    "facebook_url": "https://facebook.com/biz",
    "has_instagram": True,
    "instagram_url": "https://instagram.com/biz",
}


def test_weak_footprint_scores_low():
    business = {"claimed": False, "photo_count": 0, "review_count": None, "first_seen_at": None}
    result = compute_digital_presence_score(business, NO_SOCIAL)
    assert result["score"] == 0.0
    assert result["has_facebook"] is False
    assert result["has_instagram"] is False
    assert result["gbp_claimed_signal"] is False


def test_strong_footprint_scores_high():
    business = {"claimed": True, "photo_count": 40, "review_count": None, "first_seen_at": None}
    result = compute_digital_presence_score(business, BOTH_SOCIAL)
    assert result["score"] == 100.0
    assert result["has_facebook"] is True
    assert result["facebook_url"] == "https://facebook.com/biz"
    assert result["has_instagram"] is True
    assert result["gbp_claimed_signal"] is True


def test_partial_footprint_scores_in_between():
    # Only facebook + a few photos, no instagram, unclaimed - should land
    # strictly between the weak and strong extremes.
    business = {"claimed": False, "photo_count": 10, "review_count": None, "first_seen_at": None}
    social = {"has_facebook": True, "facebook_url": "https://facebook.com/biz", "has_instagram": False, "instagram_url": None}
    result = compute_digital_presence_score(business, social)
    assert 0.0 < result["score"] < 100.0
    # 25 (facebook) + 12.5 (10/20 photos * 25)
    assert result["score"] == 37.5


def test_photo_count_saturates_at_max_weight_not_beyond():
    business = {"claimed": False, "photo_count": 500, "review_count": None, "first_seen_at": None}
    result = compute_digital_presence_score(business, NO_SOCIAL)
    assert result["score"] == 25.0  # photo component caps at its weight, never over


def test_score_is_clamped_to_0_100_range():
    business = {"claimed": True, "photo_count": 1000, "review_count": None, "first_seen_at": None}
    result = compute_digital_presence_score(business, BOTH_SOCIAL)
    assert result["score"] <= 100.0
    assert result["score"] >= 0.0


def test_review_velocity_none_when_insufficient_data():
    business = {"claimed": False, "photo_count": 0, "review_count": None, "first_seen_at": None}
    result = compute_digital_presence_score(business, NO_SOCIAL)
    assert result["review_velocity"] is None

    business_missing_first_seen = {"claimed": False, "photo_count": 0, "review_count": 10, "first_seen_at": None}
    result = compute_digital_presence_score(business_missing_first_seen, NO_SOCIAL)
    assert result["review_velocity"] is None


def test_review_velocity_computed_when_both_present():
    first_seen = datetime.now(timezone.utc) - timedelta(days=10)
    business = {"claimed": False, "photo_count": 0, "review_count": 100, "first_seen_at": first_seen}
    result = compute_digital_presence_score(business, NO_SOCIAL)
    assert result["review_velocity"] is not None
    assert 9.5 < result["review_velocity"] < 10.5  # ~100 reviews / 10 days


def test_accepts_orm_like_object_via_attribute_access():
    class FakeBusiness:
        claimed = True
        photo_count = 20
        review_count = None
        first_seen_at = None

    result = compute_digital_presence_score(FakeBusiness(), NO_SOCIAL)
    assert result["score"] == 25.0 + 25.0  # claimed + full photo saturation
    assert result["photo_count_signal"] == 20
