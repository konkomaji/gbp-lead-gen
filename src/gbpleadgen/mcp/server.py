"""FastMCP stdio server - the Phase 4 integration point.

MCP tool calls are request/response, so anything that runs for minutes (a
Google Maps scrape, a geo-grid scan) can't happen inline in a tool body -
start_scrape/run_geo_grid_scan hand off to job_manager's background thread
pool and return a job_id immediately; get_scrape_results/get_geo_grid_results
poll that job_id. get_hot_leads/export_leads_xlsx are the read-side of Phase
4's lead_scoring output.

Every tool body follows the same shape: open a session via session_scope(),
call the underlying repository/job_manager/lead_scoring function(s), map the
ORM result to plain JSON-serializable dicts (never return ORM objects
straight to FastMCP), and return.

`workspace_id` across every tool here is treated as the workspace's *name*
(the same human-readable identifier the CLI's `--workspace` flag takes, e.g.
an agency's client name) rather than the internal Workspace.id UUID -
get_or_create_workspace resolves/creates it on every call. This keeps the
MCP-facing contract simple (callers never need to learn an internal UUID
before they can call start_scrape for a brand-new client) at the cost of the
param name being a little imprecise; every tool below resolves it the same
way so behavior is consistent across the whole surface.
"""
from __future__ import annotations

import json

from fastmcp import FastMCP

from gbpleadgen.db.engine import init_db, session_scope
from gbpleadgen.db.models import Business, Lead, ScrapeJob
from gbpleadgen.db.repository import (
    find_geo_grid_scan_by_scrape_job_id,
    get_or_create_lead_for_business,
    get_or_create_workspace,
    list_businesses_for_job,
    list_businesses_for_workspace,
    list_geo_grid_results,
    list_hot_leads,
    list_leads_by_ids,
    list_leads_needing_enrichment,
)
from gbpleadgen.enrichment_ai.client import (
    MissingApiKeyError,
    poll_enrichment_batch,
    submit_enrichment_batch,
)
from gbpleadgen.export.xlsx_export import export_businesses_xlsx
from gbpleadgen.jobs.job_manager import get_job_status, submit_geo_grid_job, submit_scrape_job
from gbpleadgen.logging_conf import configure_logging, get_logger

log = get_logger(__name__)

# list_hot_leads requires a concrete limit (it's a SQL LIMIT clause); export
# has no natural page size, so this stands in for "no cap" when exporting.
_EXPORT_ALL_LIMIT = 1_000_000

mcp: FastMCP = FastMCP("gbpleadgen")


def _business_summary_dict(business: Business) -> dict:
    """ORM Business -> plain dict matching schemas.models.BusinessSummary's
    shape (plus the DB row id, useful for chaining further tool calls)."""
    return {
        "id": business.id,
        "place_id": business.place_id,
        "name": business.name,
        "category_raw": business.category_raw,
        "category_normalized": business.category_normalized,
        "address_raw": business.address_raw,
        "address_pin_code": business.address_pin_code,
        "address_district": business.address_district,
        "address_city": business.address_city,
        "address_state": business.address_state,
        "lat": business.lat,
        "lng": business.lng,
        "phone_raw": business.phone_raw,
        "website": business.website,
        "rating": business.rating,
        "review_count": business.review_count,
        "hours": json.loads(business.hours_json) if business.hours_json else None,
        "claimed": business.claimed,
        "verified": business.verified,
        "photo_count": business.photo_count,
        "business_size": business.business_size,
        "is_chain": business.is_chain,
        "content_hash": business.content_hash,
        "source_job_id": business.source_job_id,
        "first_seen_at": business.first_seen_at.isoformat() if business.first_seen_at else None,
        "last_seen_at": business.last_seen_at.isoformat() if business.last_seen_at else None,
        "last_scraped_at": business.last_scraped_at.isoformat() if business.last_scraped_at else None,
    }


def _lead_dict(lead: Lead) -> dict:
    """ORM Lead (+ its related Business) -> plain dict."""
    return {
        "id": lead.id,
        "workspace_id": lead.workspace_id,
        "business_id": lead.business_id,
        "digital_presence_score": lead.digital_presence_score,
        "best_geo_rank": lead.best_geo_rank,
        "phone_confidence": lead.phone_confidence,
        "lead_priority_score": lead.lead_priority_score,
        "status": lead.status,
        "business": _business_summary_dict(lead.business) if lead.business is not None else None,
    }


