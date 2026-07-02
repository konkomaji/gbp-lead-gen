"""CRUD + dedup queries.

Dedup strategy: place_id is unique per workspace when present (Google's own
stable identifier). When place_id is missing/unreliable, content_hash
(name+address+phone+website+category+claimed_status) is used as a secondary
dedup signal so re-scraping the same area doesn't create duplicate rows.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from gbpleadgen.db.models import (
    Business,
    BusinessPhone,
    DeadLetterJob,
    DigitalPresenceScore,
    GeoGridResult,
    GeoGridScan,
    Lead,
    ScrapeJob,
    Workspace,
)
from gbpleadgen.dedup.fuzzy_match import find_likely_duplicate
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.schemas.models import BusinessSummary

log = get_logger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# Fields that feed content_hash - deliberately excludes volatile fields
# (rating, review_count, photo_count) that drift between scrapes of the same
# unchanged listing, so a rescan doesn't treat "3 more reviews since last
# week" as a meaningful content change worth rewriting.
def compute_content_hash(summary: BusinessSummary) -> str:
    """sha256 over name+address_raw+phone_raw+website+category_raw+claimed,
    normalized (stripped/lowercased where it's free-text) so incidental
    whitespace/casing drift between scrapes doesn't spuriously flip the
    hash. Used both as a secondary dedup key (see find_business_by_content_hash)
    and, by the CLI's --rescan flag, to detect "nothing actually changed
    since last scrape" so re-scraping the same area is cheap."""
    parts = [
        (summary.name or "").strip().lower(),
        (summary.address_raw or "").strip().lower(),
        (summary.phone_raw or "").strip().lower(),
        (summary.website or "").strip().lower(),
        (summary.category_raw or "").strip().lower(),
        str(summary.claimed),
    ]
    digest_input = "|".join(parts).encode("utf-8")
    return hashlib.sha256(digest_input).hexdigest()


# --- Workspaces ---

def get_or_create_workspace(session: Session, name: str) -> Workspace:
    workspace = session.execute(select(Workspace).where(Workspace.name == name)).scalar_one_or_none()
    if workspace is not None:
        return workspace
    workspace = Workspace(name=name)
    session.add(workspace)
    session.flush()
    log.info("workspace_created", extra={"workspace_name": name, "workspace_id": workspace.id})
    return workspace


def list_workspaces(session: Session) -> list[Workspace]:
    """All workspaces, alphabetical by name - backs the desktop UI's
    workspace switcher dropdown (Phase 7)."""
    stmt = select(Workspace).order_by(Workspace.name)
    return list(session.execute(stmt).scalars().all())


# --- Scrape jobs ---

def create_scrape_job(
    session: Session,
    *,
    workspace_id: str,
    job_type: str,
    query: str | None,
    location: str | None,
    max_results: int | None,
    params: dict | None = None,
) -> ScrapeJob:
    job = ScrapeJob(
        workspace_id=workspace_id,
        job_type=job_type,
        status="pending",
        query=query,
        location=location,
        max_results=max_results,
        params_json=json.dumps(params or {}),
    )
    session.add(job)
    session.flush()
    return job


def mark_job_running(session: Session, job: ScrapeJob) -> None:
    job.status = "running"
    job.started_at = _utcnow()
    session.flush()


def mark_job_completed(session: Session, job: ScrapeJob, result_count: int) -> None:
    job.status = "completed"
    job.finished_at = _utcnow()
    job.result_count = result_count
    session.flush()


def mark_job_failed(session: Session, job: ScrapeJob, error_message: str) -> None:
    job.status = "failed"
    job.finished_at = _utcnow()
    job.error_message = error_message
    session.flush()


def update_checkpoint(session: Session, job: ScrapeJob, checkpoint_json: str) -> None:
    job.checkpoint_state_json = checkpoint_json
    session.flush()


# --- Dead letter queue ---

def write_dead_letter(
    session: Session,
    *,
    scrape_job_id: str,
    item_context: dict,
    failure_reason: str,
    attempt_count: int,
) -> DeadLetterJob:
    entry = DeadLetterJob(
        scrape_job_id=scrape_job_id,
        item_context_json=json.dumps(item_context, default=str),
        failure_reason=failure_reason,
        attempt_count=attempt_count,
        last_attempted_at=_utcnow(),
    )
    session.add(entry)
    session.flush()
    log.warning(
        "dead_letter_written",
        extra={"scrape_job_id": scrape_job_id, "failure_reason": failure_reason, "attempt_count": attempt_count},
    )
    return entry


# --- Businesses (upsert / dedup) ---

def find_business_by_place_id(session: Session, workspace_id: str, place_id: str) -> Business | None:
    return session.execute(
        select(Business).where(Business.workspace_id == workspace_id, Business.place_id == place_id)
    ).scalar_one_or_none()


def find_business_by_content_hash(session: Session, workspace_id: str, content_hash: str) -> Business | None:
    return session.execute(
        select(Business).where(Business.workspace_id == workspace_id, Business.content_hash == content_hash)
    ).scalar_one_or_none()


def count_businesses_by_normalized_name(session: Session, workspace_id: str, normalized_name: str) -> int:
    """Used by sizing/business_size.py chain detection: how many businesses
    in this workspace share this normalized name (case/whitespace-insensitive)."""
    return session.execute(
        select(func.count()).select_from(Business).where(
            Business.workspace_id == workspace_id,
            func.lower(func.trim(Business.name)) == normalized_name,
        )
    ).scalar_one()


def upsert_business(
    session: Session,
    *,
    workspace_id: str,
    source_job_id: str | None,
    summary: BusinessSummary,
) -> tuple[Business, bool]:
    """Insert or update a Business row for this workspace.

    Dedup order: place_id match first (Google's stable ID), then
    content_hash match (covers listings Google didn't expose a place_id
    for), then a fuzzy name+address match (see dedup/fuzzy_match.py) as a
    last resort for re-scrapes where free-text drifted just enough to miss
    both exact keys (casing/whitespace/punctuation). The fuzzy pass only
    runs when summary has an address_raw, and only compares against
    existing businesses that also have one - per fuzzy_match's own
    fail-closed design, address corroboration is required before two
    records are treated as the same physical business. Without it (e.g. a
    chain's branches sharing an identical name but no captured address) a
    name-only match would risk silently merging genuinely distinct
    locations, so it's skipped entirely in that case and a new row is
    created instead. Returns (business, created) where created=True for
    new rows.
    """
    existing: Business | None = None
    if summary.place_id:
        existing = find_business_by_place_id(session, workspace_id, summary.place_id)
    if existing is None and summary.content_hash:
        existing = find_business_by_content_hash(session, workspace_id, summary.content_hash)
    if existing is None and summary.address_raw:
        candidates = [
            b for b in list_businesses_for_workspace(session, workspace_id) if b.address_raw
        ]
        existing = find_likely_duplicate(summary, candidates)

    now = _utcnow()

    if existing is not None:
        existing.name = summary.name
        existing.category_raw = summary.category_raw
        existing.category_normalized = summary.category_normalized
        existing.address_raw = summary.address_raw
        existing.address_pin_code = summary.address_pin_code
        existing.address_district = summary.address_district
        existing.address_city = summary.address_city
        existing.address_state = summary.address_state
        existing.lat = summary.lat
        existing.lng = summary.lng
        existing.phone_raw = summary.phone_raw
        existing.website = summary.website
        existing.rating = summary.rating
        existing.review_count = summary.review_count
        existing.hours_json = json.dumps(summary.hours.model_dump()) if summary.hours else None
        existing.claimed = summary.claimed
        existing.verified = summary.verified
        existing.photo_count = summary.photo_count
        existing.business_size = summary.business_size
        existing.is_chain = summary.is_chain
        existing.content_hash = summary.content_hash
        existing.last_seen_at = now
        existing.last_scraped_at = now
        if source_job_id:
            existing.source_job_id = source_job_id
        session.flush()
        return existing, False

    business = Business(
        workspace_id=workspace_id,
        place_id=summary.place_id,
        name=summary.name,
        category_raw=summary.category_raw,
        category_normalized=summary.category_normalized,
        address_raw=summary.address_raw,
        address_pin_code=summary.address_pin_code,
        address_district=summary.address_district,
        address_city=summary.address_city,
        address_state=summary.address_state,
        lat=summary.lat,
        lng=summary.lng,
        phone_raw=summary.phone_raw,
        website=summary.website,
        rating=summary.rating,
        review_count=summary.review_count,
        hours_json=json.dumps(summary.hours.model_dump()) if summary.hours else None,
        claimed=summary.claimed,
        verified=summary.verified,
        photo_count=summary.photo_count,
        business_size=summary.business_size,
        is_chain=summary.is_chain,
        content_hash=summary.content_hash,
        first_seen_at=now,
        last_seen_at=now,
        last_scraped_at=now,
        source_job_id=source_job_id,
    )
    session.add(business)
    session.flush()
    return business, True


def list_businesses_for_job(session: Session, source_job_id: str) -> list[Business]:
    return list(
        session.execute(select(Business).where(Business.source_job_id == source_job_id)).scalars().all()
    )


def list_businesses_for_workspace(session: Session, workspace_id: str) -> list[Business]:
    return list(
        session.execute(select(Business).where(Business.workspace_id == workspace_id)).scalars().all()
    )


def list_businesses_by_ids(session: Session, business_ids: list[str]) -> list[Business]:
    """Backs the desktop UI's leads-table XLSX export (Phase 7), which needs
    the underlying Business rows for a filtered set of Lead.business_id."""
    if not business_ids:
        return []
    return list(session.execute(select(Business).where(Business.id.in_(business_ids))).scalars().all())


def touch_business_last_seen(session: Session, business: Business) -> None:
    """Rescan fast-path: content_hash is unchanged since the last scrape, so
    skip rewriting every field, but still record that we saw this business
    again (keeps last_seen_at meaningful for "still open/listed" reporting)."""
    business.last_seen_at = _utcnow()
    session.flush()


# --- Business phones (Phase 2) ---

def upsert_business_phone(
    session: Session,
    *,
    business_id: str,
    phone_e164: str | None,
    phone_type: str | None,
    source: str | None,
    role_tag: str | None,
    confidence_score: float | None,
    extracted_context: str | None,
) -> BusinessPhone:
    """Insert or update a BusinessPhone row, deduped on (business_id,
    phone_e164, source) - the same number can legitimately show up from two
    sources (gbp_listing vs website_contact_page), those are kept as
    separate rows, but re-extracting the same number from the same source
    (e.g. re-running enrich-leads) updates the existing row in place rather
    than accumulating duplicates."""
    existing: BusinessPhone | None = None
    if phone_e164:
        existing = session.execute(
            select(BusinessPhone).where(
                BusinessPhone.business_id == business_id,
                BusinessPhone.phone_e164 == phone_e164,
                BusinessPhone.source == source,
            )
        ).scalar_one_or_none()

    if existing is not None:
        existing.phone_type = phone_type
        existing.role_tag = role_tag
        existing.confidence_score = confidence_score
        existing.extracted_context = extracted_context
        session.flush()
        return existing

    phone = BusinessPhone(
        business_id=business_id,
        phone_e164=phone_e164,
        phone_type=phone_type,
        source=source,
        role_tag=role_tag,
        confidence_score=confidence_score,
        extracted_context=extracted_context,
    )
    session.add(phone)
    session.flush()
    return phone


def list_phones_for_business(session: Session, business_id: str) -> list[BusinessPhone]:
    return list(
        session.execute(
            select(BusinessPhone).where(BusinessPhone.business_id == business_id)
        ).scalars().all()
    )


# --- Digital presence scores (Phase 2) ---

def upsert_digital_presence_score(
    session: Session,
    *,
    business_id: str,
    score: float | None,
    has_facebook: bool | None,
    facebook_url: str | None,
    has_instagram: bool | None,
    instagram_url: str | None,
    gbp_claimed_signal: bool | None,
    review_velocity: float | None,
    photo_count_signal: int | None,
) -> DigitalPresenceScore:
    """One row per business: digital_presence_scores has no unique
    constraint in models.py, so this looks up the most-recent existing row
    (by computed_at) for business_id and updates it in place, inserting only
    when none exists yet."""
    existing = session.execute(
        select(DigitalPresenceScore)
        .where(DigitalPresenceScore.business_id == business_id)
        .order_by(DigitalPresenceScore.computed_at.desc())
    ).scalars().first()

    now = _utcnow()

    if existing is not None:
        existing.score = score
        existing.has_facebook = has_facebook
        existing.facebook_url = facebook_url
        existing.has_instagram = has_instagram
        existing.instagram_url = instagram_url
        existing.gbp_claimed_signal = gbp_claimed_signal
        existing.review_velocity = review_velocity
        existing.photo_count_signal = photo_count_signal
        existing.computed_at = now
        session.flush()
        return existing

    row = DigitalPresenceScore(
        business_id=business_id,
        score=score,
        has_facebook=has_facebook,
        facebook_url=facebook_url,
        has_instagram=has_instagram,
        instagram_url=instagram_url,
        gbp_claimed_signal=gbp_claimed_signal,
        review_velocity=review_velocity,
        photo_count_signal=photo_count_signal,
        computed_at=now,
    )
    session.add(row)
    session.flush()
    return row


def list_businesses_missing_digital_presence_score(
    session: Session, workspace_id: str, limit: int
) -> list[Business]:
    """Candidates for `enrich-leads`: businesses in this workspace with no
    digital_presence_scores row yet at all."""
    return list(
        session.execute(
            select(Business)
            .outerjoin(DigitalPresenceScore, DigitalPresenceScore.business_id == Business.id)
            .where(Business.workspace_id == workspace_id, DigitalPresenceScore.id.is_(None))
            .limit(limit)
        ).scalars().all()
    )


# --- Geo-grid rank tracking (Phase 3) ---

def create_geo_grid_scan(
    session: Session,
    *,
    workspace_id: str,
    scrape_job_id: str | None,
    keyword: str | None,
    center_lat: float,
    center_lng: float,
    radius_km: float,
    grid_size: int,
    competitor_place_ids: list[str] | None = None,
) -> GeoGridScan:
    scan = GeoGridScan(
        workspace_id=workspace_id,
        scrape_job_id=scrape_job_id,
        keyword=keyword,
        center_lat=center_lat,
        center_lng=center_lng,
        radius_km=radius_km,
        grid_size=grid_size,
        competitor_list_json=json.dumps(competitor_place_ids or []),
    )
    session.add(scan)
    session.flush()
    log.info(
        "geo_grid_scan_created",
        extra={"scan_id": scan.id, "workspace_id": workspace_id, "keyword": keyword, "grid_size": grid_size},
    )
    return scan


def record_geo_grid_result(
    session: Session,
    *,
    geo_grid_scan_id: str,
    grid_point_lat: float,
    grid_point_lng: float,
    business_id: str | None,
    target_business_flag: bool,
    rank_position: int | None,
    place_id: str | None = None,
) -> GeoGridResult:
    """place_id is stored directly (in addition to the best-effort business_id
    FK) so a caller can identify which tracked place a row belongs to even
    when that place hasn't been scraped into a Business row in this
    workspace yet - see GeoGridResult.place_id's docstring in db/models.py."""
    result = GeoGridResult(
        geo_grid_scan_id=geo_grid_scan_id,
        grid_point_lat=grid_point_lat,
        grid_point_lng=grid_point_lng,
        place_id=place_id,
        business_id=business_id,
        target_business_flag=target_business_flag,
        rank_position=rank_position,
        scraped_at=_utcnow(),
    )
    session.add(result)
    session.flush()
    return result


def list_geo_grid_results(session: Session, geo_grid_scan_id: str) -> list[GeoGridResult]:
    return list(
        session.execute(
            select(GeoGridResult).where(GeoGridResult.geo_grid_scan_id == geo_grid_scan_id)
        ).scalars().all()
    )


def find_geo_grid_scan_by_scrape_job_id(session: Session, scrape_job_id: str) -> GeoGridScan | None:
    """Used by the MCP server's get_geo_grid_results poller: a geo-grid scan
    is created (see create_geo_grid_scan) as soon as run_geo_grid_scan starts,
    so this returns None while the backing job is still `pending` and the
    scan row once it's `running`/`completed`. Most-recent-first in case a
    job_id was ever resubmitted (shouldn't normally happen)."""
    return session.execute(
        select(GeoGridScan)
        .where(GeoGridScan.scrape_job_id == scrape_job_id)
        .order_by(GeoGridScan.created_at.desc())
    ).scalars().first()


# --- Leads (Phase 4 composite scoring / MCP) ---

def upsert_lead(
    session: Session,
    *,
    workspace_id: str,
    business_id: str,
    digital_presence_score: float | None,
    best_geo_rank: int | None,
    phone_confidence: float | None,
    lead_priority_score: float,
) -> Lead:
    """Insert or update a Lead row, deduped on the (workspace_id, business_id)
    unique constraint (uq_leads_workspace_business_id in models.py) - re-running
    scoring for a business updates its existing lead in place rather than
    accumulating duplicate rows."""
    existing = session.execute(
        select(Lead).where(Lead.workspace_id == workspace_id, Lead.business_id == business_id)
    ).scalar_one_or_none()

    if existing is not None:
        existing.digital_presence_score = digital_presence_score
        existing.best_geo_rank = best_geo_rank
        existing.phone_confidence = phone_confidence
        existing.lead_priority_score = lead_priority_score
        session.flush()
        return existing

    lead = Lead(
        workspace_id=workspace_id,
        business_id=business_id,
        digital_presence_score=digital_presence_score,
        best_geo_rank=best_geo_rank,
        phone_confidence=phone_confidence,
        lead_priority_score=lead_priority_score,
    )
    session.add(lead)
    session.flush()
    return lead


def update_lead_enrichment(
    session: Session,
    lead_id: str,
    *,
    category_refined: str | None,
    enrichment_summary: str | None,
    outreach_draft: str | None,
    status: str = "enriched",
) -> Lead | None:
    """Write Claude enrichment output (see enrichment_ai/client.py) back onto
    an existing Lead row. Returns None (rather than raising) if the lead_id
    doesn't exist - a batch result referencing a since-deleted lead shouldn't
    take down the rest of poll_enrichment_batch's result processing."""
    lead = session.get(Lead, lead_id)
    if lead is None:
        log.warning("update_lead_enrichment_lead_not_found", extra={"lead_id": lead_id})
        return None

    lead.category_refined = category_refined
    lead.enrichment_summary = enrichment_summary
    lead.outreach_draft = outreach_draft
    lead.status = status
    session.flush()
    return lead


def list_leads_by_ids(session: Session, lead_ids: list[str]) -> list[Lead]:
    if not lead_ids:
        return []
    return list(session.execute(select(Lead).where(Lead.id.in_(lead_ids))).scalars().all())


def list_leads_needing_enrichment(session: Session, workspace_id: str, limit: int) -> list[Lead]:
    """Candidates for `enrich_leads` when called with neither job_id nor
    lead_ids: every lead in this workspace that hasn't been enriched yet."""
    return list(
        session.execute(
            select(Lead)
            .where(Lead.workspace_id == workspace_id, Lead.status == "new")
            .limit(limit)
        ).scalars().all()
    )


def get_or_create_lead_for_business(
    session: Session,
    *,
    workspace_id: str,
    business: Business,
) -> Lead:
    """Ensure a Lead row exists for a business scraped by a given job, so
    `enrich_leads(job_id=...)` works even when Phase 4's explicit lead-scoring
    step hasn't been run for it yet. Reuses whatever DigitalPresenceScore
    already exists (most-recent by computed_at, same convention as
    upsert_digital_presence_score) and lead_scoring's composite formula;
    missing geo-rank/phone-confidence inputs degrade to that formula's own
    documented neutral defaults rather than being guessed here."""
    from gbpleadgen.lead_scoring import compute_lead_priority_score

    existing = session.execute(
        select(Lead).where(Lead.workspace_id == workspace_id, Lead.business_id == business.id)
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    latest_score = session.execute(
        select(DigitalPresenceScore)
        .where(DigitalPresenceScore.business_id == business.id)
        .order_by(DigitalPresenceScore.computed_at.desc())
    ).scalars().first()
    digital_presence_score = latest_score.score if latest_score else None

    priority_score = compute_lead_priority_score(digital_presence_score, None, None)
    return upsert_lead(
        session,
        workspace_id=workspace_id,
        business_id=business.id,
        digital_presence_score=digital_presence_score,
        best_geo_rank=None,
        phone_confidence=None,
        lead_priority_score=priority_score,
    )


def list_hot_leads(
    session: Session,
    workspace_id: str,
    min_score: float = 0,
    limit: int = 50,
    max_digital_presence_score: float | None = None,
    business_size: str | None = None,
) -> list[Lead]:
    """Filter set matching the plan's get_hot_leads MCP tool: score floor,
    optional digital-presence ceiling (i.e. "only businesses with weak-enough
    web presence"), optional business_size (joins to Business), ordered by
    lead_priority_score descending (best prospects first)."""
    stmt = (
        select(Lead)
        .join(Business, Business.id == Lead.business_id)
        .where(Lead.workspace_id == workspace_id, Lead.lead_priority_score >= min_score)
    )
    if max_digital_presence_score is not None:
        stmt = stmt.where(Lead.digital_presence_score <= max_digital_presence_score)
    if business_size is not None:
        stmt = stmt.where(Business.business_size == business_size)
    stmt = stmt.order_by(Lead.lead_priority_score.desc()).limit(limit)
    return list(session.execute(stmt).scalars().all())
