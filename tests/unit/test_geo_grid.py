import pytest

from gbpleadgen.config import get_settings
from gbpleadgen.db.repository import (
    create_geo_grid_scan,
    get_or_create_workspace,
    list_geo_grid_results,
    record_geo_grid_result,
)
from gbpleadgen.scraper.geo_grid import (
    compute_rank_position,
    generate_grid_points,
    haversine_distance_km,
)


@pytest.fixture(autouse=True)
def _reset_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --- generate_grid_points ---

def test_generate_grid_points_count_matches_grid_size_squared():
    points = generate_grid_points(22.5726, 88.3639, radius_km=2.0, grid_size=5)
    assert len(points) == 25


def test_generate_grid_points_single_point_grid():
    points = generate_grid_points(22.5726, 88.3639, radius_km=2.0, grid_size=1)
    assert len(points) == 1
    assert points[0] == pytest.approx((22.5726, 88.3639))


def test_generate_grid_points_center_point_close_to_center_for_odd_grid():
    center = (22.5726, 88.3639)
    points = generate_grid_points(*center, radius_km=2.0, grid_size=5)
    middle_point = points[len(points) // 2]
    assert haversine_distance_km(middle_point, center) < 0.01


def test_generate_grid_points_extreme_points_roughly_radius_km_away():
    center = (22.5726, 88.3639)
    radius_km = 5.0
    grid_size = 5
    points = generate_grid_points(*center, radius_km=radius_km, grid_size=grid_size)

    # The row sharing the center's latitude spans -radius..+radius in
    # longitude only, so its first/last points sit ~radius_km from center.
    middle_row_start = (grid_size // 2) * grid_size
    left_edge = points[middle_row_start]
    right_edge = points[middle_row_start + grid_size - 1]

    assert haversine_distance_km(left_edge, center) == pytest.approx(radius_km, rel=0.05)
    assert haversine_distance_km(right_edge, center) == pytest.approx(radius_km, rel=0.05)


def test_generate_grid_points_raises_on_non_positive_grid_size():
    with pytest.raises(ValueError):
        generate_grid_points(22.5726, 88.3639, radius_km=2.0, grid_size=0)


def test_generate_grid_points_raises_on_non_positive_radius():
    with pytest.raises(ValueError):
        generate_grid_points(22.5726, 88.3639, radius_km=0, grid_size=3)


def test_generate_grid_points_respects_max_points_cap(monkeypatch):
    monkeypatch.setenv("GBPLEADGEN_GEO_GRID_MAX_POINTS", "49")
    get_settings.cache_clear()
    with pytest.raises(ValueError):
        generate_grid_points(22.5726, 88.3639, radius_km=2.0, grid_size=8)  # 64 > 49


def test_generate_grid_points_allows_grid_exactly_at_cap(monkeypatch):
    monkeypatch.setenv("GBPLEADGEN_GEO_GRID_MAX_POINTS", "49")
    get_settings.cache_clear()
    points = generate_grid_points(22.5726, 88.3639, radius_km=2.0, grid_size=7)  # 49 == cap
    assert len(points) == 49


def test_generate_grid_points_default_cap_rejects_grid_size_eight():
    # Default cap is 49 (grid_size capped at 7); 8x8=64 exceeds it.
    with pytest.raises(ValueError):
        generate_grid_points(22.5726, 88.3639, radius_km=2.0, grid_size=8)


# --- record_geo_grid_result / place_id persistence ---


def test_record_geo_grid_result_persists_place_id_even_without_business_row(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    scan = create_geo_grid_scan(
        db_session, workspace_id=ws.id, scrape_job_id=None, keyword="plumber",
        center_lat=22.57, center_lng=88.36, radius_km=1.0, grid_size=1,
        competitor_place_ids=["comp1"],
    )

    # business_id is None (comp1 was never scraped into a Business row in
    # this workspace) - place_id must still identify which place this is.
    record_geo_grid_result(
        db_session, geo_grid_scan_id=scan.id, grid_point_lat=22.57, grid_point_lng=88.36,
        place_id="comp1", business_id=None, target_business_flag=False, rank_position=4,
    )

    results = list_geo_grid_results(db_session, scan.id)
    assert len(results) == 1
    assert results[0].place_id == "comp1"
    assert results[0].business_id is None
    assert results[0].rank_position == 4


# --- haversine_distance_km ---

def test_haversine_distance_zero_for_identical_points():
    p = (22.5726, 88.3639)
    assert haversine_distance_km(p, p) == pytest.approx(0.0, abs=1e-9)


def test_haversine_distance_known_city_pair():
    # Kolkata to Delhi is roughly 1300-1500 km great-circle.
    kolkata = (22.5726, 88.3639)
    delhi = (28.6139, 77.2090)
    distance = haversine_distance_km(kolkata, delhi)
    assert 1250 < distance < 1400


# --- compute_rank_position ---

def test_compute_rank_position_found_in_middle():
    results = ["place_c", "place_a", "place_b"]
    assert compute_rank_position(results, "place_a") == 2


def test_compute_rank_position_found_first():
    results = ["place_a", "place_b", "place_c"]
    assert compute_rank_position(results, "place_a") == 1


def test_compute_rank_position_not_found_returns_none():
    results = ["place_c", "place_a"]
    assert compute_rank_position(results, "place_z") is None


def test_compute_rank_position_no_target_place_id_returns_none():
    assert compute_rank_position(["place_a", "place_b"], None) is None
    assert compute_rank_position(["place_a", "place_b"], "") is None


def test_compute_rank_position_empty_results_returns_none():
    assert compute_rank_position([], "place_a") is None


def test_compute_rank_position_target_and_multiple_competitors():
    # Simulates one grid point's search results: target + two competitors,
    # plus an untracked business and a None place_id (unclaimed listing).
    results = ["comp_1", "target_biz", None, "comp_2", "other_biz"]

    assert compute_rank_position(results, "target_biz") == 2
    assert compute_rank_position(results, "comp_1") == 1
    assert compute_rank_position(results, "comp_2") == 4
    assert compute_rank_position(results, "comp_not_present") is None
