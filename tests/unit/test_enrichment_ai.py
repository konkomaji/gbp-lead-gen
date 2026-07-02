"""Tests for enrichment_ai/client.py. The anthropic SDK is fully mocked here -
these tests never hit the real API (there's no key available in this
environment anyway, and CI shouldn't depend on one)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from gbpleadgen.db.models import Lead
from gbpleadgen.db.repository import get_or_create_workspace, upsert_business, upsert_lead
from gbpleadgen.enrichment_ai.client import (
    CACHE_MIN_TOKENS,
    ENRICHMENT_TOOL_NAME,
    MIN_SYSTEM_PROMPT_CHARS,
    SYSTEM_PROMPT,
    MissingApiKeyError,
    poll_enrichment_batch,
    submit_enrichment_batch,
)
from gbpleadgen.schemas.models import BusinessSummary


# --- (a) system prompt clears the prompt-caching floor ---

def test_system_prompt_exceeds_cache_floor_char_proxy():
    """We can't call count_tokens() in a unit test (network), so this checks
    a deliberately conservative character-length proxy instead - see
    MIN_SYSTEM_PROMPT_CHARS's docstring in client.py for why ~4 chars/token
    plus a 25% safety margin is a safe stand-in for the real 4096-token
    floor. If this ever regresses, the cache_control breakpoint on the
    system prompt would silently stop engaging (no error, just
    cache_read_input_tokens staying at 0)."""
    assert MIN_SYSTEM_PROMPT_CHARS > CACHE_MIN_TOKENS  # sanity: margin was actually applied
    assert len(SYSTEM_PROMPT) >= MIN_SYSTEM_PROMPT_CHARS


# --- (b) missing API key raises cleanly ---

def test_submit_enrichment_batch_raises_without_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(MissingApiKeyError):
        submit_enrichment_batch([])


def test_poll_enrichment_batch_raises_without_api_key(monkeypatch, db_session):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(MissingApiKeyError):
        poll_enrichment_batch(db_session, "batch_doesnt_matter")


def test_submit_enrichment_batch_raises_on_empty_leads(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    with pytest.raises(ValueError):
        submit_enrichment_batch([])


# --- (c) poll_enrichment_batch parses a mocked batch-complete response ---

class _FakeBatches:
    def __init__(self, batch_obj, results):
        self._batch_obj = batch_obj
        self._results = results

    def retrieve(self, batch_id):
        return self._batch_obj

    def results(self, batch_id):
        return iter(self._results)


class _FakeMessages:
    def __init__(self, batches):
        self.batches = batches


class _FakeAnthropicClient:
    def __init__(self, batch_obj, results):
        self.messages = _FakeMessages(_FakeBatches(batch_obj, results))


def _make_lead(db_session) -> Lead:
    workspace = get_or_create_workspace(db_session, "acme")
    summary = BusinessSummary(place_id="cid1", name="Bhojohori Manna", category_raw="restaurant")
    business, _created = upsert_business(db_session, workspace_id=workspace.id, source_job_id=None, summary=summary)
    return upsert_lead(
        db_session,
        workspace_id=workspace.id,
        business_id=business.id,
        digital_presence_score=20.0,
        best_geo_rank=None,
        phone_confidence=None,
        lead_priority_score=75.0,
    )


def test_poll_enrichment_batch_writes_enrichment_to_lead(monkeypatch, db_session):
    import gbpleadgen.enrichment_ai.client as client_module

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    lead = _make_lead(db_session)

    tool_block = SimpleNamespace(
        type="tool_use",
        name=ENRICHMENT_TOOL_NAME,
        input={
            "category_refined": "Restaurant",
            "digital_gap_summary": "No Facebook or Instagram presence and an unclaimed GBP listing.",
            "outreach_draft": "Noticed Bhojohori Manna's listing isn't claimed yet - an easy first fix.",
        },
    )
    result_entry = SimpleNamespace(
        custom_id=lead.id,
        result=SimpleNamespace(type="succeeded", message=SimpleNamespace(content=[tool_block])),
    )
    batch_obj = SimpleNamespace(
        processing_status="ended",
        request_counts=SimpleNamespace(processing=0, succeeded=1, errored=0, canceled=0, expired=0),
    )

    fake_client = _FakeAnthropicClient(batch_obj, [result_entry])
    monkeypatch.setattr(client_module.anthropic, "Anthropic", lambda: fake_client)

    status = poll_enrichment_batch(db_session, "batch_123")

    assert status["batch_id"] == "batch_123"
    assert status["status"] == "ended"
    assert status["completed_count"] == 1
    assert status["total_count"] == 1
    assert status["results"] == [
        {
            "lead_id": lead.id,
            "status": "enriched",
            "category_refined": "Restaurant",
            "digital_gap_summary": "No Facebook or Instagram presence and an unclaimed GBP listing.",
            "outreach_draft": "Noticed Bhojohori Manna's listing isn't claimed yet - an easy first fix.",
        }
    ]

    refreshed = db_session.get(Lead, lead.id)
    assert refreshed.category_refined == "Restaurant"
    assert refreshed.enrichment_summary == "No Facebook or Instagram presence and an unclaimed GBP listing."
    assert refreshed.outreach_draft == "Noticed Bhojohori Manna's listing isn't claimed yet - an easy first fix."
    assert refreshed.status == "enriched"


def test_poll_enrichment_batch_still_processing_writes_nothing(monkeypatch, db_session):
    import gbpleadgen.enrichment_ai.client as client_module

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    lead = _make_lead(db_session)

    batch_obj = SimpleNamespace(
        processing_status="in_progress",
        request_counts=SimpleNamespace(processing=1, succeeded=0, errored=0, canceled=0, expired=0),
    )
    fake_client = _FakeAnthropicClient(batch_obj, [])
    monkeypatch.setattr(client_module.anthropic, "Anthropic", lambda: fake_client)

    status = poll_enrichment_batch(db_session, "batch_456")

    assert status["status"] == "in_progress"
    assert status["completed_count"] == 0
    assert status["total_count"] == 1
    assert status["results"] == []

    refreshed = db_session.get(Lead, lead.id)
    assert refreshed.status == "new"
