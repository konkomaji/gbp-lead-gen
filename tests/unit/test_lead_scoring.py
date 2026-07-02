from gbpleadgen.lead_scoring import (
    MAX_DIGITAL_PRESENCE_POINTS,
    MAX_GEO_RANK_POINTS,
    MAX_PHONE_CONFIDENCE_POINTS,
    compute_lead_priority_score,
)


def test_all_none_inputs_default_to_neutral_midpoint():
    score = compute_lead_priority_score(None, None, None)
    # digital presence: neutral midpoint (50) => half of MAX_DIGITAL_PRESENCE_POINTS
    # geo rank: None treated as "not found" => full MAX_GEO_RANK_POINTS
    # phone confidence: None => 0 points
    expected = (MAX_DIGITAL_PRESENCE_POINTS / 2.0) + MAX_GEO_RANK_POINTS + 0.0
    assert score == expected


def test_worse_digital_presence_score_gives_higher_lead_priority_score():
    weak_presence_score = compute_lead_priority_score(10.0, None, None)
    strong_presence_score = compute_lead_priority_score(90.0, None, None)
    assert weak_presence_score > strong_presence_score


def test_worse_geo_rank_gives_higher_lead_priority_score():
    rank_1_score = compute_lead_priority_score(None, 1, None)
    rank_15_score = compute_lead_priority_score(None, 15, None)
    not_found_score = compute_lead_priority_score(None, None, None)
    assert rank_15_score > rank_1_score
    # not found (None) is at least as bad as any tracked rank.
    assert not_found_score >= rank_15_score


def test_higher_phone_confidence_gives_higher_lead_priority_score():
    low_conf_score = compute_lead_priority_score(None, None, 0.1)
    high_conf_score = compute_lead_priority_score(None, None, 0.9)
    no_phone_score = compute_lead_priority_score(None, None, None)
    assert high_conf_score > low_conf_score
    assert low_conf_score > no_phone_score


def test_rank_1_contributes_near_zero_geo_points():
    score = compute_lead_priority_score(None, 1, None)
    baseline = (MAX_DIGITAL_PRESENCE_POINTS / 2.0) + 0.0
    assert score == baseline


def test_best_case_inputs_score_low():
    # Dominant digital presence (100), rank 1, no phone => weak lead.
    score = compute_lead_priority_score(100.0, 1, None)
    assert score == 0.0


def test_worst_case_inputs_score_at_cap():
    # No digital presence at all (0), not ranking, max phone confidence.
    score = compute_lead_priority_score(0.0, None, 1.0)
    assert score == MAX_DIGITAL_PRESENCE_POINTS + MAX_GEO_RANK_POINTS + MAX_PHONE_CONFIDENCE_POINTS
    assert score == 100.0


def test_score_is_clamped_to_0_100():
    # phone_confidence outside the documented 0-1 range still can't push
    # the composite above 100 or below 0.
    high = compute_lead_priority_score(0.0, None, 5.0)
    low = compute_lead_priority_score(200.0, 1, -5.0)
    assert high == 100.0
    assert low == 0.0
