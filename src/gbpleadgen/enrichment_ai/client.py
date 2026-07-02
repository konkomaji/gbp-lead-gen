"""Claude API enrichment for scored leads (Phase 5, optional).

Uses the Batch API as the primary path (50% cost off vs synchronous calls per
the plan) rather than a per-lead messages.create() loop - enrichment is a
non-latency-sensitive, high-volume, background operation (agencies running
this against hundreds of scraped listings), which is exactly the Batches use
case. submit_enrichment_batch() builds one Request per lead and returns the
Anthropic batch_id as the handle callers persist (the MCP layer just reuses
it as enrichment_job_id - see mcp/server.py - rather than inventing a second
ID to track). poll_enrichment_batch() is the only place batch results get
parsed and written back to leads; it calls repository.update_lead_enrichment
per succeeded result so a second poll after completion is a safe no-op
(SQLAlchemy just re-applies the same values).

Every public entry point checks ANTHROPIC_API_KEY up front and raises
MissingApiKeyError - a plain exception, not a crash - so the CLI/MCP layers
can catch it and report cleanly when the optional `enrichment` extra hasn't
been configured with credentials.
"""
from __future__ import annotations

import os
from typing import Any

import anthropic
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request
from sqlalchemy.orm import Session

from gbpleadgen.db.models import Lead
from gbpleadgen.db.repository import update_lead_enrichment
from gbpleadgen.logging_conf import get_logger

log = get_logger(__name__)

# Exact model ID per the plan - Haiku 4.5, dated snapshot (not the bare
# "claude-haiku-4-5" alias) so behavior is pinned regardless of which model
# the alias resolves to later.
ENRICHMENT_MODEL = "claude-haiku-4-5-20251001"

# Enrichment output (category + 2 short sentences + 1 short sentence) never
# needs anywhere near Haiku's ceiling; keeping this small keeps batch cost down.
ENRICHMENT_MAX_TOKENS = 1024

ENRICHMENT_TOOL_NAME = "submit_lead_enrichment"

# --- Prompt-caching floor -----------------------------------------------
# Per shared/prompt-caching.md's per-model minimum-cacheable-prefix table,
# Haiku 4.5 (grouped with Opus 4.8/4.7/4.6/4.5) requires >= 4096 tokens
# before a cache_control breakpoint actually engages - shorter prefixes
# silently don't cache (cache_creation_input_tokens stays 0, no error).
CACHE_MIN_TOKENS = 4096

# We don't want a real API round-trip (count_tokens) just to size a module-
# level constant, so this is a deliberately conservative character-length
# proxy instead of a real token count: ~4 chars/token is the commonly-cited
# average for English text, and the 25% safety margin biases the estimate
# toward requiring MORE characters than the naive average would suggest -
# i.e. it assumes the tokenizer could be *coarser* (more chars per token)
# than the average case, so a prompt that clears this char threshold should
# reliably clear the real 4096-token floor too. Tests assert against this
# same constant rather than hardcoding a duplicate number.
_CHARS_PER_TOKEN_ESTIMATE = 4
_CACHE_SAFETY_MARGIN = 1.25
MIN_SYSTEM_PROMPT_CHARS = int(CACHE_MIN_TOKENS * _CHARS_PER_TOKEN_ESTIMATE * _CACHE_SAFETY_MARGIN)


class MissingApiKeyError(Exception):
    """Raised when ANTHROPIC_API_KEY isn't set in the environment. Catchable
    by the CLI/MCP layers so they can report "enrichment isn't configured"
    cleanly instead of the request crashing on an SDK auth error."""


