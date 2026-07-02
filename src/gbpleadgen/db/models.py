"""SQLAlchemy 2.0 ORM models - full data model from the plan (10 tables).

Only workspaces / scrape_jobs / businesses / dead_letter_jobs are populated
by Phase 1. The remaining tables (business_phones, digital_presence_scores,
geo_grid_scans, geo_grid_results, leads, api_keys) are schema-ready for
Phases 2-4 but intentionally unused for now.

Every operational table carries workspace_id for multi-tenant isolation.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    api_key_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    settings_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    scrape_jobs: Mapped[list["ScrapeJob"]] = relationship(back_populates="workspace", cascade="all, delete-orphan")
    businesses: Mapped[list["Business"]] = relationship(back_populates="workspace", cascade="all, delete-orphan")


class ScrapeJob(Base):
    __tablename__ = "scrape_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("workspaces.id"), nullable=False)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False, default="keyword_search")  # keyword_search|geo_grid_scan
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")  # pending|running|completed|failed|cancelled
    query: Mapped[str | None] = mapped_column(String(255), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    max_results: Mapped[int | None] = mapped_column(Integer, nullable=True)
    params_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Resume point for crash recovery - see jobs/checkpoint.py
    checkpoint_state_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    workspace: Mapped["Workspace"] = relationship(back_populates="scrape_jobs")
    businesses: Mapped[list["Business"]] = relationship(back_populates="source_job")
    dead_letter_entries: Mapped[list["DeadLetterJob"]] = relationship(back_populates="scrape_job", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_scrape_jobs_workspace_status", "workspace_id", "status"),
    )


class Business(Base):
    __tablename__ = "businesses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("workspaces.id"), nullable=False)

    place_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    name: Mapped[str] = mapped_column(String(500), nullable=False)

    category_raw: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category_normalized: Mapped[str | None] = mapped_column(String(255), nullable=True)

    address_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    address_pin_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    address_district: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address_city: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address_state: Mapped[str | None] = mapped_column(String(255), nullable=True)

    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)

    phone_raw: Mapped[str | None] = mapped_column(String(64), nullable=True)
    website: Mapped[str | None] = mapped_column(String(1000), nullable=True)

    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    review_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hours_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    claimed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    photo_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    business_size: Mapped[str | None] = mapped_column(String(16), nullable=True)  # small|medium|large
    is_chain: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_scraped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    source_job_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("scrape_jobs.id"), nullable=True)

    workspace: Mapped["Workspace"] = relationship(back_populates="businesses")
    source_job: Mapped["ScrapeJob | None"] = relationship(back_populates="businesses")
    phones: Mapped[list["BusinessPhone"]] = relationship(back_populates="business", cascade="all, delete-orphan")
    digital_presence_scores: Mapped[list["DigitalPresenceScore"]] = relationship(back_populates="business", cascade="all, delete-orphan")
    lead: Mapped["Lead | None"] = relationship(back_populates="business", cascade="all, delete-orphan", uselist=False)

    __table_args__ = (
        UniqueConstraint("workspace_id", "place_id", name="uq_businesses_workspace_place_id"),
        Index("ix_businesses_workspace_content_hash", "workspace_id", "content_hash"),
        Index("ix_businesses_workspace_name", "workspace_id", "name"),
    )


class BusinessPhone(Base):
    """Phase 2 (phone intelligence). Schema-ready, unpopulated in Phase 1."""

    __tablename__ = "business_phones"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    business_id: Mapped[str] = mapped_column(String(36), ForeignKey("businesses.id"), nullable=False)

    phone_e164: Mapped[str | None] = mapped_column(String(32), nullable=True)
    phone_type: Mapped[str | None] = mapped_column(String(16), nullable=True)  # mobile|landline|unknown
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)  # gbp_listing|website_contact_page
    role_tag: Mapped[str | None] = mapped_column(String(32), nullable=True)  # business_frontdesk|decision_maker
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0-1
    extracted_context: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    business: Mapped["Business"] = relationship(back_populates="phones")

    __table_args__ = (
        Index("ix_business_phones_business_id", "business_id"),
    )


class DigitalPresenceScore(Base):
    """Phase 2 (digital presence scoring). Schema-ready, unpopulated in Phase 1."""

    __tablename__ = "digital_presence_scores"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    business_id: Mapped[str] = mapped_column(String(36), ForeignKey("businesses.id"), nullable=False)

    score: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0-100, lower = better lead
    has_facebook: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    facebook_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    has_instagram: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    instagram_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    gbp_claimed_signal: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    review_velocity: Mapped[float | None] = mapped_column(Float, nullable=True)
    photo_count_signal: Mapped[int | None] = mapped_column(Integer, nullable=True)
    computed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    business: Mapped["Business"] = relationship(back_populates="digital_presence_scores")

    __table_args__ = (
        Index("ix_digital_presence_scores_business_id", "business_id"),
    )


class GeoGridScan(Base):
    """Phase 3 (geo-grid rank tracking). Schema-ready, unpopulated in Phase 1."""

    __tablename__ = "geo_grid_scans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("workspaces.id"), nullable=False)
    scrape_job_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("scrape_jobs.id"), nullable=True)

    keyword: Mapped[str | None] = mapped_column(String(255), nullable=True)
    center_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    center_lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    radius_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    grid_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    competitor_list_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    results: Mapped[list["GeoGridResult"]] = relationship(back_populates="scan", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_geo_grid_scans_workspace_id", "workspace_id"),
    )


class GeoGridResult(Base):
    """Phase 3 (geo-grid rank tracking). Schema-ready, unpopulated in Phase 1."""

    __tablename__ = "geo_grid_results"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    geo_grid_scan_id: Mapped[str] = mapped_column(String(36), ForeignKey("geo_grid_scans.id"), nullable=False)

    grid_point_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    grid_point_lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Stored directly (not just reachable via business_id) because a tracked
    # target/competitor place_id frequently has no matching Business row yet
    # (it hasn't been scraped into this workspace) - business_id then stays
    # NULL and place_id is the only way to know which place this row is for.
    place_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    business_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("businesses.id"), nullable=True)
    target_business_flag: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rank_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scraped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    scan: Mapped["GeoGridScan"] = relationship(back_populates="results")

    __table_args__ = (
        Index("ix_geo_grid_results_scan_id", "geo_grid_scan_id"),
        Index("ix_geo_grid_results_scan_place_id", "geo_grid_scan_id", "place_id"),
    )


class Lead(Base):
    """Phase 4 (lead scoring / MCP). Schema-ready, unpopulated in Phase 1."""

    __tablename__ = "leads"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("workspaces.id"), nullable=False)
    business_id: Mapped[str] = mapped_column(String(36), ForeignKey("businesses.id"), nullable=False)

    digital_presence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    best_geo_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    phone_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    lead_priority_score: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0-100 composite
    status: Mapped[str] = mapped_column(String(16), default="new", nullable=False)  # new|enriched|contacted|archived
    enrichment_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    outreach_draft: Mapped[str | None] = mapped_column(Text, nullable=True)
    category_refined: Mapped[str | None] = mapped_column(String(255), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    business: Mapped["Business"] = relationship(back_populates="lead")

    __table_args__ = (
        UniqueConstraint("workspace_id", "business_id", name="uq_leads_workspace_business_id"),
        Index("ix_leads_workspace_priority", "workspace_id", "lead_priority_score"),
    )


class ApiKey(Base):
    """Phase 4 (MCP server auth). Schema-ready, unpopulated in Phase 1."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("workspaces.id"), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_api_keys_workspace_id", "workspace_id"),
    )


class DeadLetterJob(Base):
    """Individual listings/grid-points that exhausted retries. The parent
    job still completes with partial results instead of one bad listing
    killing the whole batch."""

    __tablename__ = "dead_letter_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    scrape_job_id: Mapped[str] = mapped_column(String(36), ForeignKey("scrape_jobs.id"), nullable=False)

    item_context_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    scrape_job: Mapped["ScrapeJob"] = relationship(back_populates="dead_letter_entries")

    __table_args__ = (
        Index("ix_dead_letter_jobs_scrape_job_id", "scrape_job_id"),
    )
