from gbpleadgen.db.repository import (
    count_businesses_by_normalized_name,
    create_scrape_job,
    find_business_by_content_hash,
    find_business_by_place_id,
    get_or_create_workspace,
    list_businesses_for_job,
    mark_job_completed,
    mark_job_failed,
    mark_job_running,
    upsert_business,
    write_dead_letter,
)
from gbpleadgen.schemas.models import BusinessSummary


def test_get_or_create_workspace_is_idempotent(db_session):
    ws1 = get_or_create_workspace(db_session, "acme")
    ws2 = get_or_create_workspace(db_session, "acme")
    assert ws1.id == ws2.id


def test_create_and_transition_scrape_job(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    job = create_scrape_job(
        db_session, workspace_id=ws.id, job_type="keyword_search",
        query="restaurant", location="Kolkata", max_results=50,
    )
    assert job.status == "pending"

    mark_job_running(db_session, job)
    assert job.status == "running"
    assert job.started_at is not None

    mark_job_completed(db_session, job, result_count=5)
    assert job.status == "completed"
    assert job.result_count == 5
    assert job.finished_at is not None


def test_mark_job_failed(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    job = create_scrape_job(
        db_session, workspace_id=ws.id, job_type="keyword_search",
        query="restaurant", location="Kolkata", max_results=50,
    )
    mark_job_failed(db_session, job, "circuit breaker open")
    assert job.status == "failed"
    assert job.error_message == "circuit breaker open"


def test_upsert_business_creates_new_row(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    summary = BusinessSummary(place_id="cid123", name="Bhojohori Manna", content_hash="hash1")

    business, created = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary)
    assert created is True
    assert business.name == "Bhojohori Manna"
    assert find_business_by_place_id(db_session, ws.id, "cid123") is not None


def test_upsert_business_dedupes_by_place_id(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    summary1 = BusinessSummary(place_id="cid123", name="Bhojohori Manna", rating=4.0)
    summary2 = BusinessSummary(place_id="cid123", name="Bhojohori Manna", rating=4.5)

    b1, created1 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary1)
    b2, created2 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary2)

    assert created1 is True
    assert created2 is False
    assert b1.id == b2.id
    assert b2.rating == 4.5


def test_upsert_business_dedupes_by_content_hash_when_no_place_id(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    summary1 = BusinessSummary(name="No Place Id Cafe", content_hash="samehash")
    summary2 = BusinessSummary(name="No Place Id Cafe", content_hash="samehash", rating=3.5)

    b1, created1 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary1)
    b2, created2 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary2)

    assert created1 is True
    assert created2 is False
    assert b1.id == b2.id
    assert find_business_by_content_hash(db_session, ws.id, "samehash") is not None


def test_upsert_business_dedupes_by_fuzzy_name_and_address_when_no_exact_match(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    summary1 = BusinessSummary(
        name="Bhojohori Manna", address_raw="123 Main St, Kolkata, WB 700001", rating=4.0,
    )
    # Different place_id/content_hash (as a re-scrape would have, e.g. no
    # place_id captured this time), minor free-text drift in both fields.
    summary2 = BusinessSummary(
        name="BHOJOHORI   MANNA", address_raw="123, Main Street, Kolkata, West Bengal 700001", rating=4.5,
    )

    b1, created1 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary1)
    b2, created2 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary2)

    assert created1 is True
    assert created2 is False
    assert b1.id == b2.id
    assert b2.rating == 4.5


def test_upsert_business_fuzzy_dedup_does_not_merge_different_chain_branches(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    summary1 = BusinessSummary(name="Bhojohori Manna", address_raw="123 Park Street, Kolkata, WB 700016")
    summary2 = BusinessSummary(name="Bhojohori Manna", address_raw="45 Salt Lake Sector 5, Kolkata, WB 700091")

    b1, created1 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary1)
    b2, created2 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary2)

    assert created1 is True
    assert created2 is True
    assert b1.id != b2.id


def test_upsert_business_fuzzy_dedup_skipped_when_no_address(db_session):
    # No address on either side (chain-detection scenario, see
    # test_count_businesses_by_normalized_name) - fuzzy pass must not fire,
    # so same-name businesses stay distinct rows rather than being merged.
    ws = get_or_create_workspace(db_session, "acme")
    summary1 = BusinessSummary(place_id="cidA", name="Chain Branch")
    summary2 = BusinessSummary(place_id="cidB", name="Chain Branch")

    b1, created1 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary1)
    b2, created2 = upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=summary2)

    assert created1 is True
    assert created2 is True
    assert b1.id != b2.id


def test_upsert_business_scoped_per_workspace(db_session):
    ws1 = get_or_create_workspace(db_session, "acme")
    ws2 = get_or_create_workspace(db_session, "other")
    summary = BusinessSummary(place_id="cid_shared", name="Shared Named Biz")

    b1, created1 = upsert_business(db_session, workspace_id=ws1.id, source_job_id=None, summary=summary)
    b2, created2 = upsert_business(db_session, workspace_id=ws2.id, source_job_id=None, summary=summary)

    # Same place_id in two different workspaces = two separate rows (multi-tenant isolation).
    assert created1 is True
    assert created2 is True
    assert b1.id != b2.id


def test_count_businesses_by_normalized_name(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    for i in range(3):
        upsert_business(
            db_session, workspace_id=ws.id, source_job_id=None,
            summary=BusinessSummary(place_id=f"cid{i}", name="Chain Branch"),
        )
    count = count_businesses_by_normalized_name(db_session, ws.id, "chain branch")
    assert count == 3


def test_list_businesses_for_job(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    job = create_scrape_job(
        db_session, workspace_id=ws.id, job_type="keyword_search",
        query="cafe", location="Kolkata", max_results=10,
    )
    upsert_business(db_session, workspace_id=ws.id, source_job_id=job.id, summary=BusinessSummary(name="A", place_id="a"))
    upsert_business(db_session, workspace_id=ws.id, source_job_id=job.id, summary=BusinessSummary(name="B", place_id="b"))
    upsert_business(db_session, workspace_id=ws.id, source_job_id=None, summary=BusinessSummary(name="C", place_id="c"))

    results = list_businesses_for_job(db_session, job.id)
    assert {b.name for b in results} == {"A", "B"}


def test_write_dead_letter(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    job = create_scrape_job(
        db_session, workspace_id=ws.id, job_type="keyword_search",
        query="cafe", location="Kolkata", max_results=10,
    )
    entry = write_dead_letter(
        db_session,
        scrape_job_id=job.id,
        item_context={"place_id": "bad1"},
        failure_reason="selector_all_missed",
        attempt_count=4,
    )
    assert entry.scrape_job_id == job.id
    assert entry.attempt_count == 4