_ROLE_INSTRUCTIONS = """\
You are a lead-enrichment analyst for a digital marketing agency that helps \
small and medium local businesses improve their Google Business Profile \
(GBP) and broader online presence. For each business you are given one \
scraped GBP listing plus whatever digital-presence signals have already \
been computed for it (Facebook/Instagram presence, GBP-claimed signal, \
review velocity, photo count, and a composite digital_presence_score on a \
0-100 scale where LOWER means a WEAKER existing digital footprint - and \
therefore a BETTER prospect for this agency, since they have more to gain \
from our services).

Call the `submit_lead_enrichment` tool exactly once per business, with:
- category_refined: a clean, human-readable business category (e.g. \
"Family Dentistry", not "dentist local_business dr"). Use the category \
reference below when the raw category matches a known pattern; otherwise \
write your own concise category from the business name and context.
- digital_gap_summary: 1-2 plain-English sentences describing what is \
missing or weak in this business's online presence, grounded ONLY in the \
digital_presence_scores fields you were actually given - never invent a \
signal you weren't given; say the relevant field is "unknown" rather than \
guessing when it's missing.
- outreach_draft: a single short (1-2 sentence), human, non-salesy opening \
line for a cold outreach message. It MUST reference something specific \
about this business (its name, its category, its city, or a concrete gap \
you found) - never a generic line that could apply to any business.
"""

_PADDING_RATIONALE_HEADER = """\
--- REFERENCE MATERIAL (category taxonomy, scoring rubric, worked examples) ---
The section below is deliberately long, and it is doing two jobs at once. \
First, it is genuinely useful reference content: a category-normalization \
table so category_refined stays consistent across hundreds of businesses \
in the same batch, a rubric mapping digital_presence_score ranges to the \
right tone for digital_gap_summary, and worked good/bad examples of \
outreach_draft. Second, it exists to push this system prompt past Claude \
Haiku 4.5's prompt-caching minimum: per shared/prompt-caching.md, Haiku 4.5 \
needs a prefix of at least 4096 tokens before a cache_control breakpoint \
actually writes/reads a cache entry, and the role instructions above alone \
fall well short of that floor - so without this section, the cache_control \
marker on this system block would silently never engage (no error, just \
cache_creation_input_tokens / cache_read_input_tokens staying at 0 on every \
request in the batch). Padding with real reference content, rather than \
inert filler text, means the extra length still earns its keep.
"""

