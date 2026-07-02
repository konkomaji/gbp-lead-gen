# GBP Lead Gen

**Find your next client before your competitor does.**

GBP Lead Gen is an open-source prospecting engine for digital marketing
agencies. Point it at a keyword and a location (e.g. `"dentist"` +
`"Kolkata"`), and it scrapes every matching public Google Maps / Google
Business Profile (GBP) listing, scores each business's digital footprint,
extracts a real contact number, and hands you a ranked, exportable list of
businesses that are visible on Maps but under-invested online - exactly the
profile of a business that needs, and can afford, an agency's services.

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)
[![Tests](https://img.shields.io/badge/tests-155%20passing-brightgreen)](tests/)

---

## Table of contents

- [Who this is for](#who-this-is-for)
- [What it does](#what-it-does)
- [Why it's different](#why-its-different)
- [How it works (workflow)](#how-it-works-workflow)
- [Install](#install)
- [CLI quickstart](#cli-quickstart)
- [MCP quickstart](#mcp-quickstart)
- [Desktop UI](#desktop-ui)
- [Configuration](#configuration)
- [Legal / ethical scope](#legal--ethical-scope)
- [Open risks](#open-risks)
- [Architecture](#architecture)
- [Development](#development)
- [License](#license)

---

## Who this is for

Built by and for **small-to-mid-size digital marketing / SEO agencies** that
prospect for new clients by hand today - manually searching Google Maps,
opening each listing, guessing whether a business "needs help," then
googling around for a phone number. If your agency manages GBP/SEO for
dozens of clients (this project's author runs one managing 70-80 client
GBPs) and wants a repeatable, scriptable, MCP-connectable way to find the
*next* 70-80, this is for you.

It is **not** a tool for managing GBP listings you already own - use Google's
own GBP dashboard, or an agency's existing client-management tooling, for
that. This tool only ever looks at public listings it does not control,
searching for businesses to *pitch*, not accounts to *administer*.

## What it does

1. **Scrapes** public Google Maps search results for a keyword + location -
   name, category, address (parsed into PIN code/district/city/state),
   coordinates, phone, website, rating, review count, hours, claimed/verified
   status, photo count.
2. **Classifies** each business by size (small/medium/large, via review-count
   bucketing + chain detection) so you can filter out national chains and
   focus on independent local businesses.
3. **Scores digital presence** (0-100, lower = weaker footprint = better
   prospect): Facebook/Instagram presence, GBP-claimed signal, review
   velocity, photo count.
4. **Extracts a real phone number**, tagged with a confidence score and a
   role (`business_frontdesk` vs `decision_maker`), by crawling the
   business's own contact page - not just the GBP-listed number, which is
   often a call center or wrong number.
5. **Tracks competitive rank** across a geographic grid (Local Falcon-style):
   for a keyword and a target business, lay a lattice of search points around
   a center coordinate and record where the target and its named competitors
   rank *at every point* - not just from one location, since Maps ranking is
   hyper-local.
6. **Enriches with Claude** (optional): a clean, human-readable category
   label, a plain-English digital-gap summary, and a specific (non-generic)
   cold-outreach opening line, generated per lead via the Claude Batch API.
7. **Scores and ranks leads**: a single composite 0-100
   `lead_priority_score` combining digital-presence weakness, geo-grid rank,
   and phone-confidence, so `get_hot_leads` returns your best prospects
   first.
8. **Exports** to styled XLSX or CSV, or serves everything live over MCP so
   Claude (or any MCP host) can drive the whole pipeline conversationally.

## Why it's different

| | GBP Lead Gen | Local Falcon | Outscraper / Apify / SerpApi | ScrapeHero / BrightLocal |
|---|---|---|---|---|
| Geo-grid competitive rank tracking | **Yes, free & OSS** | Yes, $25-200+/mo | No | Some (paid) |
| Full-write MCP server | **Yes, free** | No | Gated behind paid tier | No |
| India-specific address/phone parsing | **Yes** (PIN/district, E.164 mobile vs landline via `phonenumbers`) | No | No | No |
| AI lead enrichment (category + gap summary + outreach draft) | **Yes**, Claude Batch API | No | No | No |
| Self-hosted, source-available | **Yes**, Apache-2.0 | No | No | No |
| Pricing model | **Free / self-hosted** | Subscription | Opaque stacking credits | Subscription |
| Legal posture | Public pages only, no auth bypass | Uses Google Places API | Actively under 2025 DMCA litigation for anti-bot circumvention | Mixed |

The standout gap this project fills: **nobody in the open-source Google Maps
scraping space ships geo-grid rank tracking.** Local Falcon is the only tool
that does it at all, and it's a paid SaaS product that gates even read access
behind a subscription. Every other OSS scraper stops at "get me the listing
data." This one also tells you *where you rank, hyper-locally, against named
competitors* - the single most useful signal for pitching an SEO/GBP
optimization retainer.

The second gap: **India is a blind spot for every tool in this space.** No
OSS scraper or paid competitor parses Indian PIN codes/districts or
distinguishes Indian mobile vs landline numbers. This project treats that as
first-class, not an afterthought.

## How it works (workflow)

```mermaid
flowchart TD
    subgraph Input
        A["CLI / MCP tool call<br/>keyword + location"]
    end

    A --> B["Playwright: public Maps search<br/>(headless Chromium, no login)"]
    B -->|"resilience wrapper:<br/>retry + circuit breaker + checkpoint"| C["Listing parser<br/>(multi-selector fallback)"]
    C --> D["Address parser<br/>(PIN/district/city/state)"]
    C --> E["Business size + chain detection"]
    D --> F["Dedup: place_id -> content_hash -> fuzzy name+address"]
    E --> F
    F --> G[("SQLite / Postgres<br/>businesses table<br/>workspace-scoped")]

    G --> H["enrich-leads:<br/>social detectors + contact-page<br/>phone crawl"]
    H --> I["Digital presence score<br/>(0-100, lower = better lead)"]
    H --> J["Phone confidence + role tag"]

    G --> K["geogrid:<br/>lattice of search points<br/>around a center coordinate"]
    K --> L[("geo_grid_results<br/>rank per point, per place_id")]

    I --> M["Lead priority score<br/>(digital presence + geo rank + phone confidence)"]
    J --> M
    L --> M
    M --> N[("leads table")]

    N --> O["enrich_leads (optional):<br/>Claude Batch API<br/>category + gap summary + outreach draft"]
    O --> N

    N --> P["Export: styled XLSX / CSV"]
    N --> Q["MCP: get_hot_leads / export_leads_xlsx"]
    N --> R["Flet desktop UI: sortable leads table"]

    style G fill:#4285F4,color:#fff
    style L fill:#4285F4,color:#fff
    style N fill:#34A853,color:#fff
```

Two access surfaces sit on top of the same core (CLI and MCP call the same
underlying functions - there is no logic duplicated between them):

```mermaid
flowchart LR
    subgraph Surfaces
        CLI["Typer CLI\ngbpleadgen scrape / geogrid / enrich-leads"]
        MCPS["FastMCP stdio server\n8 tools"]
        UI["Flet desktop UI\n(NavigationRail shell)"]
    end
    subgraph Core
        JM["job_manager.py\nThreadPoolExecutor\njob-ID + poll pattern"]
        REPO["repository.py\nCRUD + dedup"]
    end
    subgraph Storage
        DB[("SQLite / Postgres")]
    end

    CLI --> JM
    MCPS --> JM
    UI --> MCPS
    JM --> REPO
    REPO --> DB
```

A scrape or geo-grid scan can take minutes, and MCP tool calls are strictly
request/response - so both surfaces hand real work off to a small
`ThreadPoolExecutor`-backed job queue and return a `job_id` immediately; the
caller polls `get_scrape_results` / `get_geo_grid_results` for progress. See
[`TECHNICAL_ARCHITECTURE.md`](TECHNICAL_ARCHITECTURE.md) for the full
data model, sequence diagrams, and resilience design.

## Install

Requires Python >= 3.10.

```bash
git clone https://github.com/konkomaji/gbp-lead-gen.git
cd gbp-lead-gen
python -m venv .venv
.venv\Scripts\activate        # Windows (use `source .venv/bin/activate` on macOS/Linux)
pip install -e .
playwright install chromium
```

Optional extras, install only what you need:

```bash
pip install -e ".[mcp]"          # FastMCP server (Claude Desktop / MCP host integration)
pip install -e ".[enrichment]"   # Claude API lead-summary enrichment (anthropic SDK)
pip install -e ".[ui]"           # Flet desktop UI
pip install -e ".[dev]"          # pytest + pytest-cov for running the test suite
```

Copy `.env.example` to `.env` and adjust as needed (all settings documented
inline; see [Configuration](#configuration) below).

Then create the database:

```bash
alembic upgrade head
```

## CLI quickstart

The CLI entry point is `gbpleadgen` (Typer app, see
`src/gbpleadgen/cli/main.py`).

Scrape a keyword + location and export results:

```bash
gbpleadgen scrape --query "restaurant" --location "Kolkata" --max-results 50 --out leads.xlsx
```

- `--workspace` scopes results to a named client/workspace (default from config) - every table is multi-tenant from day one, so you can run this against many client engagements from one install.
- `--headed` runs a visible browser instead of headless, for debugging.
- `--rescan` skips rewriting businesses whose content hash hasn't changed since the last scrape (still bumps `last_seen_at`), so re-scraping the same area repeatedly is cheap.
- Output extension controls format: `.xlsx` or `.csv`.

Best-effort digital-presence enrichment (social signals + contact-page phone
extraction) for businesses in a workspace that don't have a score yet:

```bash
gbpleadgen enrich-leads --workspace default --limit 50
```

Geo-grid competitive rank tracking:

```bash
gbpleadgen geogrid --keyword "plumber" --center-lat 22.5726 --center-lng 88.3639 \
  --radius-km 5 --grid-size 5 --target-place-id <place_id> \
  --competitor-place-id <competitor_place_id> --out rank_summary.xlsx
```

Run `gbpleadgen --help` or `gbpleadgen <command> --help` for the full,
current flag list - it is the source of truth over this README.

## MCP quickstart

Install the `mcp` extra (`pip install -e ".[mcp]"`), which pulls in
`fastmcp` and exposes the `gbpleadgen-mcp` console script
(`src/gbpleadgen/mcp/server.py:main`). It runs a FastMCP stdio server
exposing 8 tools:

| Tool | Purpose |
|---|---|
| `start_scrape` | Kick off a background keyword scrape, returns a `job_id` |
| `get_scrape_results` | Poll a scrape job, page through persisted results |
| `run_geo_grid_scan` | Kick off a background geo-grid rank-tracking scan |
| `get_geo_grid_results` | Poll a geo-grid job, per-point rank results |
| `get_hot_leads` | Best prospects in a workspace, ranked by `lead_priority_score` |
| `export_leads_xlsx` | Styled XLSX export, optionally filtered |
| `enrich_leads` | Submit leads for Claude Batch API enrichment |
| `get_enrichment_status` | Poll an enrichment batch, writes results back on completion |

Point Claude Desktop's config at it, e.g. in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "gbpleadgen": {
      "command": "gbpleadgen-mcp"
    }
  }
}
```

If `gbpleadgen-mcp` isn't on PATH (e.g. installed in a venv Claude Desktop
doesn't activate), point `command` at the full interpreter/script path
instead, e.g. `"C:\\path\\to\\.venv\\Scripts\\gbpleadgen-mcp.exe"`.

`enrich_leads` uses the Claude API and requires the `enrichment` extra plus
`ANTHROPIC_API_KEY` set in the environment.

## Desktop UI

Install the `ui` extra (`pip install -e ".[ui]"`) and run:

```bash
gbpleadgen-ui
```

A Material 3 Expressive-themed Flet app (Google Maps brand accent colors -
blue for primary, green for hot leads, red for errors/blocked) with a
`NavigationRail` shell: a scrape form, a geo-grid scan screen, and a
sortable/filterable leads table with one-click XLSX export.

> **Status: code-complete, not visually verified.** This was built and
> tested in a headless environment with no display and no Flutter SDK, so
> only import-level and pure-logic tests exist. Run it by hand on a machine
> with a display before relying on it - see [Open risks](#open-risks).

## Configuration

All tunables live in `src/gbpleadgen/config.py` (pydantic-settings, env
prefix `GBPLEADGEN_`), loaded from environment variables or a `.env` file in
the working directory. See `.env.example` at the repo root for the full list
with one-line explanations and defaults - database URL, log level/format,
scraper delays/timeouts, retry/circuit-breaker tuning, proxy list, geo-grid
point cap, job-manager worker count, UI poll intervals.

## Legal / ethical scope

This tool only scrapes **public, logged-out** Google Maps search and listing
pages - the same pages any anonymous visitor's browser renders. It does not:

- log in to any Google account or use any API key to circumvent access controls,
- solve or bypass CAPTCHAs,
- fight or evade bot-detection challenges - if Google serves a block/CAPTCHA
  page, the scraper backs off (see `resilience/circuit_breaker.py`) rather
  than trying to defeat it.

This is a deliberate legal-risk-reduction design choice: *hiQ Labs v.
LinkedIn* established that scraping publicly accessible web pages is not, by
itself, a CFAA violation, whereas the enforcement actions and lawsuits
against SerpApi/Proxycurl-style services have centered on scraping
content gated behind login or paid-API terms of service - staying strictly on
public, unauthenticated pages keeps this project on the safer side of that
line. This is a design principle, not a legal guarantee - see
[Open risks](#open-risks) below and get your own legal advice before
commercial use.

## Open risks

Honest disclaimers, not a legal-immunity claim:

- **DOM selector fragility.** Google Maps' HTML/class structure changes
  without notice; selectors in `scraper/selectors.py` use fallback lists but
  can still break and require maintenance.
- **Playwright detection, even on public pages.** Stealth measures plus
  randomized delays/viewport reduce but do not eliminate automated-browser
  fingerprinting; Google may still rate-limit or block a scraping session.
- **India phone-extraction hit rate is confidence-tiered, not guaranteed.**
  Contact-page phone extraction (`phone/decision_maker.py`) assigns a
  confidence score per number; low-confidence or missing results are
  expected, not a bug.
- **Geo-grid detection exposure.** Clustered coordinate-burst searches from
  many nearby points in a short window are a more detectable pattern than
  ordinary keyword search, hence the conservative default
  `GBPLEADGEN_GEO_GRID_MAX_POINTS` cap.
- **Flet desktop UI has not been visually verified** (no display / no
  Flutter SDK in the build environment). Code-complete, import-tested,
  pure-logic-tested; the live control tree, event wiring, and async polling
  loops have never actually rendered. Verify by hand before shipping to end
  users.
- **Claude enrichment has not been run against the live Anthropic API** in
  this build environment (no key available). The SDK integration is fully
  unit-tested against mocks; run a small real batch before trusting it at
  scale.
- **Legal gray zone despite public-page-only design.** Web scraping law
  continues to evolve and varies by jurisdiction; staying on public,
  logged-out pages reduces risk relative to login-gated/API-circumvention
  scraping but does not eliminate it. This is not legal advice - consult your
  own counsel before commercial use.

## Architecture

See [`TECHNICAL_ARCHITECTURE.md`](TECHNICAL_ARCHITECTURE.md) for the full
system design: data model (ERD), module-by-module breakdown, sequence
diagrams for the scrape/geo-grid/enrichment flows, and the resilience design
(retry, circuit breaker, checkpoint/resume, dead-letter queue).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for dev setup, test conventions, and
contribution ground rules. Run the test suite with:

```bash
pip install -e ".[dev]"
pytest -q
```

## License

Apache License 2.0 - see [LICENSE](LICENSE).
