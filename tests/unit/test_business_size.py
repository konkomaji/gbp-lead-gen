from gbpleadgen.sizing.business_size import (
    bucket_by_review_count,
    compute_business_size,
    detect_is_chain,
    normalize_business_name,
)


def test_bucket_small():
    assert bucket_by_review_count(0) == "small"
    assert bucket_by_review_count(29) == "small"


def test_bucket_medium():
    assert bucket_by_review_count(30) == "medium"
    assert bucket_by_review_count(200) == "medium"


def test_bucket_large():
    assert bucket_by_review_count(201) == "large"
    assert bucket_by_review_count(50_000) == "large"


def test_bucket_none_review_count_is_small():
    assert bucket_by_review_count(None) == "small"


def test_compute_business_size_non_chain_passthrough():
    assert compute_business_size(review_count=10, is_chain=False) == "small"
    assert compute_business_size(review_count=500, is_chain=False) == "large"


def test_compute_business_size_chain_bumps_to_large():
    # A single low-review branch of a 3+ location chain is still "large" impact.
    assert compute_business_size(review_count=5, is_chain=True) == "large"
    assert compute_business_size(review_count=100, is_chain=True) == "large"


def test_compute_business_size_chain_already_large_stays_large():
    assert compute_business_size(review_count=1000, is_chain=True) == "large"


def test_detect_is_chain_threshold():
    assert detect_is_chain(0) is False
    assert detect_is_chain(2) is False
    assert detect_is_chain(3) is True
    assert detect_is_chain(10) is True


def test_normalize_business_name():
    assert normalize_business_name("  Bhojohori   Manna  ") == "bhojohori manna"
    assert normalize_business_name("BHOJOHORI MANNA") == "bhojohori manna"
    assert normalize_business_name("Bhojohori Manna") == normalize_business_name("bhojohori  manna")
