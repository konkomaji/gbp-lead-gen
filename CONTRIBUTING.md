# Contributing to GBP Lead Gen

Thanks for your interest in contributing. This project is built and maintained
by Konko Maji.

## Ground rules

1. **Legal/ethical scope is not negotiable.** This tool scrapes only public,
   logged-out Google Maps pages. Contributions that add login-flow scraping,
   CAPTCHA-solving/bypass, API-key circumvention, or any bot-detection
   evasion beyond basic stealth (realistic viewport/UA, randomized delay)
   will be rejected. See the Legal section in README.md.
2. **Resilience is a first-class requirement, not an afterthought.** Any new
   network call must be wrapped with the retry helpers in
   `src/gbpleadgen/resilience/retry.py`. Any new DOM selector must go into
   `src/gbpleadgen/scraper/selectors.py` as a list with fallbacks, not an
   inline string.
3. **Every operational table carries `workspace_id`.** This project is
   multi-tenant from day one; do not add global (non-workspace-scoped) state.

## Development setup

```bash
git clone <this-repo>
cd gbp
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -e ".[dev]"
playwright install chromium
```

## Running tests

```bash
pytest
```

Unit tests in `tests/unit/` must not require network or a live browser —
`listing_parser.py` is tested against saved HTML fixtures in
`tests/fixtures/`. If you add a new selector or field, add or update a
fixture-based regression test alongside it.

## Database migrations

Schema changes go through Alembic:

```bash
alembic revision --autogenerate -m "describe the change"
alembic upgrade head
```

## Code style

- Type-hint public functions.
- Prefer explicit named constants over magic numbers (see
  `sizing/business_size.py` for the pattern).
- Structured logging only (`logging_conf.py`) — no bare `print()` in library
  code.

## Pull requests

- Keep PRs scoped to one concern.
- Include or update tests for any behavior change.
- Describe manual verification steps if the change touches live scraping
  behavior that can't be covered by fixtures.

## Reporting issues

Open an issue with: what you ran, expected vs actual behavior, and (if a
scraping/parsing issue) a redacted HTML fixture reproducing the DOM shape
that broke, if you're able to capture one.