# (raw signal examples as they commonly appear in scraped GBP category text,
# normalized category, one-line note on when to prefer it) - intentionally
# broad coverage across the local-business verticals an agency like this
# actually prospects into.
_CATEGORY_TAXONOMY: list[tuple[str, str, str]] = [
    ("restaurant, dine_in restaurant, family restaurant", "Restaurant", "use a cuisine-specific variant below if the name/context makes the cuisine obvious"),
    ("indian restaurant, north indian restaurant, south indian restaurant", "Indian Restaurant", "prefer the more specific regional label only if stated explicitly"),
    ("chinese restaurant, indo-chinese restaurant", "Chinese Restaurant", "common in Indian metro listings as a distinct cuisine category"),
    ("fast food restaurant, quick service restaurant, qsr", "Fast Food Restaurant", "distinguish from full-service dine-in restaurants"),
    ("cafe, coffee shop, tea stall", "Cafe", "keep tea stalls separate from full-service cafes only if context supports it"),
    ("bakery, cake shop, patisserie", "Bakery", ""),
    ("sweet shop, mithai shop", "Sweet Shop", "very common independent local category in Indian markets"),
    ("bar, pub, lounge", "Bar / Lounge", ""),
    ("caterer, catering service", "Catering Service", ""),
    ("dentist, dental clinic, dental care", "Dental Clinic", ""),
    ("doctor, physician, general practitioner", "Medical Clinic", "use a specialty-specific label when the specialty is named"),
    ("pediatrician, child specialist", "Pediatric Clinic", ""),
    ("gynecologist, obstetrician", "Gynecology Clinic", ""),
    ("orthopedic, orthopedist", "Orthopedic Clinic", ""),
    ("dermatologist, skin clinic", "Dermatology Clinic", ""),
    ("eye clinic, ophthalmologist, optician", "Eye Care Clinic", ""),
    ("physiotherapist, physiotherapy clinic", "Physiotherapy Clinic", ""),
    ("diagnostic center, pathology lab, medical lab", "Diagnostic Center", ""),
    ("pharmacy, chemist, medical store", "Pharmacy", ""),
    ("hospital, nursing home", "Hospital", ""),
    ("veterinarian, animal clinic, pet hospital", "Veterinary Clinic", ""),
    ("lawyer, advocate, attorney, law firm", "Law Firm", ""),
    ("chartered accountant, ca firm, tax consultant", "Accounting / Tax Firm", ""),
    ("notary, legal services", "Legal Services", ""),
    ("insurance agent, insurance agency", "Insurance Agency", ""),
    ("financial advisor, investment advisor", "Financial Advisory", ""),
    ("bank, cooperative bank, credit union", "Bank Branch", "usually a poor lead - chains/large institutions"),
    ("real estate agent, property dealer, realtor", "Real Estate Agency", ""),
    ("real estate developer, builder, construction company", "Real Estate Developer", ""),
    ("interior designer, interior decorator", "Interior Design Studio", ""),
    ("architect, architecture firm", "Architecture Firm", ""),
    ("contractor, general contractor, civil contractor", "General Contractor", ""),
    ("electrician, electrical contractor", "Electrical Services", ""),
    ("plumber, plumbing service", "Plumbing Services", ""),
    ("carpenter, furniture maker, woodworking", "Carpentry Services", ""),
    ("painter, painting contractor", "Painting Services", ""),
    ("pest control service, exterminator", "Pest Control Service", ""),
    ("hvac contractor, ac repair, air conditioning service", "HVAC Services", ""),
    ("appliance repair service", "Appliance Repair Service", ""),
    ("locksmith", "Locksmith Service", ""),
    ("home cleaning service, maid service", "Home Cleaning Service", ""),
    ("salon, beauty salon, hair salon", "Beauty Salon", ""),
    ("barbershop, men's salon, gents parlour", "Barbershop", ""),
    ("spa, massage therapist, wellness spa", "Spa / Wellness Center", ""),
    ("nail salon, nail studio", "Nail Salon", ""),
    ("tattoo shop, tattoo studio, piercing shop", "Tattoo Studio", ""),
    ("gym, fitness center, health club", "Gym / Fitness Center", ""),
    ("yoga studio, yoga center", "Yoga Studio", ""),
    ("martial arts school, karate, taekwondo", "Martial Arts School", ""),
    ("dance studio, dance school, dance academy", "Dance Studio", ""),
    ("personal trainer", "Personal Training Service", ""),
    ("clothing store, boutique, garment shop", "Clothing Store", ""),
    ("jewelry store, jeweler, jewellery shop", "Jewelry Store", ""),
    ("footwear store, shoe shop", "Footwear Store", ""),
    ("electronics store, mobile shop, mobile store", "Electronics Store", ""),
    ("furniture store", "Furniture Store", ""),
    ("hardware store, building materials supplier", "Hardware Store", ""),
    ("grocery store, supermarket, kirana store", "Grocery Store", "kirana is the common India-specific term for a small neighborhood grocer"),
    ("bookstore, stationery shop", "Bookstore / Stationery Shop", ""),
    ("gift shop, general store", "Gift Shop", ""),
    ("pet store, pet supply shop", "Pet Store", ""),
    ("florist, flower shop", "Florist", ""),
    ("optical store, eyewear shop", "Optical Store", "distinct from an eye-care clinic - primarily retail"),
    ("auto repair shop, car mechanic, garage", "Auto Repair Shop", ""),
    ("auto parts store, spare parts dealer", "Auto Parts Store", ""),
    ("car dealer, used car dealer, showroom", "Car Dealership", ""),
    ("motorcycle dealer, two wheeler showroom", "Motorcycle Dealership", ""),
    ("car wash, detailing service", "Car Wash / Detailing", ""),
    ("tire shop, tyre shop", "Tire Shop", ""),
    ("driving school", "Driving School", ""),
    ("school, primary school, secondary school", "School", "chains/franchise schools are usually poor leads - check is_chain"),
    ("coaching center, tuition center, exam prep institute", "Coaching Center", ""),
    ("play school, preschool, daycare", "Preschool / Daycare", ""),
    ("music school, music academy", "Music School", ""),
    ("computer training institute, it training center", "Computer Training Institute", ""),
    ("language institute, english speaking classes", "Language Institute", ""),
    ("hotel, resort, guest house", "Hotel", ""),
    ("lodge, homestay, bed and breakfast", "Homestay / Lodge", ""),
    ("travel agency, tour operator", "Travel Agency", ""),
    ("event management company, wedding planner", "Event Management Company", ""),
    ("photographer, photography studio", "Photography Studio", ""),
    ("videographer, video production company", "Video Production Studio", ""),
    ("printing service, print shop", "Printing Service", ""),
    ("advertising agency, marketing agency", "Marketing Agency", "a direct competitor category - flag distinctly if it appears"),
    ("web design company, software company, it services", "IT / Software Services", ""),
    ("courier service, logistics company, packers and movers", "Logistics / Courier Service", ""),
    ("cold storage, warehouse", "Warehouse / Cold Storage", ""),
    ("manufacturer, factory, industrial supplier", "Manufacturer", ""),
    ("wholesaler, distributor, trading company", "Wholesale / Distribution", ""),
    ("ngo, charitable trust, non profit organization", "Nonprofit Organization", ""),
    ("temple, church, mosque, gurudwara", "Religious Institution", "typically not a commercial lead - flag for exclusion unless context says otherwise"),
    ("gas station, petrol pump, fuel station", "Fuel Station", ""),
    ("laundry service, dry cleaner", "Laundry / Dry Cleaning Service", ""),
    ("tailor, boutique stitching, garment alteration", "Tailoring Service", ""),
]


