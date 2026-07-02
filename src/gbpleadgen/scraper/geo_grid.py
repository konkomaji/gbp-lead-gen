"""Geo-grid competitive rank tracking (Phase 3) - the plan's #1 OSS
differentiator: for a keyword, lay a lattice of search points around a
center coordinate (like Local Falcon) and record where the target business
and its named competitors rank in each point's results. Nobody in the OSS
Google Maps scraper space ships this.

generate_grid_points/haversine_distance_km/compute_rank_position are pure
math - no I/O, trivially unit-testable. run_geo_grid_scan is the only
network-touching piece here, and it delegates the actual search to
maps_search.search_near_point (navigation/parsing/resilience reuse) plus
ProxyPool rotation per point (clustered same-IP bursts across many nearby
coordinates is the flagged detection risk per the plan, hence a fresh
browser context + proxy per grid point rather than one context for the
whole scan).
"""
from __future__ import annotations

import math

from playwright.async_api import Browser
from sqlalchemy.orm import Session

from gbpleadgen.config import get_settings
from gbpleadgen.db.models import GeoGridScan, ScrapeJob
from gbpleadgen.db.repository import (
    create_geo_grid_scan,
    find_business_by_place_id,
    record_geo_grid_result,
    write_dead_letter,
)
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.resilience.circuit_breaker import SearchCircuitOpenError
from gbpleadgen.resilience.retry import TerminalError, classify_playwright_exception
from gbpleadgen.schemas.models import GeoGridPointRank
from gbpleadgen.scraper.browser import new_page, new_stealth_context
from gbpleadgen.scraper.maps_search import search_near_point
from gbpleadgen.scraper.proxy_pool import ProxyPool

log = get_logger(__name__)

# Mean Earth radius (WGS-84 authalic radius, km) - standard haversine constant.
EARTH_RADIUS_KM = 6371.0088

# Kilometers per degree of latitude is effectively constant everywhere on
# Earth; longitude degrees shrink toward the poles by cos(latitude), which
# generate_grid_points accounts for when converting km offsets to degrees.
KM_PER_DEGREE_LAT = 111.32


def haversine_distance_km(point_a: tuple[float, float], point_b: tuple[float, float]) -> float:
    """Great-circle distance in km between two (lat, lng) points."""
    lat1, lng1 = point_a
    lat2, lng2 = point_b
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def _linspace(start: float, stop: float, num: int) -> list[float]:
    if num <= 1:
        return [(start + stop) / 2]
    step = (stop - start) / (num - 1)
    return [start + step * i for i in range(num)]


def generate_grid_points(
    center_lat: float, center_lng: float, radius_km: float, grid_size: int
) -> list[tuple[float, float]]:
    """Lay a grid_size x grid_size lattice of (lat, lng) points centered on
    (center_lat, center_lng), spanning +/-radius_km in each direction
    (standard geo-grid-rank-tracking layout, e.g. Local Falcon). Pure math,
    no I/O - deliberately trivial to unit test.

    Raises ValueError if grid_size is not positive, if radius_km is not
    positive, or if grid_size**2 exceeds Settings.geo_grid_max_points (a
    conservative cap - clustered coordinate bursts are the highest
    detection-risk pattern per the plan, so the default caps grid_size at 7).
    """
    if grid_size < 1:
        raise ValueError(f"grid_size must be >= 1, got {grid_size}")
    if radius_km <= 0:
        raise ValueError(f"radius_km must be > 0, got {radius_km}")

    settings = get_settings()
    total_points = grid_size**2
    if total_points > settings.geo_grid_max_points:
        raise ValueError(
            f"grid_size={grid_size} means {total_points} grid points, which exceeds the configured "
            f"geo_grid_max_points cap of {settings.geo_grid_max_points}. Clustered coordinate bursts are "
            "the highest detection-risk scraping pattern, so this cap is intentionally conservative - use "
            "a smaller grid_size, or raise GBPLEADGEN_GEO_GRID_MAX_POINTS if you accept the added risk."
        )

    lat_km_per_deg = KM_PER_DEGREE_LAT
    lng_km_per_deg = KM_PER_DEGREE_LAT * math.cos(math.radians(center_lat))
    if abs(lng_km_per_deg) < 1e-6:
        # Degenerate near the poles - fall back to the latitude scale so the
        # grid is still well-formed (if geographically nonsensical there).
        lng_km_per_deg = lat_km_per_deg

    lat_offsets_km = _linspace(-radius_km, radius_km, grid_size)
    lng_offsets_km = _linspace(-radius_km, radius_km, grid_size)

    points: list[tuple[float, float]] = []
    for lat_offset in lat_offsets_km:
        lat = center_lat + lat_offset / lat_km_per_deg
        for lng_offset in lng_offsets_km:
            lng = center_lng + lng_offset / lng_km_per_deg
            points.append((lat, lng))
    return points


def compute_rank_position(result_place_ids: list, target_place_id: str | None) -> int | None:
    """1-indexed position of target_place_id within an ordered list of
    place_ids from one grid point's search results, or None if
    target_place_id is falsy or not present in the top results returned."""
    if not target_place_id:
        return None
    for index, place_id in enumerate(result_place_ids, start=1):
        if place_id == target_place_id:
            return index
    return None