def _build_geo_grid_points(results: list, competitor_place_ids: list[str]) -> list[dict]:
    """Group persisted GeoGridResult rows (one row per business per grid
    point) back into one dict per grid point: {lat, lng, target_rank,
    competitors}.

    Each row carries its own place_id directly (see GeoGridResult.place_id
    in db/models.py), so competitor rows key straight off that column - no
    reliance on business_id (which stays NULL for a tracked place that
    hasn't been scraped into a Business row yet) or on row insertion order.
    competitor_place_ids fills in a None rank for any tracked competitor
    that has no row at all for a given point (e.g. it never appeared in
    that point's search results)."""
    points_by_key: dict[tuple, dict] = {}
    order: list[tuple] = []

    for result in results:
        key = (result.grid_point_lat, result.grid_point_lng)
        if key not in points_by_key:
            points_by_key[key] = {
                "lat": result.grid_point_lat,
                "lng": result.grid_point_lng,
                "target_rank": None,
                "competitors": {place_id: None for place_id in competitor_place_ids},
            }
            order.append(key)

        if result.target_business_flag:
            points_by_key[key]["target_rank"] = result.rank_position
        elif result.place_id in points_by_key[key]["competitors"]:
            points_by_key[key]["competitors"][result.place_id] = result.rank_position

    return [points_by_key[key] for key in order]


def _geo_grid_summary(points: list[dict]) -> dict:
    target_ranks = [p["target_rank"] for p in points if p["target_rank"] is not None]
    return {
        "total_points": len(points),
        "target_found_count": len(target_ranks),
        "target_best_rank": min(target_ranks) if target_ranks else None,
        "target_average_rank": (sum(target_ranks) / len(target_ranks)) if target_ranks else None,
    }


@mcp.tool
def start_scrape(query: str, location: str, workspace_id: str, max_results: int = 100) -> dict:
    """Kick off a background Google Maps keyword scrape; returns immediately
    with a job_id to poll via get_scrape_results."""
    init_db()
    job_id = submit_scrape_job(workspace_id, query, location, max_results)
    log.info("mcp_start_scrape", extra={"job_id": job_id, "workspace_id": workspace_id, "query": query})
    return {"job_id": job_id, "status": "pending"}


@mcp.tool
def get_scrape_results(job_id: str, offset: int = 0, limit: int = 50) -> dict:
    """Poll a scrape job's status and page through whatever businesses have
    already been persisted for it - safe to call while status is still
    `running` (partial results), not just once `completed`."""
    with session_scope() as session:
        status_info = get_job_status(session, job_id)
        businesses = list_businesses_for_job(session, job_id)
        page = businesses[offset : offset + limit]
        return {
            "job_id": status_info["job_id"],
            "status": status_info["status"],
            "total_results": len(businesses),
            "businesses": [_business_summary_dict(b) for b in page],
            "error": status_info["error_message"],
        }


@mcp.tool
def run_geo_grid_scan(
    keyword: str,
    center_lat: float,
    center_lng: float,
    radius_km: float,
    grid_size: int,
    workspace_id: str,
    target_place_id: str | None = None,
    competitor_place_ids: list[str] | None = None,
) -> dict:
    """Kick off a background geo-grid competitive rank-tracking scan
    (Local Falcon-style); returns immediately with a job_id to poll via
    get_geo_grid_results."""
    init_db()
    job_id = submit_geo_grid_job(
        workspace_id,
        keyword,
        center_lat,
        center_lng,
        radius_km,
        grid_size,
        target_place_id=target_place_id,
        competitor_place_ids=competitor_place_ids,
    )
    log.info("mcp_run_geo_grid_scan", extra={"job_id": job_id, "workspace_id": workspace_id, "keyword": keyword})
    return {"job_id": job_id, "status": "pending"}


@mcp.tool
def get_geo_grid_results(job_id: str) -> dict:
    """Poll a geo-grid scan job's status and its per-point rank results so
    far - safe to call while status is still `running`."""
    with session_scope() as session:
        job = session.get(ScrapeJob, job_id)
        if job is None:
            return {"job_id": job_id, "status": "not_found", "target": None, "points": [], "summary": {}}

        params = json.loads(job.params_json) if job.params_json else {}
        target_place_id = params.get("target_place_id")
        competitor_place_ids = params.get("competitor_place_ids") or []

        scan = find_geo_grid_scan_by_scrape_job_id(session, job_id)
        points = _build_geo_grid_points(list_geo_grid_results(session, scan.id), competitor_place_ids) if scan else []

        return {
            "job_id": job.id,
            "status": job.status,
            "target": target_place_id,
            "points": points,
            "summary": _geo_grid_summary(points),
        }


@mcp.tool
def get_hot_leads(
    workspace_id: str,
    min_score: float = 0,
    limit: int = 50,
    max_digital_presence_score: float | None = None,
    business_size: str | None = None,
) -> dict:
    """Best prospects in a workspace, ranked by lead_priority_score
    descending, optionally filtered by digital-presence ceiling and/or
    business size."""
    with session_scope() as session:
        workspace = get_or_create_workspace(session, workspace_id)
        leads = list_hot_leads(
            session,
            workspace.id,
            min_score=min_score,
            limit=limit,
            max_digital_presence_score=max_digital_presence_score,
            business_size=business_size,
        )
        lead_dicts = [_lead_dict(lead) for lead in leads]
        return {"leads": lead_dicts, "count": len(lead_dicts)}


