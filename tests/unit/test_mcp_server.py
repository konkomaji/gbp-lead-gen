"""Smoke tests for the Phase 4 MCP server: call each tool function directly
(FastMCP tools stay plain callables even after @mcp.tool - no protocol layer
needed here) against the db_session fixture, stubbing out the only two
pieces that would otherwise touch Playwright (_scrape_async/_geogrid_async,
same seam test_job_manager.py already stubs)."""
from __future__ import annotations

import asyncio
import time

import pytest

from gbpleadgen.db.engine import session_scope
from gbpleadgen.db.models import ScrapeJob
from gbpleadgen.db.repository import (
    create_geo_grid_scan,
    get_or_create_workspace,
    record_geo_grid_result,
    upsert_business,
    upsert_lead,
)
from gbpleadgen.jobs import job_manager
from gbpleadgen.mcp import server
from gbpleadgen.schemas.models import BusinessSummary


@pytest.fixture(autouse=True)
def _reset_executor():
    job_manager.reset_job_executor_for_tests()
    yield
    job_manager.reset_job_executor_for_tests()


def _poll_until(db_session, job_id, target_statuses, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    status = job_manager.get_job_status(db_session, job_id)
    while status["status"] not in target_statuses:
        if time.monotonic() > deadline:
            raise AssertionError(f"job {job_id} never reached {target_statuses}, stuck at {status}")
        time.sleep(interval)
        status = job_manager.get_job_status(db_session, job_id)
    return status


def _make_business(session, workspace_id, *, place_id, name, business_size=None):
    business, _ = upsert_business(
        session,
        workspace_id=workspace_id,
        source_job_id=None,
        summary=BusinessSummary(place_id=place_id, name=name, business_size=business_size),
    )
    return business


# --- start_scrape / get_scrape_results ---


def test_start_scrape_and_get_scrape_results(db_session, monkeypatch):
    async def _fake_scrape_async(job_id, workspace_id, query, location, max_results, headless):
        await asyncio.sleep(0.03)
        summary = BusinessSummary(place_id="p1", name="Fake Biz", content_hash="")
        return [summary], None

    monkeypatch.setattr(job_manager, "_scrape_async", _fake_scrape_async)

    result = server.start_scrape(query="restaurant", location="Kolkata", workspace_id="acme", max_results=10)
    assert result["status"] == "pending"
    job_id = result["job_id"]
    assert job_id

    _poll_until(db_session, job_id, {"completed", "failed"})

    results = server.get_scrape_results(job_id, offset=0, limit=50)
    assert results["job_id"] == job_id
    assert results["status"] == "completed"
    assert results["total_results"] == 1
    assert results["error"] is None
    assert len(results["businesses"]) == 1
    business = results["businesses"][0]
    assert business["name"] == "Fake Biz"
    assert business["place_id"] == "p1"


def test_get_scrape_results_paginates(db_session, monkeypatch):
    async def _fake_scrape_async(job_id, workspace_id, query, location, max_results, headless):
        summaries = [BusinessSummary(place_id=f"p{i}", name=f"Biz {i}", content_hash="") for i in range(5)]
        return summaries, None

    monkeypatch.setattr(job_manager, "_scrape_async", _fake_scrape_async)

    result = server.start_scrape(query="cafe", location="Kolkata", workspace_id="acme", max_results=10)
    job_id = result["job_id"]
    _poll_until(db_session, job_id, {"completed", "failed"})

    page = server.get_scrape_results(job_id, offset=1, limit=2)
    assert page["total_results"] == 5
    assert len(page["businesses"]) == 2


def test_get_scrape_results_unknown_job(db_session):
    results = server.get_scrape_results("nonexistent-id")
    assert results["status"] == "not_found"
    assert results["total_results"] == 0
    assert results["businesses"] == []


# --- run_geo_grid_scan / get_geo_grid_results ---


def test_run_geo_grid_scan_and_get_geo_grid_results(db_session, monkeypatch):
    async def _fake_geogrid_async(
        job_id, keyword, center_lat, center_lng, radius_km, grid_size,
        target_place_id, competitor_place_ids, max_results_per_point, headless,
    ):
        await asyncio.sleep(0.03)
        with session_scope() as session:
            job = session.get(ScrapeJob, job_id)
            scan = create_geo_grid_scan(
                session,
                workspace_id=job.workspace_id,
                scrape_job_id=job_id,
                keyword=keyword,
                center_lat=center_lat,
                center_lng=center_lng,
                radius_km=radius_km,
                grid_size=grid_size,
                competitor_place_ids=competitor_place_ids,
            )
            record_geo_grid_result(
                session, geo_grid_scan_id=scan.id, grid_point_lat=center_lat, grid_point_lng=center_lng,
                place_id=target_place_id, business_id=None, target_business_flag=True, rank_position=3,
            )
            for competitor_place_id in competitor_place_ids:
                record_geo_grid_result(
                    session, geo_grid_scan_id=scan.id, grid_point_lat=center_lat, grid_point_lng=center_lng,
                    place_id=competitor_place_id, business_id=None, target_business_flag=False, rank_position=5,
                )
        return [], None

    monkeypatch.setattr(job_manager, "_geogrid_async", _fake_geogrid_async)

    result = server.run_geo_grid_scan(
        keyword="plumber",
        center_lat=22.5726,
        center_lng=88.3639,
        radius_km=1.0,
        grid_size=1,
        workspace_id="acme",
        target_place_id="target1",
        competitor_place_ids=["comp1", "comp2"],
    )
    assert result["status"] == "pending"
    job_id = result["job_id"]

    _poll_until(db_session, job_id, {"completed", "failed"})

    results = server.get_geo_grid_results(job_id)
    assert results["job_id"] == job_id
    assert results["status"] == "completed"
    assert results["target"] == "target1"
    assert len(results["points"]) == 1
    point = results["points"][0]
    assert point["target_rank"] == 3
    assert point["competitors"] == {"comp1": 5, "comp2": 5}
    assert results["summary"]["total_points"] == 1
    assert results["summary"]["target_found_count"] == 1
    assert results["summary"]["target_best_rank"] == 3


def test_get_geo_grid_results_unknown_job(db_session):
    results = server.get_geo_grid_results("nonexistent-id")
    assert results["status"] == "not_found"
    assert results["points"] == []


# --- get_hot_leads / export_leads_xlsx ---


def test_get_hot_leads_returns_leads_ordered_and_filtered(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    weak_biz = _make_business(db_session, ws.id, place_id="b1", name="Weak Presence Biz")
    strong_biz = _make_business(db_session, ws.id, place_id="b2", name="Strong Presence Biz")

    upsert_lead(
        db_session, workspace_id=ws.id, business_id=weak_biz.id,
        digital_presence_score=5.0, best_geo_rank=None, phone_confidence=0.9,
        lead_priority_score=90.0,
    )
    upsert_lead(
        db_session, workspace_id=ws.id, business_id=strong_biz.id,
        digital_presence_score=80.0, best_geo_rank=1, phone_confidence=0.2,
        lead_priority_score=20.0,
    )

    result = server.get_hot_leads("acme")
    assert result["count"] == 2
    assert [lead["business"]["name"] for lead in result["leads"]] == ["Weak Presence Biz", "Strong Presence Biz"]

    filtered = server.get_hot_leads("acme", min_score=50)
    assert filtered["count"] == 1
    assert filtered["leads"][0]["business"]["name"] == "Weak Presence Biz"


def test_export_leads_xlsx_writes_file(db_session, tmp_path):
    ws = get_or_create_workspace(db_session, "acme")
    _make_business(db_session, ws.id, place_id="b1", name="Biz One", business_size="large")
    _make_business(db_session, ws.id, place_id="b2", name="Biz Two", business_size="small")

    out_path = tmp_path / "leads.xlsx"
    result = server.export_leads_xlsx("acme", str(out_path))

    assert result["row_count"] == 2
    assert result["file_path"] == str(out_path)
    assert out_path.exists()


def test_export_leads_xlsx_filters_by_business_size(db_session, tmp_path):
    ws = get_or_create_workspace(db_session, "acme")
    _make_business(db_session, ws.id, place_id="b1", name="Biz One", business_size="large")
    _make_business(db_session, ws.id, place_id="b2", name="Biz Two", business_size="small")

    out_path = tmp_path / "leads_large.xlsx"
    result = server.export_leads_xlsx("acme", str(out_path), business_size="large")

    assert result["row_count"] == 1
