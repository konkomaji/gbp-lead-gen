"""Randomized delay/jitter and UA rotation for best-effort stealth.

This is NOT a CAPTCHA solver or detection-bypass tool - per the plan's
legal stance, we only make automated browsing look less like a robotic
burst of requests (human-plausible timing, realistic/rotating UA strings).
If Google blocks us anyway, the circuit breaker trips and we back off -
we do not attempt to defeat detection.
"""
from __future__ import annotations

import asyncio
import random

from gbpleadgen.config import get_settings

# A small, realistic pool of recent desktop Chrome UA strings. Rotated
# per-session (not per-request) to avoid looking like a UA-cycling bot,
# which is itself a detection signal.
USER_AGENT_POOL: list[str] = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]

# Realistic desktop viewport sizes, rotated per-session.
VIEWPORT_POOL: list[dict[str, int]] = [
    {"width": 1920, "height": 1080},
    {"width": 1536, "height": 864},
    {"width": 1440, "height": 900},
]


def pick_user_agent() -> str:
    return random.choice(USER_AGENT_POOL)


def pick_viewport() -> dict[str, int]:
    return random.choice(VIEWPORT_POOL)


def jittered_delay_seconds() -> float:
    """A single human-plausible delay, bounded by config min/max."""
    settings = get_settings()
    lo, hi = settings.min_action_delay_seconds, settings.max_action_delay_seconds
    if hi <= lo:
        return lo
    return random.uniform(lo, hi)


async def human_pause() -> None:
    """Await a jittered delay. Call between scroll/click actions so request
    timing doesn't look like a fixed-interval script."""
    await asyncio.sleep(jittered_delay_seconds())


def scroll_step_pixels() -> int:
    """Randomized scroll distance per pagination step, avoiding a
    suspiciously constant scroll delta."""
    return random.randint(800, 1600)