_DEFAULT_CATEGORY_NOTE = (
    "normalize to this label even if the raw text has extra qualifiers "
    "(chain names, franchise suffixes, city names) tacked on"
)


def _build_category_reference() -> str:
    lines = ["Category reference (raw signal examples -> normalized category):"]
    for raw, normalized, note in _CATEGORY_TAXONOMY:
        entry = f'- Raw text like "{raw}" -> "{normalized}" ({note or _DEFAULT_CATEGORY_NOTE})'
        lines.append(entry)
    return "\n".join(lines)


_QUALITY_CHECKLIST = """\
Output quality checklist - run through this before calling the tool:
1. Does category_refined use one of the normalized labels above when the raw \
category clearly matches, rather than inventing a near-duplicate label \
("Dental Clinic" not "Dentistry Clinic", "Restaurant" not "Eatery")?
2. Does digital_gap_summary name at least one concrete field you were given \
(Facebook, Instagram, GBP-claimed signal, review velocity, photo count, or \
the digital_presence_score itself) rather than a vague catch-all phrase?
3. Is digital_gap_summary exactly 1-2 sentences - not a single fragment, and \
not a multi-paragraph analysis?
4. Does outreach_draft name something specific to THIS business - its name, \
its city, its category, or the exact gap you just described - such that it \
could not be copy-pasted unchanged to a different business in the batch?
5. Is outreach_draft free of salesy language ("grow your business", "unlock \
your potential", "take your business to the next level") and free of \
exclamation-point enthusiasm? It should read like a specific, low-key \
observation from someone who actually looked at the listing.
6. If a field you needed (rating, review_count, any digital_presence_scores \
field) was reported as "unknown" or "not yet computed" in the business data, \
have you avoided asserting a specific number or fact about it anyway?
7. For a business that already has a strong footprint (digital_presence_score \
in the 75-100 range), is outreach_draft appropriately modest rather than \
inventing an urgent-sounding gap that isn't actually supported by the data?
8. Are you calling the tool exactly once for this business, with all three \
fields populated (never leaving one blank or repeating the business name \
verbatim as the entire summary)?
9. Is the tone consistent with the worked examples below - specific, calm, \
factual - rather than matching a generic marketing-email register?
10. Would a small-business owner reading outreach_draft recognize their own \
business in it, specifically, within the first sentence?
"""


