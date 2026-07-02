from gbpleadgen.db.repository import (
    get_or_create_workspace,
    list_hot_leads,
    upsert_business,
    upsert_lead,
)
from gbpleadgen.schemas.models import BusinessSummary


def _make_business(session, workspace_id, *, place_id, name, business_size=None):
    business, _ = upsert_business(
        session, workspace_id=workspace_id, source_job_id=None,
        summary=BusinessSummary(place_id=place_id, name=name, business_size=business_size),
    )
    return business


def test_upsert_lead_creates_new_row(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    business = _make_business(db_session, ws.id, place_id="b1", name="Cafe One")

    lead = upsert_lead(
        db_session, workspace_id=ws.id, business_id=business.id,
        digital_presence_score=20.0, best_geo_rank=5, phone_confidence=0.8,
        lead_priority_score=75.0,
    )
    assert lead.workspace_id == ws.id
    assert lead.business_id == business.id
    assert lead.lead_priority_score == 75.0


def test_upsert_lead_is_idempotent_on_workspace_and_business(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    business = _make_business(db_session, ws.id, place_id="b1", name="Cafe One")

    lead1 = upsert_lead(
        db_session, workspace_id=ws.id, business_id=business.id,
        digital_presence_score=20.0, best_geo_rank=5, phone_confidence=0.8,
        lead_priority_score=75.0,
    )
    lead2 = upsert_lead(
        db_session, workspace_id=ws.id, business_id=business.id,
        digital_presence_score=10.0, best_geo_rank=2, phone_confidence=0.9,
        lead_priority_score=60.0,
    )
    assert lead1.id == lead2.id
    assert lead2.digital_presence_score == 10.0
    assert lead2.lead_priority_score == 60.0


def test_list_hot_leads_orders_by_priority_descending(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    b1 = _make_business(db_session, ws.id, place_id="b1", name="Low Priority Biz")
    b2 = _make_business(db_session, ws.id, place_id="b2", name="High Priority Biz")

    upsert_lead(
        db_session, workspace_id=ws.id, business_id=b1.id,
        digital_presence_score=80.0, best_geo_rank=1, phone_confidence=0.2,
        lead_priority_score=20.0,
    )
    upsert_lead(
        db_session, workspace_id=ws.id, business_id=b2.id,
        digital_presence_score=5.0, best_geo_rank=None, phone_confidence=0.9,
        lead_priority_score=90.0,
    )

    results = list_hot_leads(db_session, ws.id)
    assert [lead.business_id for lead in results] == [b2.id, b1.id]


def test_list_hot_leads_filters_by_min_score(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    b1 = _make_business(db_session, ws.id, place_id="b1", name="Low Priority Biz")
    b2 = _make_business(db_session, ws.id, place_id="b2", name="High Priority Biz")

    upsert_lead(
        db_session, workspace_id=ws.id, business_id=b1.id,
        digital_presence_score=80.0, best_geo_rank=1, phone_confidence=0.2,
        lead_priority_score=20.0,
    )
    upsert_lead(
        db_session, workspace_id=ws.id, business_id=b2.id,
        digital_presence_score=5.0, best_geo_rank=None, phone_confidence=0.9,
        lead_priority_score=90.0,
    )

    results = list_hot_leads(db_session, ws.id, min_score=50)
    assert [lead.business_id for lead in results] == [b2.id]


def test_list_hot_leads_filters_by_max_digital_presence_score(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    b1 = _make_business(db_session, ws.id, place_id="b1", name="Strong Presence Biz")
    b2 = _make_business(db_session, ws.id, place_id="b2", name="Weak Presence Biz")

    upsert_lead(
        db_session, workspace_id=ws.id, business_id=b1.id,
        digital_presence_score=80.0, best_geo_rank=1, phone_confidence=0.9,
        lead_priority_score=70.0,
    )
    upsert_lead(
        db_session, workspace_id=ws.id, business_id=b2.id,
        digital_presence_score=5.0, best_geo_rank=None, phone_confidence=0.9,
        lead_priority_score=90.0,
    )

    results = list_hot_leads(db_session, ws.id, max_digital_presence_score=30.0)
    assert [lead.business_id for lead in results] == [b2.id]


def test_list_hot_leads_filters_by_business_size(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    small_biz = _make_business(db_session, ws.id, place_id="b1", name="Small Biz", business_size="small")
    large_biz = _make_business(db_session, ws.id, place_id="b2", name="Large Biz", business_size="large")

    upsert_lead(
        db_session, workspace_id=ws.id, business_id=small_biz.id,
        digital_presence_score=50.0, best_geo_rank=3, phone_confidence=0.5,
        lead_priority_score=40.0,
    )
    upsert_lead(
        db_session, workspace_id=ws.id, business_id=large_biz.id,
        digital_presence_score=50.0, best_geo_rank=3, phone_confidence=0.5,
        lead_priority_score=40.0,
    )

    results = list_hot_leads(db_session, ws.id, business_size="large")
    assert [lead.business_id for lead in results] == [large_biz.id]


def test_list_hot_leads_limit(db_session):
    ws = get_or_create_workspace(db_session, "acme")
    for i in range(5):
        business = _make_business(db_session, ws.id, place_id=f"b{i}", name=f"Biz {i}")
        upsert_lead(
            db_session, workspace_id=ws.id, business_id=business.id,
            digital_presence_score=50.0, best_geo_rank=3, phone_confidence=0.5,
            lead_priority_score=float(i),
        )

    results = list_hot_leads(db_session, ws.id, limit=2)
    assert len(results) == 2
    assert results[0].lead_priority_score == 4.0
    assert results[1].lead_priority_score == 3.0
