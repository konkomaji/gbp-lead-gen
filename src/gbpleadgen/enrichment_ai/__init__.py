"""Phase 5 - optional Claude API enrichment for scored leads.

Kept as its own package (rather than folding into lead_scoring.py) because it
is an *optional* extra - the anthropic SDK is only listed under
[project.optional-dependencies] enrichment in pyproject.toml, and every
public function here must fail cleanly with MissingApiKeyError when
ANTHROPIC_API_KEY isn't set rather than dragging that requirement into the
core scrape/score pipeline.
"""
from __future__ import annotations

from gbpleadgen.enrichment_ai.client import (
    MissingApiKeyError,
    poll_enrichment_batch,
    submit_enrichment_batch,
)

__all__ = [
    "MissingApiKeyError",
    "poll_enrichment_batch",
    "submit_enrichment_batch",
]