_DIGITAL_GAP_RUBRIC = """\
Digital-gap tone rubric, keyed to digital_presence_score (0-100, lower = \
weaker existing footprint):
- 0-25 (very weak footprint): the business is essentially invisible online \
beyond the bare GBP listing. Typical phrasing: "has no social media \
presence and an unclaimed Google listing with almost no photos."
- 25-50 (weak footprint): one or two signals present but clearly \
incomplete. Typical phrasing: "has a Facebook page but no Instagram, and \
the Google listing is missing recent photos."
- 50-75 (moderate footprint): most signals present but with gaps or low \
activity. Typical phrasing: "is active on Instagram but hasn't claimed \
their Google Business Profile, limiting their control over listing \
accuracy."
- 75-100 (strong footprint): most or all signals present and active. These \
businesses are rarely good leads - still write a factual summary, but keep \
outreach_draft correspondingly modest in what it promises.
Always name the SPECIFIC missing pieces you were given data on (Facebook, \
Instagram, GBP-claimed status, photo count, review velocity) rather than a \
generic "could improve their online presence" sentence - that generic \
phrasing is exactly what digital_gap_summary must avoid.
"""

_OUTREACH_EXAMPLES = """\
Worked outreach_draft examples (GOOD vs BAD) - study the difference in \
specificity, not just the difference in length:

GOOD: "Noticed Bhojohori Manna's Kolkata listing has 40+ reviews but no \
photos posted in over a year - a quick refresh could help it stand out in \
local search."
BAD: "Hi, I noticed your business could benefit from a stronger online \
presence. Would you like to learn more about our services?"
(The bad version names no fact about the business - it could be sent to \
anyone.)

GOOD: "Your dental clinic in Salt Lake has great reviews but doesn't show \
up on Instagram yet - patients often check there before booking."
BAD: "We help dental clinics grow their business online. Let's talk!"
(The bad version leads with the agency, not the business.)

GOOD: "Saw that your hardware store's Google listing isn't claimed yet - \
that's an easy first fix that would let you respond to reviews directly."
BAD: "Your digital marketing needs an upgrade. We're the experts to help."
(The bad version is a slogan, not an observation.)

GOOD: "Your bakery's photos look great, but the listing shows no Facebook \
page - a lot of your neighborhood competitors are getting orders through \
theirs."
BAD: "Every business needs social media in 2026. Don't get left behind!"
(The bad version is generic advice, not tied to this business at all.)

The pattern: GOOD drafts always cite a concrete detail from the business's \
own data (a review count, a missing platform, a claimed/unclaimed status, a \
photo gap). BAD drafts are template language that never actually looks at \
the business in front of them - never write outreach_draft this way.
"""

SYSTEM_PROMPT = "\n\n".join(
    [
        _ROLE_INSTRUCTIONS,
        _PADDING_RATIONALE_HEADER,
        _build_category_reference(),
        _DIGITAL_GAP_RUBRIC,
        _OUTREACH_EXAMPLES,
        _QUALITY_CHECKLIST,
    ]
)

