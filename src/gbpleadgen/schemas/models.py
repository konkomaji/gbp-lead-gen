"""Pydantic DTOs shared across CLI, scraper, and (later) MCP server.

These are transport/interchange shapes, distinct from the SQLAlchemy ORM
models in db/models.py. Keeping them separate means the MCP server (Phase 4)
and any future API layer can depend on this module without pulling in the
ORM/session machinery.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

BusinessSize = Literal["small", "medium", "large"]
JobStatus = Literal["pending", "running", "completed", "failed", "cancelled"]
JobType = Literal["keyword_search", "geo_grid_scan"]
PhoneType = Literal["mobile", "landline", "unknown"]
PhoneRole = Literal["business_frontdesk", "decision_maker"]


class BusinessHours(BaseModel):
    """Loosely-typed opening hours; Google Maps hours text varies too much
    to model rigidly in Phase 1. Kept as day -> free-text string."""

    model_config = ConfigDict(extra="allow")

    monday: str | None = None
    tuesday: str | None = None
    wednesday: str | None = None
    thursday: str | None = None
    friday: str | None = None
    saturday: str | None = None
    sunday: str | None = None


class BusinessSummary(BaseModel):
    """Canonical shape for a single scraped business listing.

    Used by listing_parser.py as its extraction output, by repository.py
    for upsert input, and (later) by the MCP server / CLI export for
    read-side shaping.
    """

    model_config = ConfigDict(extra="ignore")

    place_id: str | None = None
    name: str
    category_raw: str | None = None
    category_normalized: str | None = None

    address_raw: str | None = None
    address_pin_code: str | None = None
    address_district: str | None = None
    address_city: str | None = None
    address_state: str | None = None

    lat: float | None = None
    lng: float | None = None

    phone_raw: str | None = None
    website: str | None = None

    rating: float | None = None
    review_count: int | None = None
    hours: BusinessHours | None = None
    claimed: bool | None = None
    verified: bool | None = None
    photo_count: int | None = None

    business_size: BusinessSize | None = None
    is_chain: bool = False

    content_hash: str | None = None

    source_job_id: str | None = None
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    last_scraped_at: datetime | None = None

    # Fields extracted but not fully modeled in Phase 1; kept for forward-compat
    extra: dict[str, Any] = Field(default_factory=dict)


class ScrapeJobParams(BaseModel):
    query: str
    location: str
    max_results: int = 50
    workspace_id: str


class ScrapeJobResult(BaseModel):
    job_id: str
    status: JobStatus
    result_count: int = 0
    error_message: str | None = None
    businesses: list[BusinessSummary] = Field(default_factory=list)


class GeoGridPointRank(BaseModel):
    """Rank outcome for one geo-grid point (geo_grid.py's run_geo_grid_scan
    return shape) - target's rank_position plus each tracked competitor's,
    keyed by place_id. Kept separate from the persisted GeoGridResult rows
    (one row per business per point) so the CLI can build a rank-summary
    export directly off the in-memory scan result without a DB round-trip."""

    grid_lat: float
    grid_lng: float
    target_rank: int | None = None
    competitor_ranks: dict[str, int | None] = Field(default_factory=dict)


class CheckpointState(BaseModel):
    """Shape persisted to scrape_jobs.checkpoint_state_json."""

    processed_count: int = 0
    last_batch_index: int = 0
    seen_place_ids: list[str] = Field(default_factory=list)
    last_scroll_position: int = 0
    updated_at: datetime | None = None
