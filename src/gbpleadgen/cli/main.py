"""Typer CLI app. Phase 1 exposes a single `scrape` command:

    gbpleadgen scrape --query "restaurant" --location "Kolkata" \
        --max-results 50 --out leads.xlsx

Scraped businesses are persisted to SQLite (see db/engine.py, workspace-
scoped) AND exported to CSV/XLSX (chosen by --out's extension).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from gbpleadgen.config import get_settings
from gbpleadgen.db.engine import init_db, session_scope
from gbpleadgen.db.models import Business
from gbpleadgen.db.repository import (
    compute_content_hash,
    count_businesses_by_normalized_name,
    create_scrape_job,
    find_business_by_content_hash,
    find_business_by_place_id,
    get_or_create_workspace,
    list_businesses_for_job,
    list_businesses_missing_digital_presence_score,
    mark_job_completed,
    mark_job_failed,
    mark_job_running,
    touch_business_last_seen,
    upsert_business,
    upsert_business_phone,
    upsert_digital_presence_score,
)
from gbpleadgen.digital_presence import compute_digital_presence_score
from gbpleadgen.export.csv_export import export_businesses_csv
from gbpleadgen.export.geo_grid_export import export_geo_grid_rank_summary
from gbpleadgen.export.xlsx_export import export_businesses_xlsx
from gbpleadgen.logging_conf import configure_logging, get_logger, log_context
from gbpleadgen.phone.decision_maker import fetch_contact_page_phones
from gbpleadgen.resilience.circuit_breaker import SearchCircuitOpenError
from gbpleadgen.resilience.retry import TerminalError
from gbpleadgen.scraper.browser import launch_browser, new_page, new_stealth_context
from gbpleadgen.scraper.geo_grid import generate_grid_points, run_geo_grid_scan
from gbpleadgen.scraper.maps_search import run_keyword_search
from gbpleadgen.scraper.proxy_pool import ProxyPool
from gbpleadgen.sizing.business_size import compute_business_size, detect_is_chain, normalize_business_name
from gbpleadgen.social_detectors import fetch_social_signals

app = typer.Typer(
    name="gbpleadgen",
    help="Scrape public Google Maps listings and surface lead-worthy businesses.",
    add_completion=False,
)
console = Console()
log = get_logger(__name__)


async def _scrape_async(
    job_id: str,
    workspace_id: str,
    query: str,
    location: str,
    max_results: int,
    headless: bool,
):
    from gbpleadgen.db.models import ScrapeJob

    settings = get_settings()
    proxy_pool = ProxyPool.from_settings()

    with session_scope() as session:
        job = session.get(ScrapeJob, job_id)
        mark_job_running(session, job)

    summaries = []
    error_message: str | None = None

    async with launch_browser(headless=headless) as browser:
        async with new_stealth_context(browser, proxy_pool=proxy_pool) as (context, proxy_url):
            page = await new_page(context)
            try:
                with session_scope() as session:
                    job = session.get(ScrapeJob, job_id)
                    summaries = await run_keyword_search(
                        session,
                        job,
                        page=page,
                        query=query,
                        location=location,
                        max_results=max_results,
                    )
                proxy_pool.report_result(proxy_url, success=True)
            except SearchCircuitOpenError as exc:
                error_message = f"Circuit breaker open: {exc}"
                proxy_pool.report_result(proxy_url, success=False)
            except TerminalError as exc:
                error_message = f"Terminal scraping error: {exc}"
                proxy_pool.report_result(proxy_url, success=False)
            except Exception as exc:  # noqa: BLE001 - top-level job boundary, must not crash the CLI
                error_message = f"Unexpected error: {exc}"
                log.exception("scrape_unexpected_error", extra={"job_id": job_id})
                proxy_pool.report_result(proxy_url, success=False)

    return summaries, error_message


@app.command()
def scrape(
    query: str = typer.Option(..., "--query", "-q", help="Search keyword, e.g. 'restaurant'"),
    location: str = typer.Option(..., "--location", "-l", help="Location, e.g. 'Kolkata'"),
    max_results: int = typer.Option(50, "--max-results", "-n", help="Max listings to collect"),
    out: Path = typer.Option(..., "--out", "-o", help="Output file path (.xlsx or .csv)"),
    workspace: str = typer.Option(None, "--workspace", "-w", help="Workspace name (default from config)"),
    headless: bool = typer.Option(True, "--headless/--headed", help="Run Chromium headless or headed"),
    rescan: bool = typer.Option(
        False, "--rescan/--no-rescan",
        help="Skip rewriting businesses whose content_hash is unchanged since last scrape (still bumps last_seen_at).",
    ),
):
    """Scrape public Google Maps listings for QUERY near LOCATION and export
    to CSV/XLSX. Rows are also persisted to SQLite (workspace-scoped,
    deduplicated by place_id / content_hash). With --rescan, businesses whose
    content_hash hasn't changed since the last scrape are left untouched
    (aside from last_seen_at) instead of rewritten, so re-scraping the same
    area repeatedly is cheap."""
    configure_logging()
    settings = get_settings()
    workspace_name = workspace or settings.default_workspace_name

    ceiling = settings.max_results_ceiling
    if max_results > ceiling:
        console.print(f"[yellow]max-results {max_results} exceeds configured ceiling {ceiling}; clamping.[/yellow]")
        max_results = ceiling

    if out.suffix.lower() not in (".xlsx", ".csv"):
        console.print(f"[red]Unsupported output extension '{out.suffix}'. Use .xlsx or .csv.[/red]")
        raise typer.Exit(code=2)

    init_db()

    with session_scope() as session:
        ws = get_or_create_workspace(session, workspace_name)
        job = create_scrape_job(
            session,
            workspace_id=ws.id,
            job_type="keyword_search",
            query=query,
            location=location,
            max_results=max_results,
        )
        job_id, workspace_id = job.id, ws.id

    console.print(f"[bold]gbpleadgen[/bold] scrape starting - query=[cyan]{query}[/cyan] location=[cyan]{location}[/cyan] max_results={max_results}")
    console.print(f"workspace=[magenta]{workspace_name}[/magenta] job_id=[dim]{job_id}[/dim]")

    with log_context(job_id=job_id, workspace_id=workspace_id):
        try:
            summaries, error_message = asyncio.run(
                _scrape_async(job_id, workspace_id, query, location, max_results, headless)
            )
        except Exception as exc:  # noqa: BLE001 - CLI top-level: report cleanly, never a raw traceback
            console.print(f"[red]Scrape failed to run: {exc}[/red]")
            with session_scope() as session:
                from gbpleadgen.db.models import ScrapeJob

                job = session.get(ScrapeJob, job_id)
                if job is not None:
                    mark_job_failed(session, job, str(exc))
            raise typer.Exit(code=1)

    with session_scope() as session:
        from gbpleadgen.db.models import ScrapeJob

        job = session.get(ScrapeJob, job_id)

        if error_message and not summaries:
            mark_job_failed(session, job, error_message)
            console.print(f"[red]Scrape job failed:[/red] {error_message}")
            console.print(f"[dim]Job status recorded in SQLite (job_id={job_id}, status=failed).[/dim]")
            raise typer.Exit(code=1)

        # Compute business_size + is_chain + content_hash, then upsert each business.
        persisted_count = 0
        new_count = 0
        updated_count = 0
        unchanged_count = 0
        for summary in summaries:
            normalized = normalize_business_name(summary.name)
            existing_count = count_businesses_by_normalized_name(session, workspace_id, normalized)
            # +1 to account for this business itself when it's a brand-new row.
            is_chain = detect_is_chain(existing_count + 1)
            summary.is_chain = is_chain
            summary.business_size = compute_business_size(summary.review_count, is_chain)
            summary.content_hash = compute_content_hash(summary)

            if rescan:
                existing = None
                if summary.place_id:
                    existing = find_business_by_place_id(session, workspace_id, summary.place_id)
                if existing is None:
                    existing = find_business_by_content_hash(session, workspace_id, summary.content_hash)
                if existing is not None and existing.content_hash == summary.content_hash:
                    touch_business_last_seen(session, existing)
                    unchanged_count += 1
                    persisted_count += 1
                    continue

            _, created = upsert_business(session, workspace_id=workspace_id, source_job_id=job_id, summary=summary)
            if created:
                new_count += 1
            else:
                updated_count += 1
            persisted_count += 1

        log.info(
            "scrape_persist_summary",
            extra={"new": new_count, "updated": updated_count, "unchanged": unchanged_count, "rescan": rescan},
        )
        console.print(
            f"[dim]Persisted: {new_count} new, {updated_count} updated, {unchanged_count} unchanged (rescan={rescan}).[/dim]"
        )

        if error_message:
            # Partial results: job completes but the error is preserved for visibility.
            job.error_message = error_message
        mark_job_completed(session, job, persisted_count)

        businesses = list_businesses_for_job(session, job_id)

        if out.suffix.lower() == ".xlsx":
            export_businesses_xlsx(businesses, out)
        else:
            export_businesses_csv(businesses, out)

        _print_summary_table(businesses)

    console.print(f"[green]Done.[/green] {persisted_count} businesses persisted to SQLite and exported to [bold]{out}[/bold]")
    if error_message:
        console.print(f"[yellow]Note: job completed with partial results due to: {error_message}[/yellow]")


def _print_summary_table(businesses) -> None:  # type: ignore[no-untyped-def]
    if not businesses:
        console.print("[yellow]No businesses extracted.[/yellow]")
        return
    table = Table(title="Scrape Results (preview)", show_lines=False)
    table.add_column("Name", overflow="fold")
    table.add_column("Size")
    table.add_column("Rating")
    table.add_column("Reviews")
    table.add_column("Phone")
    for b in businesses[:15]:
        table.add_row(
            b.name or "",
            b.business_size or "",
            f"{b.rating:.1f}" if b.rating is not None else "",
            str(b.review_count) if b.review_count is not None else "",
            b.phone_raw or "",
        )
    console.print(table)
    if len(businesses) > 15:
        console.print(f"[dim]...and {len(businesses) - 15} more (see exported file).[/dim]")


async def _enrich_leads_async(workspace_id: str, limit: int, headless: bool) -> dict:
    """Phase 2 enrichment: for each business in the workspace still missing a
    digital_presence_score row, fetch social signals + best-effort
    contact-page phones and persist both. Deliberately NOT part of the
    scrape flow - this is an extra network round-trip per business (social
    homepage fetch + up to 4 contact-page candidates), so it only runs when
    explicitly invoked via this separate command."""
    proxy_pool = ProxyPool.from_settings()
    stats = {"processed": 0, "scores_written": 0, "phones_written": 0, "failed": 0}

    with session_scope() as session:
        businesses = list_businesses_missing_digital_presence_score(session, workspace_id, limit)
        business_ids = [(b.id, b.website) for b in businesses]

    if not business_ids:
        return stats

    async with launch_browser(headless=headless) as browser:
        async with new_stealth_context(browser, proxy_pool=proxy_pool) as (context, proxy_url):
            page = await new_page(context)
            for business_id, website in business_ids:
                stats["processed"] += 1
                try:
                    social_signals = await fetch_social_signals(website)
                    phones = await fetch_contact_page_phones(page, website) if website else []
                except Exception as exc:  # noqa: BLE001 - one bad website must not kill the batch
                    log.warning("enrich_lead_failed", extra={"business_id": business_id, "error": str(exc)})
                    stats["failed"] += 1
                    continue

                with session_scope() as session:
                    business = session.get(Business, business_id)
                    if business is None:
                        continue
                    score_result = compute_digital_presence_score(business, social_signals)
                    upsert_digital_presence_score(
                        session,
                        business_id=business_id,
                        score=score_result["score"],
                        has_facebook=score_result["has_facebook"],
                        facebook_url=score_result["facebook_url"],
                        has_instagram=score_result["has_instagram"],
                        instagram_url=score_result["instagram_url"],
                        gbp_claimed_signal=score_result["gbp_claimed_signal"],
                        review_velocity=score_result["review_velocity"],
                        photo_count_signal=score_result["photo_count_signal"],
                    )
                    stats["scores_written"] += 1

                    for phone in phones:
                        upsert_business_phone(
                            session,
                            business_id=business_id,
                            phone_e164=phone["phone_e164"],
                            phone_type=phone["phone_type"],
                            source=phone["source"],
                            role_tag=phone["role_tag"],
                            confidence_score=phone["confidence_score"],
                            extracted_context=phone["extracted_context"],
                        )
                        stats["phones_written"] += 1

            proxy_pool.report_result(proxy_url, success=True)

    return stats


@app.command(name="enrich-leads")
def enrich_leads(
    workspace: str = typer.Option(None, "--workspace", "-w", help="Workspace name (default from config)"),
    limit: int = typer.Option(50, "--limit", "-n", help="Max businesses to enrich this run"),
    headless: bool = typer.Option(True, "--headless/--headed", help="Run Chromium headless or headed"),
):
    """Best-effort Phase 2 enrichment: fetch social signals + contact-page
    phones for businesses in WORKSPACE that don't have a digital_presence
    score yet, and write business_phones + digital_presence_scores rows.
    Not run automatically by `scrape` - this is a separate, opt-in,
    slower pass (one extra site fetch per business)."""
    configure_logging()
    settings = get_settings()
    workspace_name = workspace or settings.default_workspace_name

    init_db()

    with session_scope() as session:
        ws = get_or_create_workspace(session, workspace_name)
        workspace_id = ws.id

    console.print(f"[bold]gbpleadgen[/bold] enrich-leads starting - workspace=[magenta]{workspace_name}[/magenta] limit={limit}")

    with log_context(workspace_id=workspace_id):
        stats = asyncio.run(_enrich_leads_async(workspace_id, limit, headless))

    log.info("enrich_leads_summary", extra=stats)
    console.print(
        f"[green]Done.[/green] processed={stats['processed']} "
        f"scores_written={stats['scores_written']} phones_written={stats['phones_written']} failed={stats['failed']}"
    )


async def _geogrid_async(
    job_id: str,
    keyword: str,
    center_lat: float,
    center_lng: float,
    radius_km: float,
    grid_size: int,
    target_place_id: str | None,
    competitor_place_ids: list[str],
    max_results_per_point: int,
    headless: bool,
):
    from gbpleadgen.db.models import ScrapeJob

    proxy_pool = ProxyPool.from_settings()

    with session_scope() as session:
        job = session.get(ScrapeJob, job_id)
        mark_job_running(session, job)

    point_ranks = []
    error_message: str | None = None

    async with launch_browser(headless=headless) as browser:
        try:
            with session_scope() as session:
                job = session.get(ScrapeJob, job_id)
                _scan, point_ranks = await run_geo_grid_scan(
                    session,
                    job,
                    browser=browser,
                    keyword=keyword,
                    center_lat=center_lat,
                    center_lng=center_lng,
                    radius_km=radius_km,
                    grid_size=grid_size,
                    target_place_id=target_place_id,
                    competitor_place_ids=competitor_place_ids,
                    max_results_per_point=max_results_per_point,
                    proxy_pool=proxy_pool,
                )
        except SearchCircuitOpenError as exc:
            error_message = f"Circuit breaker open: {exc}"
        except TerminalError as exc:
            error_message = f"Terminal scraping error: {exc}"
        except ValueError as exc:
            # Shouldn't normally reach here - the CLI validates grid_size
            # against geo_grid_max_points before launching the browser - but
            # guarded anyway so a bad param never surfaces as a raw traceback.
            error_message = str(exc)
        except Exception as exc:  # noqa: BLE001 - top-level job boundary, must not crash the CLI
            error_message = f"Unexpected error: {exc}"
            log.exception("geogrid_unexpected_error", extra={"job_id": job_id})

    return point_ranks, error_message


@app.command()
def geogrid(
    keyword: str = typer.Option(..., "--keyword", "-k", help="Search keyword, e.g. 'plumber'"),
    center_lat: float = typer.Option(..., "--center-lat", help="Grid center latitude"),
    center_lng: float = typer.Option(..., "--center-lng", help="Grid center longitude"),
    radius_km: float = typer.Option(..., "--radius-km", help="Grid half-span in km from the center point"),
    grid_size: int = typer.Option(5, "--grid-size", help="Grid is grid_size x grid_size search points"),
    target_place_id: str = typer.Option(
        None, "--target-place-id", help="Your business's Google place_id to track rank for"
    ),
    competitor_place_id: list[str] = typer.Option(
        [], "--competitor-place-id", help="A competitor's place_id to track rank for (repeatable)"
    ),
    max_results_per_point: int = typer.Option(
        20, "--max-results-per-point", help="Max results to inspect per grid point"
    ),
    out: Path = typer.Option(..., "--out", "-o", help="Output XLSX path for the rank-summary export"),
    workspace: str = typer.Option(None, "--workspace", "-w", help="Workspace name (default from config)"),
    headless: bool = typer.Option(True, "--headless/--headed", help="Run Chromium headless or headed"),
):
    """Run a geo-grid competitive rank-tracking scan (Local Falcon-style):
    search KEYWORD from a lattice of GRID_SIZE x GRID_SIZE points spanning
    +/-RADIUS_KM around (CENTER_LAT, CENTER_LNG), and report where
    TARGET_PLACE_ID and each --competitor-place-id rank at every point."""
    configure_logging()
    settings = get_settings()
    workspace_name = workspace or settings.default_workspace_name

    try:
        generate_grid_points(center_lat, center_lng, radius_km, grid_size)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2)

    if out.suffix.lower() != ".xlsx":
        console.print(f"[red]Unsupported output extension '{out.suffix}'. Use .xlsx.[/red]")
        raise typer.Exit(code=2)

    init_db()

    competitor_place_ids = list(competitor_place_id)

    with session_scope() as session:
        ws = get_or_create_workspace(session, workspace_name)
        job = create_scrape_job(
            session,
            workspace_id=ws.id,
            job_type="geo_grid_scan",
            query=keyword,
            location=None,
            max_results=max_results_per_point,
            params={
                "center_lat": center_lat,
                "center_lng": center_lng,
                "radius_km": radius_km,
                "grid_size": grid_size,
                "target_place_id": target_place_id,
                "competitor_place_ids": competitor_place_ids,
            },
        )
        job_id, workspace_id = job.id, ws.id

    console.print(
        f"[bold]gbpleadgen[/bold] geogrid starting - keyword=[cyan]{keyword}[/cyan] "
        f"center=[cyan]{center_lat},{center_lng}[/cyan] radius_km={radius_km} grid_size={grid_size}"
    )
    console.print(f"workspace=[magenta]{workspace_name}[/magenta] job_id=[dim]{job_id}[/dim]")

    with log_context(job_id=job_id, workspace_id=workspace_id):
        try:
            point_ranks, error_message = asyncio.run(
                _geogrid_async(
                    job_id,
                    keyword,
                    center_lat,
                    center_lng,
                    radius_km,
                    grid_size,
                    target_place_id,
                    competitor_place_ids,
                    max_results_per_point,
                    headless,
                )
            )
        except Exception as exc:  # noqa: BLE001 - CLI top-level: report cleanly, never a raw traceback
            console.print(f"[red]Geo-grid scan failed to run: {exc}[/red]")
            with session_scope() as session:
                from gbpleadgen.db.models import ScrapeJob

                job = session.get(ScrapeJob, job_id)
                if job is not None:
                    mark_job_failed(session, job, str(exc))
            raise typer.Exit(code=1)

    with session_scope() as session:
        from gbpleadgen.db.models import ScrapeJob

        job = session.get(ScrapeJob, job_id)

        if error_message and not point_ranks:
            mark_job_failed(session, job, error_message)
            console.print(f"[red]Geo-grid scan failed:[/red] {error_message}")
            console.print(f"[dim]Job status recorded in SQLite (job_id={job_id}, status=failed).[/dim]")
            raise typer.Exit(code=1)

        if error_message:
            job.error_message = error_message
        mark_job_completed(session, job, len(point_ranks))

    export_geo_grid_rank_summary(point_ranks, target_place_id, competitor_place_ids, out, keyword=keyword)

    console.print(
        f"[green]Done.[/green] {len(point_ranks)} grid points scanned, exported to [bold]{out}[/bold]"
    )
    if error_message:
        console.print(f"[yellow]Note: scan completed with partial results due to: {error_message}[/yellow]")


if __name__ == "__main__":
    app()
