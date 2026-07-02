# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-07-02

Initial public release.

### Added

- **Core scraper** (Phase 1): Playwright-driven, public/logged-out-pages-only
  Google Maps keyword search + listing extraction. Multi-selector fallback
  lists (`scraper/selectors.py`), tenacity retry/backoff, pybreaker circuit
  breaker, crash-safe checkpoint/resume, dead-letter queue for permanently
  failed items, structured JSON logging.
- **Data model**: SQLAlchemy 2.0 + SQLite (Postgres-compatible), Alembic
  migrations, 10 tables, multi-tenant `workspace_id` on every operational
  table from day one.
- **India-aware normalization**: PIN code / district / city / state address
  parsing, `phonenumbers`-based E.164 phone classification (mobile vs
  landline), business-size bucketing (small/medium/large) with chain
  detection.
- **CSV/XLSX export** (`openpyxl`), styled with header fill, frozen panes,
  autofilter, and a Summary sheet.
- **Phone intelligence + digital presence scoring** (Phase 2): contact-page
  phone crawl with decision-maker keyword confidence tagging, Facebook/
  Instagram detection, digital-presence score (0-100, lower = weaker
  footprint = better lead). Fuzzy near-duplicate detection
  (`dedup/fuzzy_match.py`, rapidfuzz token-sort on name + address, fail-closed
  design) wired into the upsert pipeline as a tertiary dedup pass after exact
  `place_id`/`content_hash` matching.
- **Geo-grid competitive rank tracking** (Phase 3): Local Falcon-style lattice
  scan around a center coordinate, Haversine-based grid generation, per-point
  rank computation for a target business and named competitors, fresh
  browser context + rotating proxy per grid point to avoid clustered-IP
  detection.
- **Background job manager + MCP server** (Phase 4): `ThreadPoolExecutor`-
  backed job-ID + poll pattern for both scrape and geo-grid jobs; FastMCP
  stdio server exposing 8 tools (`start_scrape`, `get_scrape_results`,
  `run_geo_grid_scan`, `get_geo_grid_results`, `get_hot_leads`,
  `export_leads_xlsx`, `enrich_leads`, `get_enrichment_status`). Composite
  0-100 lead-priority scoring.
- **Claude-powered lead enrichment** (Phase 5): Batch API integration
  (`claude-haiku-4-5`) for category normalization, digital-gap summaries, and
  outreach-draft generation.
- **Flet desktop UI** (Phase 7): Material 3 Expressive theme (Google Maps
  brand accent colors), NavigationRail shell, scrape form, geo-grid scan
  screen, sortable/filterable leads table with one-click XLSX export.
- **Docs**: README, CONTRIBUTING, Apache-2.0 LICENSE, this CHANGELOG, and
  `TECHNICAL_ARCHITECTURE.md` (full system design + data model + workflow
  diagrams).

### Fixed

- `geo_grid_results` had no `place_id` column, so a tracked target/competitor
  that hadn't been scraped into a `Business` row yet (`business_id IS NULL`)
  couldn't be reliably identified on read-back; the MCP server's
  `get_geo_grid_results` worked around this by re-zipping rows against
  `competitor_place_ids` in insertion order, which broke silently if row
  order ever changed. `place_id` is now stored directly on every
  `GeoGridResult` row (migration `b121d4f8bd3f`) and read back by direct
  lookup instead of positional reconstruction.
- `dedup/fuzzy_match.py` (near-duplicate detection) existed but was never
  called from the upsert path. Wired into `upsert_business` as a fail-closed
  tertiary dedup pass: only runs when the incoming record has an
  `address_raw`, and only compares against existing businesses that also
  have one - this preserves correct behavior for legitimate same-name chain
  branches (no address corroboration = never merged) while catching
  re-scrapes where free-text formatting drifted just enough to miss both
  exact-match dedup keys.

### Known limitations

- **Flet desktop UI (Phase 7) has not been visually verified.** This was
  built and tested in an environment with no display and no Flutter SDK
  installed, so only import-level and pure-helper-function tests exist,
  plus a headless-testing-harness (`flet.testing.FletTestApp`) check that
  confirmed live UI testing requires a Flutter integration-test toolchain
  not present here. Run `gbpleadgen-ui` by hand on a machine with a display
  before relying on it for production use.
- **Claude enrichment (Phase 5) has not been run against the live Anthropic
  API.** All tests mock the SDK; there was no `ANTHROPIC_API_KEY` available
  in the build environment. Set the key and dry-run `enrich_leads` /
  `get_enrichment_status` against a small workspace before trusting it at
  scale.