@mcp.tool
def export_leads_xlsx(
    workspace_id: str,
    output_path: str,
    business_size: str | None = None,
    min_score: float | None = None,
) -> dict:
    """Write a styled XLSX export of a workspace's businesses (all of them,
    or - when min_score is given - only those with a Lead row scoring at
    least min_score), optionally filtered by business_size."""
    with session_scope() as session:
        workspace = get_or_create_workspace(session, workspace_id)

        if min_score is not None:
            leads = list_hot_leads(
                session, workspace.id, min_score=min_score, limit=_EXPORT_ALL_LIMIT, business_size=business_size
            )
            businesses = [lead.business for lead in leads if lead.business is not None]
        else:
            businesses = list_businesses_for_workspace(session, workspace.id)
            if business_size is not None:
                businesses = [b for b in businesses if b.business_size == business_size]

        path = export_businesses_xlsx(businesses, output_path)
        log.info("mcp_export_leads_xlsx", extra={"workspace_id": workspace_id, "row_count": len(businesses)})
        return {"file_path": str(path), "row_count": len(businesses)}


# Default cap on how many not-yet-enriched leads enrich_leads() picks up
# when called with neither job_id nor lead_ids - a Batch API request per
# lead means an unbounded auto-selection could silently submit thousands of
# requests from one MCP call.
_AUTO_ENRICH_LIMIT = 200


@mcp.tool
def enrich_leads(
    workspace_id: str,
    job_id: str | None = None,
    lead_ids: list[str] | None = None,
    use_batch: bool = True,
) -> dict:
    """Submit leads for Claude enrichment (category_refined, digital_gap_summary,
    outreach_draft - see enrichment_ai/client.py) via the Batch API; returns
    immediately with an enrichment_job_id (the Anthropic batch_id) to poll via
    get_enrichment_status.

    Lead selection, in priority order: explicit lead_ids if given; otherwise
    every business scraped by job_id (auto-creating a bare Lead row for any
    business that doesn't have one yet, via get_or_create_lead_for_business);
    otherwise up to _AUTO_ENRICH_LIMIT leads in this workspace that haven't
    been enriched yet (status == "new").

    use_batch is currently the only supported path (Batch API, per the plan's
    50%-cost-off requirement) - the parameter is accepted for forward
    compatibility with a future synchronous path and is otherwise a no-op.
    """
    with session_scope() as session:
        workspace = get_or_create_workspace(session, workspace_id)

        if lead_ids:
            leads = [lead for lead in list_leads_by_ids(session, lead_ids) if lead.workspace_id == workspace.id]
        elif job_id:
            businesses = list_businesses_for_job(session, job_id)
            leads = [
                get_or_create_lead_for_business(session, workspace_id=workspace.id, business=business)
                for business in businesses
            ]
        else:
            leads = list_leads_needing_enrichment(session, workspace.id, limit=_AUTO_ENRICH_LIMIT)

        if not leads:
            return {"enrichment_job_id": None, "status": "no_leads", "lead_count": 0}

        try:
            batch_id = submit_enrichment_batch(leads)
        except MissingApiKeyError as exc:
            log.warning("mcp_enrich_leads_missing_api_key", extra={"workspace_id": workspace_id})
            return {"enrichment_job_id": None, "status": "error", "lead_count": len(leads), "error": str(exc)}

        log.info(
            "mcp_enrich_leads",
            extra={"enrichment_job_id": batch_id, "workspace_id": workspace_id, "lead_count": len(leads)},
        )
        return {"enrichment_job_id": batch_id, "status": "pending", "lead_count": len(leads)}


@mcp.tool
def get_enrichment_status(enrichment_job_id: str) -> dict:
    """Poll a Claude enrichment batch's status; once results are ready,
    writes each lead's category_refined/enrichment_summary/outreach_draft
    (status -> "enriched") and returns them alongside per-lead status for
    anything that failed to parse or errored server-side."""
    with session_scope() as session:
        try:
            status = poll_enrichment_batch(session, enrichment_job_id)
        except MissingApiKeyError as exc:
            return {
                "status": "error",
                "completed_count": 0,
                "total_count": 0,
                "results": [],
                "error": str(exc),
            }
        log.info(
            "mcp_get_enrichment_status",
            extra={
                "enrichment_job_id": enrichment_job_id,
                "status": status["status"],
                "completed_count": status["completed_count"],
                "total_count": status["total_count"],
            },
        )
        return status


def main() -> None:
    """Console-script entry point (see pyproject.toml's [project.scripts]):
    runs this FastMCP server over stdio, the standard transport for a local
    MCP server launched as a subprocess by an MCP host."""
    configure_logging()
    init_db()
    mcp.run()


if __name__ == "__main__":
    main()
