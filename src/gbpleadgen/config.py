"""Application configuration via pydantic-settings.

All settings can be overridden with environment variables prefixed
GBPLEADGEN_ (see .env.example), or by placing a .env file in the project
root / current working directory.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GBPLEADGEN_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Database ---
    database_url: str = Field(default="sqlite:///./gbpleadgen.db")

    # --- Logging ---
    log_level: str = Field(default="INFO")
    log_format: str = Field(default="json")  # "json" or "console"

    # --- Scraper behavior ---
    headless: bool = Field(default=True)
    max_results_ceiling: int = Field(default=500)
    min_action_delay_seconds: float = Field(default=0.8)
    max_action_delay_seconds: float = Field(default=2.4)
    page_timeout_ms: int = Field(default=30_000)

    # --- Retry / resilience ---
    max_retry_attempts: int = Field(default=4)
    retry_backoff_multiplier_seconds: float = Field(default=1.0)
    circuit_breaker_fail_max: int = Field(default=5)
    circuit_breaker_reset_timeout_seconds: int = Field(default=60)
    checkpoint_batch_size: int = Field(default=10)

    # --- Proxy pool ---
    proxy_list: str = Field(default="")  # comma-separated proxy URLs

    # --- Geo-grid rank tracking (Phase 3) ---
    # Conservative default cap on grid_size**2 (default caps grid_size at 7,
    # i.e. 7x7=49 points) - clustered coordinate-burst searches are the
    # highest detection-risk pattern per the plan, so this is deliberately
    # small rather than permissive by default.
    geo_grid_max_points: int = Field(default=49)

    # --- Workspace ---
    default_workspace_name: str = Field(default="default")

    # --- Background job manager (Phase 4) ---
    # MCP tool calls aren't built for multi-minute jobs, so scrape/geo-grid
    # jobs run in a small background thread pool instead (job-ID + poll
    # pattern, same as Apify/Firecrawl). Kept small by default since each
    # worker drives its own Playwright browser instance.
    job_manager_max_workers: int = Field(default=4)

    # --- Desktop UI (Phase 7) ---
    # The Flet UI polls scrape_jobs/geo_grid job status rather than blocking,
    # same job-ID + poll pattern job_manager.py already uses for the MCP
    # server - these two tunables control that poll loop.
    ui_poll_interval_seconds: float = Field(default=2.0)
    ui_job_poll_timeout_seconds: float = Field(default=900.0)
    # Where the leads table's one-click XLSX export writes files, relative to
    # the current working directory unless given as an absolute path.
    ui_export_dir: str = Field(default="exports")

    @property
    def proxy_urls(self) -> list[str]:
        return [p.strip() for p in self.proxy_list.split(",") if p.strip()]

    @property
    def sqlite_path(self) -> Path | None:
        """Return the filesystem path for a sqlite:/// URL, or None for other backends."""
        prefix = "sqlite:///"
        if self.database_url.startswith(prefix):
            return Path(self.database_url[len(prefix):])
        return None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings singleton. Call get_settings.cache_clear() in tests
    if you need to re-read environment variables."""
    return Settings()
