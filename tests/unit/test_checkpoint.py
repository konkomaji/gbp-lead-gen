from gbpleadgen.db.repository import create_scrape_job, get_or_create_workspace
from gbpleadgen.jobs.checkpoint import advance_checkpoint, load_checkpoint, save_checkpoint
from gbpleadgen.schemas.models import CheckpointState


def _make_job(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    return create_scrape_job(
        db_session, workspace_id=ws.id, job_type="keyword_search",
        query="restaurant", location="Kolkata", max_results=100,
    )


def test_load_checkpoint_fresh_job_returns_zero_state(db_session):
    job = _make_job(db_session)
    state = load_checkpoint(job)
    assert state.processed_count == 0
    assert state.seen_place_ids == []


def test_save_and_load_checkpoint_roundtrip(db_session):
    job = _make_job(db_session)
    state = CheckpointState(processed_count=10, last_batch_index=1, seen_place_ids=["a", "b"])
    save_checkpoint(db_session, job, state)

    reloaded = load_checkpoint(job)
    assert reloaded.processed_count == 10
    assert reloaded.seen_place_ids == ["a", "b"]
    assert reloaded.updated_at is not None


def test_load_checkpoint_corrupt_json_falls_back_to_zero_state(db_session):
    job = _make_job(db_session)
    job.checkpoint_state_json = "{not valid json"
    state = load_checkpoint(job)
    assert state.processed_count == 0


def test_advance_checkpoint_merges_and_dedupes_place_ids(db_session):
    job = _make_job(db_session)
    state = CheckpointState()

    state = advance_checkpoint(db_session, job, state, new_place_ids=["a", "b"], scroll_position=100)
    assert state.processed_count == 2
    assert state.last_batch_index == 1

    state = advance_checkpoint(db_session, job, state, new_place_ids=["b", "c"], scroll_position=200)
    assert state.processed_count == 4  # counts every processed item, dupes included
    assert state.seen_place_ids == ["a", "b", "c"]  # set-dedup on seen_place_ids itself
    assert state.last_batch_index == 2
    assert state.last_scroll_position == 200

    persisted = load_checkpoint(job)
    assert persisted.seen_place_ids == ["a", "b", "c"]
