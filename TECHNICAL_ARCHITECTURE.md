# GBP Lead Gen — Technical Architecture

**Version:** 1.0.0
**Audience:** engineers evaluating, extending, or self-hosting this project.
**Companion doc:** [`README.md`](README.md) covers what it does and why;
this document covers how it is built.

---

## Table of contents

1. [System overview](#1-system-overview)
2. [Design principles](#2-design-principles)
3. [Data model (ERD)](#3-data-model-erd)
4. [Module map](#4-module-map)
5. [Sequence diagrams](#5-sequence-diagrams)
   - [5.1 Keyword scrape](#51-keyword-scrape)
   - [5.2 Geo-grid rank scan](#52-geo-grid-rank-scan)
   - [5.3 Lead enrichment (Claude Batch API)](#53-lead-enrichment-claude-batch-api)
   - [5.4 MCP job-ID + poll pattern](#54-mcp-job-id--poll-pattern)
6. [Resilience design](#6-resilience-design)
7. [Deduplication strategy](#7-deduplication-strategy)
8. [Scoring model](#8-scoring-model)
9. [Multi-tenancy](#9-multi-tenancy)
10. [Configuration surface](#10-configuration-surface)
11. [Testing strategy](#11-testing-strategy)
12. [Known limitations & follow-ups](#12-known-limitations--follow-ups)

---

## 1. System overview

GBP Lead Gen is a single Python package (`gbpleadgen`) with three front-end
surfaces (CLI, MCP server, Flet desktop UI) sharing one core: a
Playwright-driven scraper, a SQLAlchemy/SQLite (Postgres-compatible) data
layer, and a background job manager. There is no separate backend service -
everything runs in-process, in a single Python interpreter, against a local
(or shared network) database file.

```mermaid
flowchart TB
    subgraph "Front-end surfaces"
        CLI["Typer CLI\ncli/main.py"]
        MCP["FastMCP stdio server\nmcp/server.py"]
        UI["Flet desktop UI\nui/app.py"]
    end

    subgraph "Job orchestration"
        JM["job_manager.py\nThreadPoolExecutor\njob-ID + poll"]
    end

    subgraph "Scraping engine"
        BR["browser.py\nPlaywright lifecycle + stealth"]
        MS["maps_search.py\nnavigate, paginate, checkpoint"]
        GG["geo_grid.py\nlattice generation + rank compute"]
        LP["listing_parser.py\nHTML -> BusinessSummary"]
        SEL["selectors.py\nordered fallback CSS lists"]
        AP["address_parser.py\nIndia PIN/district/city/state"]
    end

    subgraph "Resilience layer"
        RT["retry.py\ntenacity, retryable vs terminal"]
        CB["circuit_breaker.py\npybreaker"]
        CK["checkpoint.py\ncrash-safe resume"]
        PP["proxy_pool.py\nhealth-scored rotation"]
    end

    subgraph "Domain logic"
        SZ["sizing/business_size.py"]
        DD["dedup/fuzzy_match.py"]
        PH["phone/normalize.py + decision_maker.py"]
        DP["digital_presence.py + social_detectors.py"]
        LS["lead_scoring.py"]
        AI["enrichment_ai/client.py\nClaude Batch API"]
    end

    subgraph "Data layer"
        REPO["repository.py\nCRUD + dedup queries"]
        MODELS["models.py\n10 SQLAlchemy tables"]
        MIG["Alembic migrations"]
        DB[("SQLite / Postgres")]
    end

    subgraph "Export"
        XLSX["export/xlsx_export.py"]
        CSVX["export/csv_export.py"]
        GGX["export/geo_grid_export.py"]
    end

    CLI --> JM
    MCP --> JM
    UI --> MCP
    JM --> BR
    JM --> GG
    BR --> MS
    MS --> RT
    MS --> CB
    MS --> CK
    MS --> PP
    MS --> LP
    LP --> SEL
    LP --> AP
    JM --> REPO
    REPO --> SZ
    REPO --> DD
    REPO --> MODELS
    MODELS --> MIG
    MODELS --> DB
    GG --> REPO
    CLI --> PH
    CLI --> DP
    MCP --> LS
    MCP --> AI
    CLI --> XLSX
    CLI --> CSVX
    CLI --> GGX
```

## 2. Design principles

These are load-bearing decisions, not stylistic preferences - later sections
reference them.

1. **Public pages only, no auth bypass.** Every network call is an
   unauthenticated, logged-out Google Maps request. This is the project's
   central legal-risk-reduction stance (see README's Legal section) and
   drives several downstream choices: no API-key-based Places API usage, no
   CAPTCHA-solving integration, and a circuit breaker that backs off
   permanently rather than fighting a block page.
2. **Fail closed on ambiguity.** Dedup (fuzzy matching), retry classification,
   and score defaults all bias toward the safer wrong answer (an extra row,
   a retry that turns out unnecessary, a neutral score) over the costlier
   wrong answer (merged distinct businesses, an abandoned job, a
   miscategorized lead). See [§7](#7-deduplication-strategy) for the concrete
   example.
3. **Multi-tenant from day one.** Every operational table carries
   `workspace_id`. This wasn't bolted on later - the very first migration
   includes it - because the intended user (an agency) runs this against many
   client engagements from one install, and retrofitting tenancy into a
   single-tenant schema is a much larger migration than including it up
   front.
4. **Job-ID + poll, not request/response, for anything slow.** A real scrape
   or geo-grid scan takes minutes. MCP tool calls, and to a lesser extent CLI
   commands, are not built for that. `job_manager.py` is the single place
   this pattern lives; both the CLI and the MCP server submit through it
   (well - the CLI's synchronous commands run the async coroutines directly
   and poll implicitly by blocking until done, while MCP and the background
   thread-pool path both go through the same `_scrape_async`/`_geogrid_async`
   coroutines, so there is exactly one implementation of "how a scrape
   actually runs," not two).
5. **Pure functions where possible.** Grid math (`haversine_distance_km`,
   `generate_grid_points`, `compute_rank_position`), scoring
   (`compute_lead_priority_score`, `compute_business_size`), and fuzzy
   matching (`find_likely_duplicate`) are all side-effect-free, DB-independent
   functions. This is why the test suite can cover 155 cases without a
   browser or network call in the vast majority of them.

## 3. Data model (ERD)

10 tables, all SQLAlchemy 2.0 declarative models (`db/models.py`), managed by
Alembic (`db/migrations/versions/`).

```mermaid
erDiagram
    WORKSPACE ||--o{ SCRAPE_JOB : owns
    WORKSPACE ||--o{ BUSINESS : owns
    WORKSPACE ||--o{ GEO_GRID_SCAN : owns
    WORKSPACE ||--o{ LEAD : owns
    WORKSPACE ||--o{ API_KEY : owns

    SCRAPE_JOB ||--o{ BUSINESS : "sources (source_job_id)"
    SCRAPE_JOB ||--o{ DEAD_LETTER_JOB : "failed items"
    SCRAPE_JOB ||--o| GEO_GRID_SCAN : "backs (scrape_job_id)"

    BUSINESS ||--o{ BUSINESS_PHONE : has
    BUSINESS ||--o{ DIGITAL_PRESENCE_SCORE : has
    BUSINESS ||--o| LEAD : "scores as"
    BUSINESS ||--o{ GEO_GRID_RESULT : "ranked in (nullable FK)"

    GEO_GRID_SCAN ||--o{ GEO_GRID_RESULT : "one row per point per tracked place"

    WORKSPACE {
        string id PK
        string name UK
        string api_key_hash
        datetime created_at
    }
    SCRAPE_JOB {
        string id PK
        string workspace_id FK
        string job_type "keyword_search|geo_grid_scan"
        string status "pending|running|completed|failed|cancelled"
        string query
        string location
        text checkpoint_state_json "crash-resume state"
        text params_json "geo-grid params"
    }
    BUSINESS {
        string id PK
        string workspace_id FK
        string place_id "Google's stable ID, nullable"
        string name
        text address_raw
        string address_pin_code
        string address_district
        float lat
        float lng
        string phone_raw
        string business_size "small|medium|large"
        bool is_chain
        string content_hash "secondary dedup key"
        string source_job_id FK
    }
    BUSINESS_PHONE {
        string id PK
        string business_id FK
        string phone_e164
        string phone_type "mobile|landline|unknown"
        string role_tag "business_frontdesk|decision_maker"
        float confidence_score "0-1"
    }
    DIGITAL_PRESENCE_SCORE {
        string id PK
        string business_id FK
        float score "0-100, LOWER = weaker footprint = better lead"
        bool has_facebook
        bool has_instagram
        bool gbp_claimed_signal
        float review_velocity
    }
    GEO_GRID_SCAN {
        string id PK
        string workspace_id FK
        string scrape_job_id FK
        string keyword
        float center_lat
        float center_lng
        float radius_km
        int grid_size
        text competitor_list_json
    }
    GEO_GRID_RESULT {
        string id PK
        string geo_grid_scan_id FK
        float grid_point_lat
        float grid_point_lng
        string place_id "stored directly - see note below"
        string business_id FK "nullable"
        bool target_business_flag
        int rank_position "nullable, 1-indexed"
    }
    LEAD {
        string id PK
        string workspace_id FK
        string business_id FK
        float digital_presence_score
        int best_geo_rank
        float phone_confidence
        float lead_priority_score "0-100, HIGHER = better lead"
        string status "new|enriched|contacted|archived"
        text enrichment_summary
        text outreach_draft
    }
    DEAD_LETTER_JOB {
        string id PK
        string scrape_job_id FK
        text item_context_json
        text failure_reason
        int attempt_count
    }
    API_KEY {
        string id PK
        string workspace_id FK
        string key_hash
        datetime revoked_at
    }
```

**Note on `GEO_GRID_RESULT.place_id`:** this column exists specifically
because `business_id` alone is not enough to identify a row. A geo-grid scan
tracks a target and named competitors *by `place_id`*, and a tracked
competitor frequently has no matching row in `businesses` yet (it hasn't been
scraped into this workspace). Storing `place_id` directly on every result row
(migration `b121d4f8bd3f`) means a row is always identifiable even when
`business_id IS NULL`, and `mcp/server.py`'s `_build_geo_grid_points` can key
competitor ranks by `place_id` directly rather than reconstructing the
mapping from insertion order.

**Two inverted 0-100 scales, easy to confuse:** `DigitalPresenceScore.score`
is **lower = better lead** (weak digital footprint = good prospect).
`Lead.lead_priority_score` is **higher = better lead** (a composite that
already accounts for the inversion - see [§8](#8-scoring-model)). Every
place these are read together in the codebase carries a comment calling this
out; do the same in any new code that touches both.

## 4. Module map

| Path | Responsibility |
|---|---|
| `cli/main.py` | Typer app: `scrape`, `enrich-leads`, `geogrid` commands. Owns `_scrape_async`/`_geogrid_async`, reused by `job_manager.py`. |
| `mcp/server.py` | FastMCP stdio server, 8 tools. Maps ORM objects to plain dicts (never returns ORM objects over MCP). |
| `ui/app.py`, `ui/screens/*`, `ui/state.py`, `ui/theme.py` | Flet desktop UI. `state.py`/pure helpers in each screen module are unit-tested; `build(page, state)` glue is not (needs a live `Page`). |
| `jobs/job_manager.py` | `ThreadPoolExecutor`-backed job-ID + poll pattern, shared by MCP and (implicitly) the CLI. |
| `jobs/checkpoint.py` | Crash-resume state persisted to `scrape_jobs.checkpoint_state_json`. |
| `scraper/browser.py` | Playwright browser/context lifecycle, stealth context setup. |
| `scraper/maps_search.py` | The only live-network code path: navigate, scroll-paginate, checkpoint, dead-letter. |
| `scraper/geo_grid.py` | Pure grid math (`generate_grid_points`, `haversine_distance_km`, `compute_rank_position`) + `run_geo_grid_scan` orchestration. |
| `scraper/listing_parser.py` | HTML → `BusinessSummary`, pure/fixture-testable, no I/O. |
| `scraper/selectors.py` | Ordered CSS selector fallback lists per field - the DOM-fragility mitigation. |
| `scraper/address_parser.py` | India-specific PIN code / district / city / state extraction from free-text addresses. |
| `scraper/anti_detection.py` | Randomized human-like delays, scroll-step sizing. |
| `scraper/proxy_pool.py` | Health-scored proxy rotation with direct-connection fallback. |
| `resilience/retry.py` | tenacity wrappers; `RetryableError` vs `TerminalError` taxonomy; `classify_playwright_exception`. |
| `resilience/circuit_breaker.py` | pybreaker wrapper around the search-navigation step. |
| `db/models.py` | 10 SQLAlchemy 2.0 declarative models. |
| `db/repository.py` | All CRUD + dedup queries; the only module that writes to `businesses`/`geo_grid_results`/`leads`. |
| `db/engine.py` | Engine/session-factory singleton, `session_scope()` context manager. |
| `db/migrations/` | Alembic migrations (`d4e8645f725e` initial schema, `b121d4f8bd3f` adds `geo_grid_results.place_id`). |
| `dedup/fuzzy_match.py` | `find_likely_duplicate` - fail-closed rapidfuzz name+address matching, tertiary dedup pass. |
| `sizing/business_size.py` | Review-count bucketing + chain detection heuristic. |
| `phone/normalize.py` | `phonenumbers`-based E.164 formatting + mobile/landline classification for Indian numbers. |
| `phone/decision_maker.py` | Contact-page phone crawl + decision-maker keyword confidence tagging. |
| `digital_presence.py`, `social_detectors.py` | Facebook/Instagram detection, 0-100 digital-presence scoring. |
| `lead_scoring.py` | `compute_lead_priority_score` - the composite 0-100 ranking score. |
| `enrichment_ai/client.py` | Claude Batch API integration - prompt construction, batch submit/poll, tool-forced structured output. |
| `export/xlsx_export.py`, `csv_export.py`, `geo_grid_export.py` | Styled file export. |
| `schemas/models.py` | Pydantic DTOs (`BusinessSummary`, `GeoGridPointRank`, `CheckpointState`, etc.) shared across CLI/scraper/MCP - deliberately separate from the ORM models. |
| `config.py` | pydantic-settings, env prefix `GBPLEADGEN_`. |
| `logging_conf.py` | Structured JSON logging setup + context binding. |

## 5. Sequence diagrams

### 5.1 Keyword scrape

```mermaid
sequenceDiagram
    participant User
    participant CLI as cli/main.py
    participant Repo as repository.py
    participant Browser as scraper/browser.py
    participant Search as maps_search.py
    participant CB as circuit_breaker.py
    participant Parser as listing_parser.py
    participant DB

    User->>CLI: gbpleadgen scrape --query --location
    CLI->>Repo: get_or_create_workspace()
    CLI->>Repo: create_scrape_job(status=pending)
    Repo->>DB: INSERT scrape_jobs
    CLI->>Browser: launch_browser() + new_stealth_context()
    CLI->>Search: run_keyword_search(session, job, page, ...)
    Search->>CB: navigate_to_search_via_breaker(url)
    CB->>CB: call_through_breaker_async(_navigate_with_retry)
    Note over CB: retries transient failures (tenacity)<br/>opens after N consecutive failures
    CB-->>Search: OK (or raises SearchCircuitOpenError)
    loop scroll-paginate until max_results or feed exhausted
        Search->>Parser: parse_results_feed(html)
        Parser-->>Search: list[BusinessSummary]
        Search->>Search: dedup by place_id/content_hash within this run
        alt every checkpoint_batch_size listings
            Search->>Repo: advance_checkpoint()
            Repo->>DB: UPDATE checkpoint_state_json
        end
        Search->>Search: scroll_feed_once() (retryable)
    end
    Search-->>CLI: list[BusinessSummary]
    loop for each summary
        CLI->>CLI: compute_business_size, detect_is_chain, compute_content_hash
        CLI->>Repo: upsert_business(summary)
        Repo->>Repo: place_id match? content_hash match? fuzzy match?
        Repo->>DB: INSERT or UPDATE businesses
    end
    CLI->>Repo: mark_job_completed()
    CLI->>CLI: export_businesses_xlsx() / _csv()
    CLI-->>User: leads.xlsx + summary table
```

### 5.2 Geo-grid rank scan

```mermaid
sequenceDiagram
    participant CLI as cli/main.py
    participant GG as geo_grid.py
    participant Repo as repository.py
    participant Proxy as proxy_pool.py
    participant Search as maps_search.py
    participant DB

    CLI->>GG: run_geo_grid_scan(keyword, center, radius_km, grid_size, target, competitors)
    GG->>GG: generate_grid_points() (pure math, validates against geo_grid_max_points)
    GG->>Repo: create_geo_grid_scan()
    Repo->>DB: INSERT geo_grid_scans
    loop for each grid point (lat, lng)
        GG->>Proxy: new proxy per point (avoid clustered-IP bursts)
        GG->>Search: search_near_point(query, center=(lat,lng))
        Search-->>GG: list[BusinessSummary] (this point's ranked results)
        GG->>GG: compute_rank_position(result_place_ids, target_place_id)
        GG->>Repo: record_geo_grid_result(place_id=target, business_id=?, rank)
        loop for each competitor_place_id
            GG->>GG: compute_rank_position(result_place_ids, competitor_place_id)
            GG->>Repo: record_geo_grid_result(place_id=competitor, business_id=?, rank)
        end
        Repo->>DB: INSERT geo_grid_results (one row per tracked place per point)
    end
    GG-->>CLI: (scan, point_ranks)
    CLI->>CLI: export_geo_grid_rank_summary()
```

### 5.3 Lead enrichment (Claude Batch API)

```mermaid
sequenceDiagram
    participant MCP as mcp/server.py
    participant AI as enrichment_ai/client.py
    participant Anthropic as Claude Batch API
    participant Repo as repository.py
    participant DB

    MCP->>AI: submit_enrichment_batch(leads)
    AI->>AI: build_lead_prompt(lead) per lead<br/>(business + digital_presence_scores -> text)
    AI->>Anthropic: messages.batches.create(requests=[...])
    Note over AI,Anthropic: system prompt cached (cache_control: ephemeral)<br/>tool_choice forces submit_lead_enrichment call
    Anthropic-->>AI: batch_id
    AI-->>MCP: batch_id (returned as enrichment_job_id)

    Note over MCP: caller polls later...

    MCP->>AI: poll_enrichment_batch(batch_id)
    AI->>Anthropic: messages.batches.retrieve(batch_id)
    Anthropic-->>AI: processing_status, request_counts
    alt processing_status == "ended"
        AI->>Anthropic: messages.batches.results(batch_id)
        loop for each result
            AI->>AI: parse tool_use block (submit_lead_enrichment)
            AI->>Repo: update_lead_enrichment(lead_id, category_refined, ...)
            Repo->>DB: UPDATE leads SET status='enriched', ...
        end
    end
    AI-->>MCP: {status, completed_count, total_count, results[]}
```

### 5.4 MCP job-ID + poll pattern

```mermaid
sequenceDiagram
    participant Host as MCP Host (e.g. Claude Desktop)
    participant MCP as mcp/server.py
    participant JM as job_manager.py
    participant Pool as ThreadPoolExecutor
    participant DB

    Host->>MCP: start_scrape(query, location, workspace_id)
    MCP->>JM: submit_scrape_job(...)
    JM->>DB: INSERT scrape_jobs (status=pending)
    JM->>Pool: submit(run_scrape_job_sync, job_id)
    JM-->>MCP: job_id
    MCP-->>Host: {job_id, status: pending}

    Note over Pool: worker thread picks up job_id,<br/>runs asyncio.run(_scrape_async(...)),<br/>persists results, marks completed/failed

    loop Host polls periodically
        Host->>MCP: get_scrape_results(job_id)
        MCP->>DB: SELECT scrape_jobs, businesses WHERE source_job_id=?
        MCP-->>Host: {status, total_results, businesses[] (partial while running)}
    end
```

## 6. Resilience design

Four independent layers, each solving a different failure mode:

| Layer | Module | Handles |
|---|---|---|
| **Retry** | `resilience/retry.py` (tenacity) | Transient failures: timeouts, DOM-not-ready, HTTP 429. Exponential backoff with jitter, bounded attempts (`GBPLEADGEN_MAX_RETRY_ATTEMPTS`, default 4). `TerminalError` subclasses (404, block page) are explicitly excluded from retry - retrying a block page just burns time against a failure that won't self-resolve. |
| **Circuit breaker** | `resilience/circuit_breaker.py` (pybreaker) | Sustained failure: N consecutive navigation failures (`GBPLEADGEN_CIRCUIT_BREAKER_FAIL_MAX`, default 5) opens the breaker, and the whole job fails fast with a clear `error_message` instead of continuing to hammer what is very likely a block page. Resets after `GBPLEADGEN_CIRCUIT_BREAKER_RESET_TIMEOUT_SECONDS` (default 60). |
| **Checkpoint / resume** | `jobs/checkpoint.py` | Process crash mid-scrape: `scrape_jobs.checkpoint_state_json` is updated every `GBPLEADGEN_CHECKPOINT_BATCH_SIZE` (default 10) listings processed, recording `seen_place_ids` and scroll position. A killed process can, in principle, resume from the last checkpoint rather than re-scraping from zero (checkpoint state is written; a resume entry point consuming it on restart is a natural extension point - see [§12](#12-known-limitations--follow-ups)). |
| **Dead-letter queue** | `db/repository.py::write_dead_letter` | One bad scroll batch / grid point: rather than aborting the whole job, a batch that exhausts its own retries is logged to `dead_letter_jobs` with full context (`item_context_json`, `failure_reason`, `attempt_count`) and the job continues with whatever it has - the job still completes with partial results. |

Additional mitigations against detection (distinct from correctness
resilience above):

- **Stealth context + human-like pacing** (`scraper/anti_detection.py`,
  `scraper/browser.py`): randomized action delays
  (`GBPLEADGEN_MIN_ACTION_DELAY_SECONDS` /
  `..._MAX_ACTION_DELAY_SECONDS`) and scroll-step sizing.
- **Health-scored proxy rotation** (`scraper/proxy_pool.py`): proxies gain
  health score on success, lose it sharply on failure
  (`FAILURE_SCORE_DELTA = -20` vs `SUCCESS_SCORE_DELTA = +5`, asymmetric by
  design - failures should cost more than successes earn back), enter a
  30-second cooldown after a failure, and the pool falls back to a direct
  connection (not a hard failure) if every proxy is unhealthy or the pool is
  empty.
- **Fresh browser context per geo-grid point** (`scraper/geo_grid.py`):
  clustered searches from many nearby coordinates in a short window is
  flagged in the design notes as the single most detectable pattern this
  tool produces, so each grid point gets its own context + proxy rather than
  reusing one context for the whole scan, and `GBPLEADGEN_GEO_GRID_MAX_POINTS`
  (default 49, i.e. a 7×7 grid) caps how large a burst can even be
  requested.

## 7. Deduplication strategy

Three-tier, applied in `repository.py::upsert_business`, each tier only
consulted if the previous one misses:

1. **`place_id` match** - Google's own stable identifier, when present.
   Unique per `(workspace_id, place_id)` at the DB level
   (`uq_businesses_workspace_place_id`).
2. **`content_hash` match** - a SHA-256 over normalized
   `name + address_raw + phone_raw + website + category_raw + claimed`,
   deliberately excluding volatile fields (rating, review_count, photo_count)
   that drift between scrapes of an otherwise-unchanged listing. Covers
   listings Google didn't expose a `place_id` for.
3. **Fuzzy name+address match** (`dedup/fuzzy_match.py::find_likely_duplicate`)
   - a last resort for re-scrapes where free-text formatting drifted just
   enough to miss both exact keys above (casing, whitespace, "St" vs
   "Street", an added PIN code). rapidfuzz `token_sort_ratio` on the
   normalized name is a hard gate (≥90); if both records also have an
   address, a second combined name+address gate (≥85, equal-weighted) must
   also clear before two records are treated as the same business.

   **This tier only runs when the incoming record has an `address_raw`, and
   only compares against existing businesses that also have one.** Without
   that guard, a name-only match on a chain with multiple branches sharing
   an identical name but no captured address (a real, tested scenario - see
   `tests/unit/test_repository.py::test_upsert_business_fuzzy_dedup_skipped_when_no_address`)
   would silently merge genuinely distinct locations. Per the module's own
   documented trade-off: *a missed duplicate is a harmless extra row; a
   false-positive merge silently conflates two different businesses, which
   corrupts client-facing lead data.* Every threshold in this module is
   tuned to fail closed.

## 8. Scoring model

Two distinct, intentionally inverted scales feed a third:

```mermaid
flowchart LR
    A["DigitalPresenceScore.score\n0-100, LOWER = weaker footprint\n= BETTER prospect"] --> D["compute_lead_priority_score()\nlead_scoring.py"]
    B["GeoGridResult / Lead.best_geo_rank\n1 = top rank, higher = worse\nNone = not found = worst"] --> D
    C["BusinessPhone.confidence_score\n0-1, higher = more confident\nreachable contact"] --> D
    D --> E["Lead.lead_priority_score\n0-100, HIGHER = better/more-actionable lead"]
```

Weighted composite (`lead_scoring.py`), each factor capped and degrading
gracefully to a documented default when its input is missing:

| Factor | Weight cap | Missing-input default |
|---|---|---|
| Digital presence weakness | 40 pts | Neutral midpoint (50) - half credit, since we don't yet know |
| Geo-grid rank (worse = more points) | 30 pts | Full 30 pts - "not found in scanned points" is the worst outcome, treated the same as the worst tracked rank |
| Phone confidence | 30 pts | **0 pts, not neutral** - an unreachable lead isn't actionable no matter how weak its digital presence is |

The asymmetry in the last row is deliberate: digital-presence and geo-rank
unknowns get a neutral default because "we haven't measured it yet" isn't
evidence of good or bad, but a business with no extractable phone number at
all is genuinely less actionable regardless of how good a prospect it
otherwise looks like - that should pull the score down, not sit at neutral.

## 9. Multi-tenancy

Every table except `dead_letter_jobs` (child of `scrape_jobs`, inherits
scoping transitively) and `geo_grid_results` (child of `geo_grid_scans`,
same) carries `workspace_id`. `Workspace` is resolved by human-readable
`name` (the CLI's `--workspace` flag, the MCP tools' `workspace_id` param -
despite the name, every MCP tool treats it as the workspace's *name*, not
its internal UUID, and resolves/creates it via `get_or_create_workspace` on
every call - see `mcp/server.py`'s module docstring). This keeps the
external contract simple: no caller needs to know an internal UUID before
prospecting into a brand-new client.

Dedup, sizing, and scoring are all scoped per-workspace
(`count_businesses_by_normalized_name`, `upsert_business`'s fuzzy pass, etc.)
- the same `place_id` scraped into two different workspaces produces two
independent `Business` rows (verified by
`test_upsert_business_scoped_per_workspace`), by design: two different
client engagements should never silently share lead data.

## 10. Configuration surface

`config.py` (pydantic-settings, env prefix `GBPLEADGEN_`, `.env` file
support). Full list with defaults lives in `.env.example`; the categories:

- **Database**: `database_url` (SQLite by default, any SQLAlchemy-supported
  URL works - nothing in the codebase is SQLite-specific except the
  `check_same_thread`/`StaticPool` tweak for in-memory test DBs).
- **Logging**: `log_level`, `log_format` (json/console).
- **Scraper behavior**: `headless`, `max_results_ceiling`, action delay
  bounds, `page_timeout_ms`.
- **Retry/resilience**: `max_retry_attempts`, backoff multiplier, circuit
  breaker thresholds, `checkpoint_batch_size`.
- **Proxy pool**: `proxy_list` (comma-separated URLs).
- **Geo-grid**: `geo_grid_max_points` (default 49, i.e. grid_size capped at
  7).
- **Workspace**: `default_workspace_name`.
- **Job manager**: `job_manager_max_workers` (default 4 - kept small since
  each worker drives its own Playwright browser instance).
- **Desktop UI**: poll interval/timeout, export directory.

## 11. Testing strategy

155 tests (`pytest -q`), all running against an in-memory SQLite DB
(`tests/conftest.py`'s `db_session` fixture, `StaticPool`-backed so the
job-manager's background threads share the same in-memory DB as the test's
main thread). No test touches a real network or a real browser - the two
network-touching seams (`_scrape_async`, `_geogrid_async`) are monkeypatched
at their call sites in job-manager/MCP tests, and the scraping pipeline
itself is tested against a static HTML fixture
(`tests/fixtures/sample_maps_results_feed.html`) run through the real,
pure `listing_parser.parse_results_feed`.

Coverage by category:

- **Pure functions** (grid math, scoring, fuzzy matching, phone
  normalization, address parsing): direct unit tests, no fixtures needed.
- **Repository/dedup**: real SQLAlchemy session against in-memory SQLite,
  exercises actual `INSERT`/`UPDATE`/constraint behavior.
- **Resilience**: retry classification and circuit-breaker
  open/close-transition tests, without a real network dependency.
- **MCP server**: each tool called directly as a plain function (FastMCP
  tools stay callable after `@mcp.tool`), same DB fixture, background-job
  seams stubbed.
- **UI**: import-level + pure-helper-function tests only (see
  [§12](#12-known-limitations--follow-ups)).

## 12. Known limitations & follow-ups

- **Flet desktop UI has not been visually verified.** No display and no
  Flutter SDK were available in the build environment. Flet does ship a
  headless testing harness (`flet.testing.FletTestApp`/`Tester`), but it
  drives a real Flutter integration-test process against a
  `flutter_app_dir` and requires the Flutter toolchain - confirmed
  unavailable here, not just untried. `tests/unit/test_ui_smoke.py` covers
  what's coverable without one (imports, theme logic, pure parsing/sorting
  helpers). The `build(page, state)` glue in each screen module - event
  wiring, DB session calls, `page.update()` calls - needs a real display to
  verify. **Action for anyone picking this up:** install Flutter, run
  `gbpleadgen-ui` by hand, or wire up `FletTestApp` with a real
  `flutter_app_dir` in CI.
- **Claude enrichment has not been run against the live Anthropic API.**
  Fully unit-tested against a mocked SDK; no `ANTHROPIC_API_KEY` was
  available in the build environment to run a real batch submit/poll
  round-trip. Functionally complete (prompt construction, forced tool
  choice, prompt-caching floor sizing, batch result parsing are all
  reasoned through and tested against realistic mock responses) but
  unverified against the real API's actual response shapes.
- **Checkpoint state is written but not yet consumed on resume.**
  `scrape_jobs.checkpoint_state_json` is updated during a scrape (crash-safe
  by construction), but there is no CLI/MCP entry point today that reads an
  existing job's checkpoint and continues a `pending`/`failed` job from
  where it left off rather than starting a new job. The data is there; the
  resume codepath is the natural next addition.
- **DOM selectors are inherently fragile.** `scraper/selectors.py`'s
  ordered fallback lists are the primary mitigation, but Google Maps' HTML
  structure can and does change without notice. Treat selector maintenance
  as ongoing operational cost, not a one-time task.