_ENRICHMENT_TOOL: dict[str, Any] = {
    "name": ENRICHMENT_TOOL_NAME,
    "description": (
        "Submit structured enrichment data for one scraped business lead: a "
        "cleaned-up category, a short digital-gap summary, and a short "
        "outreach opening line."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "category_refined": {
                "type": "string",
                "description": "A cleaned-up, human-readable business category.",
            },
            "digital_gap_summary": {
                "type": "string",
                "description": (
                    "1-2 sentences on what is missing from this business's "
                    "online presence, based only on the digital_presence_scores "
                    "fields provided."
                ),
            },
            "outreach_draft": {
                "type": "string",
                "description": (
                    "A short, human, non-salesy opening line for a cold "
                    "outreach message that references something specific "
                    "about this business."
                ),
            },
        },
        "required": ["category_refined", "digital_gap_summary", "outreach_draft"],
        "additionalProperties": False,
    },
}

_SYSTEM_BLOCKS: list[dict[str, Any]] = [
    {
        "type": "text",
        "text": SYSTEM_PROMPT,
        # Shared verbatim across every request in a batch, so the first
        # request writes the cache and every subsequent one in the same
        # batch reads it - see python/claude-api/batches.md "Batch with
        # Prompt Caching".
        "cache_control": {"type": "ephemeral"},
    }
]


def _require_api_key() -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise MissingApiKeyError(
            "ANTHROPIC_API_KEY is not set - enrichment is an optional feature "
            "that requires a Claude API key. Set the ANTHROPIC_API_KEY "
            "environment variable to enable it."
        )


def _latest_digital_presence_score(business: Any) -> Any | None:
    """Business.digital_presence_scores has no unique constraint (see
    db/models.py / repository.upsert_digital_presence_score), so mirror that
    function's own "most recent by computed_at" convention here rather than
    assuming index 0 is the latest."""
    scores = list(getattr(business, "digital_presence_scores", None) or [])
    if not scores:
        return None
    return max(scores, key=lambda s: s.computed_at or "")


def _describe_presence_flag(has_signal: bool | None, url: str | None) -> str:
    if has_signal is None:
        return "unknown"
    if not has_signal:
        return "no"
    return f"yes ({url})" if url else "yes"


def build_lead_prompt(lead: Lead) -> str:
    """Render the per-lead user-turn content: everything the model needs to
    fill in the enrichment tool for exactly one business, and nothing else -
    keeps each batch request small and avoids leaking other leads' data."""
    business = lead.business
    if business is None:
        # Shouldn't normally happen (Lead.business_id is a required FK), but
        # degrade to a minimal prompt rather than raising mid-batch-build.
        return "No business record is available for this lead."

    dp = _latest_digital_presence_score(business)
    location = business.address_city or business.address_district or "unknown location"

    lines = [
        f"Business name: {business.name}",
        f"Raw category: {business.category_raw or 'unknown'}",
        f"Normalized category so far: {business.category_normalized or 'none yet'}",
        f"Location: {location}",
        f"Rating: {business.rating if business.rating is not None else 'unknown'} "
        f"({business.review_count if business.review_count is not None else 'unknown'} reviews)",
        f"Website: {business.website or 'none listed'}",
        f"GBP claimed (as scraped): {business.claimed if business.claimed is not None else 'unknown'}",
        "",
        "Digital presence signals (from digital_presence_scores):",
        f"- Facebook: {_describe_presence_flag(dp.has_facebook if dp else None, dp.facebook_url if dp else None)}",
        f"- Instagram: {_describe_presence_flag(dp.has_instagram if dp else None, dp.instagram_url if dp else None)}",
        f"- GBP claimed signal: {dp.gbp_claimed_signal if dp and dp.gbp_claimed_signal is not None else 'unknown'}",
        f"- Review velocity: {dp.review_velocity if dp and dp.review_velocity is not None else 'unknown'}",
        f"- Photo count signal: {dp.photo_count_signal if dp and dp.photo_count_signal is not None else 'unknown'}",
        f"- Digital presence score (0-100, lower = weaker footprint = better lead): "
        f"{dp.score if dp and dp.score is not None else 'not yet computed'}",
    ]
    return "\n".join(lines)