async def run_geo_grid_scan(
    session: Session,
    job: ScrapeJob,
    *,
    browser: Browser,
    keyword: str,
    center_lat: float,
    center_lng: float,
    radius_km: float,
    grid_size: int,
    target_place_id: str | None = None,
    competitor_place_ids: list[str] | None = None,
    max_results_per_point: int = 20,
    proxy_pool: ProxyPool | None = None,
) -> tuple[GeoGridScan, list[GeoGridPointRank]]:
    """Run a full geo-grid scan: for each grid point, open a fresh
    browser context (rotating proxy via ProxyPool - a fresh context+proxy
    per point avoids clustered same-IP coordinate bursts), search KEYWORD
    biased to that point via search_near_point (which itself routes
    navigation through the search circuit breaker), and record
    target/competitor rank_position for that point.

    A SearchCircuitOpenError aborts the whole scan immediately (propagates
    to the caller) - repeated failures mean the breaker has tripped and
    continuing would just hammer a likely block page. Any other
    TerminalError/exception for a single point is dead-lettered and that
    point contributes no results, but the scan continues.

    Returns (scan, point_ranks) - point_ranks is also handed straight to
    export/geo_grid_export.py by the CLI, so building the rank-summary
    export doesn't need a DB round-trip.
    """
    grid_points = generate_grid_points(center_lat, center_lng, radius_km, grid_size)
    competitor_place_ids = list(competitor_place_ids or [])
    proxy_pool = proxy_pool or ProxyPool.from_settings()

    scan = create_geo_grid_scan(
        session,
        workspace_id=job.workspace_id,
        scrape_job_id=job.id,
        keyword=keyword,
        center_lat=center_lat,
        center_lng=center_lng,
        radius_km=radius_km,
        grid_size=grid_size,
        competitor_place_ids=competitor_place_ids,
    )

    point_ranks: list[GeoGridPointRank] = []

    for lat, lng in grid_points:
        summaries = []
        async with new_stealth_context(browser, proxy_pool=proxy_pool) as (context, proxy_url):
            page = await new_page(context)
            try:
                summaries = await search_near_point(
                    page, query=keyword, center=(lat, lng), max_results=max_results_per_point
                )
                proxy_pool.report_result(proxy_url, success=True)
            except SearchCircuitOpenError as exc:
                proxy_pool.report_result(proxy_url, success=False)
                log.error(
                    "geo_grid_circuit_open",
                    extra={"job_id": job.id, "grid_lat": lat, "grid_lng": lng, "error": str(exc)},
                )
                raise
            except TerminalError as exc:
                proxy_pool.report_result(proxy_url, success=False)
                log.warning(
                    "geo_grid_point_terminal_error",
                    extra={"job_id": job.id, "grid_lat": lat, "grid_lng": lng, "error": str(exc)},
                )
                write_dead_letter(
                    session,
                    scrape_job_id=job.id,
                    item_context={"grid_lat": lat, "grid_lng": lng, "keyword": keyword},
                    failure_reason=str(exc),
                    attempt_count=1,
                )
            except Exception as exc:  # noqa: BLE001 - one bad grid point must not kill the whole scan
                proxy_pool.report_result(proxy_url, success=False)
                classified = classify_playwright_exception(exc)
                log.warning(
                    "geo_grid_point_failed",
                    extra={"job_id": job.id, "grid_lat": lat, "grid_lng": lng, "error": str(classified)},
                )
                write_dead_letter(
                    session,
                    scrape_job_id=job.id,
                    item_context={"grid_lat": lat, "grid_lng": lng, "keyword": keyword},
                    failure_reason=str(classified),
                    attempt_count=1,
                )

        result_place_ids = [s.place_id for s in summaries]

        target_rank = compute_rank_position(result_place_ids, target_place_id)
        if target_place_id:
            target_business = find_business_by_place_id(session, job.workspace_id, target_place_id)
            record_geo_grid_result(
                session,
                geo_grid_scan_id=scan.id,
                grid_point_lat=lat,
                grid_point_lng=lng,
                place_id=target_place_id,
                business_id=target_business.id if target_business else None,
                target_business_flag=True,
                rank_position=target_rank,
            )

        competitor_ranks: dict[str, int | None] = {}
        for competitor_place_id in competitor_place_ids:
            competitor_rank = compute_rank_position(result_place_ids, competitor_place_id)
            competitor_ranks[competitor_place_id] = competitor_rank
            competitor_business = find_business_by_place_id(session, job.workspace_id, competitor_place_id)
            record_geo_grid_result(
                session,
                geo_grid_scan_id=scan.id,
                grid_point_lat=lat,
                grid_point_lng=lng,
                place_id=competitor_place_id,
                business_id=competitor_business.id if competitor_business else None,
                target_business_flag=False,
                rank_position=competitor_rank,
            )

        point_ranks.append(
            GeoGridPointRank(grid_lat=lat, grid_lng=lng, target_rank=target_rank, competitor_ranks=competitor_ranks)
        )

    return scan, point_ranks
