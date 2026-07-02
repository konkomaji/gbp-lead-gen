"""Read/write helpers for scrape_jobs.checkpoint_state_json.

A crashed or killed scrape process can resume from the last checkpoint
instead of starting from zero. Checkpoints are written after every batch
of listings processed (see config.checkpoint_batch_size, default 10).
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from gbpleadgen.db.models import ScrapeJob
from gbpleadgen.db.repository import update_checkpoint
from gbpleadgen.logging_conf import get_logger
from gbpleadgen.schemas.models import CheckpointState

log = get_logger(__name__)


def load_checkpoint(job: ScrapeJob) -> CheckpointState:
    """Load the checkpoint for a job, or a fresh zero-state if none exists yet."""
    if not job.checkpoint_state_json:
        return CheckpointState()
    try:
        return CheckpointState.model_validate_json(job.checkpoint_state_json)
    except ValueError:
        log.warning("checkpoint_parse_failed", extra={"job_id": job.id})
        return CheckpointState()


def save_checkpoint(session: Session, job: ScrapeJob, state: CheckpointState) -> None:
    state.updated_at = datetime.now(timezone.utc)
    update_checkpoint(session, job, state.model_dump_json())
    log.info(
        "checkpoint_saved",
        extra={
            "job_id": job.id,
            "processed_count": state.processed_count,
            "last_batch_index": state.last_batch_index,
        },
    )


def advance_checkpoint(
    session: Session,
    job: ScrapeJob,
    state: CheckpointState,
    *,
    new_place_ids: list[str],
    scroll_position: int,
) -> CheckpointState:
    """Merge newly-processed place_ids into the checkpoint and persist it.
    Caller is responsible for calling this every `checkpoint_batch_size`
    listings (see cli/main.py / scraper/maps_search.py)."""
    seen = set(state.seen_place_ids)
    seen.update(pid for pid in new_place_ids if pid)
    state.seen_place_ids = sorted(seen)
    state.processed_count += len(new_place_ids)
    state.last_batch_index += 1
    state.last_scroll_position = scroll_position
    save_checkpoint(session, job, state)
    return state