def _build_batch_request(lead: Lead) -> Any:
    return Request(
        custom_id=lead.id,
        params=MessageCreateParamsNonStreaming(
            model=ENRICHMENT_MODEL,
            max_tokens=ENRICHMENT_MAX_TOKENS,
            system=_SYSTEM_BLOCKS,
            tools=[_ENRICHMENT_TOOL],
            tool_choice={"type": "tool", "name": ENRICHMENT_TOOL_NAME},
            messages=[{"role": "user", "content": build_lead_prompt(lead)}],
        ),
    )


def submit_enrichment_batch(leads: list[Lead]) -> str:
    """Submit one Batch API request per lead, returning the Anthropic
    batch_id as the handle to persist and later pass to
    poll_enrichment_batch(). Leads must still be attached to a live session
    (their .business / .business.digital_presence_scores relationships are
    read here) - call this from within the same session_scope() the leads
    were loaded in, same as every other repository-adjacent function in this
    codebase."""
    _require_api_key()
    if not leads:
        raise ValueError("submit_enrichment_batch() called with an empty lead list")

    client = anthropic.Anthropic()
    requests = [_build_batch_request(lead) for lead in leads]
    batch = client.messages.batches.create(requests=requests)

    log.info(
        "enrichment_batch_submitted",
        extra={"batch_id": batch.id, "lead_count": len(leads)},
    )
    return batch.id


def _parse_enrichment_tool_output(message: Any) -> dict[str, str] | None:
    """Pull the forced tool_use block's input back out of a batch result's
    message. Returns None (rather than raising) if the model somehow didn't
    call the tool, so poll_enrichment_batch can record a parse_error for
    that one lead without failing the whole poll."""
    for block in message.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == ENRICHMENT_TOOL_NAME:
            return dict(block.input)
    return None


def poll_enrichment_batch(session: Session, batch_id: str) -> dict[str, Any]:
    """Check batch status via the Anthropic SDK; once results are ready,
    parse each response's tool-call output and write it into the
    corresponding leads row via repository.update_lead_enrichment. Safe to
    call repeatedly while status is still processing - only writes to the DB
    once processing_status == "ended", and re-polling after that just
    re-applies the same values (no duplicate-write hazard)."""
    _require_api_key()

    client = anthropic.Anthropic()
    batch = client.messages.batches.retrieve(batch_id)
    counts = batch.request_counts
    total_count = counts.processing + counts.succeeded + counts.errored + counts.canceled + counts.expired
    completed_count = total_count - counts.processing

    results: list[dict[str, Any]] = []
    if batch.processing_status == "ended":
        for entry in client.messages.batches.results(batch_id):
            lead_id = entry.custom_id
            result_type = entry.result.type
            if result_type != "succeeded":
                results.append({"lead_id": lead_id, "status": result_type})
                continue

            parsed = _parse_enrichment_tool_output(entry.result.message)
            if parsed is None:
                log.warning("enrichment_parse_failed", extra={"lead_id": lead_id, "batch_id": batch_id})
                results.append({"lead_id": lead_id, "status": "parse_error"})
                continue

            update_lead_enrichment(
                session,
                lead_id,
                category_refined=parsed.get("category_refined"),
                enrichment_summary=parsed.get("digital_gap_summary"),
                outreach_draft=parsed.get("outreach_draft"),
                status="enriched",
            )
            results.append(
                {
                    "lead_id": lead_id,
                    "status": "enriched",
                    "category_refined": parsed.get("category_refined"),
                    "digital_gap_summary": parsed.get("digital_gap_summary"),
                    "outreach_draft": parsed.get("outreach_draft"),
                }
            )

    return {
        "batch_id": batch_id,
        "status": batch.processing_status,
        "completed_count": completed_count,
        "total_count": total_count,
        "results": results,
    }
