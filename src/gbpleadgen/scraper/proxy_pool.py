"""Health-scored proxy rotation with direct-connection fallback.

No real proxies are available to test against in this environment, but the
rotation/health-scoring logic itself is implemented for real: proxies are
scored on a rolling success/failure basis, unhealthy proxies are
de-prioritized (and eventually skipped), and if the pool is empty or every
proxy is unhealthy, callers fall back to a direct connection (proxy=None)
rather than failing the job - direct-only is a valid mode for light usage
per the plan.
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass, field

from gbpleadgen.config import get_settings
from gbpleadgen.logging_conf import get_logger

log = get_logger(__name__)

# Health score bounds and adjustment steps. Kept as named constants rather
# than inline magic numbers.
INITIAL_HEALTH_SCORE = 100.0
MAX_HEALTH_SCORE = 100.0
MIN_HEALTH_SCORE = 0.0
SUCCESS_SCORE_DELTA = 5.0
FAILURE_SCORE_DELTA = -20.0
UNHEALTHY_THRESHOLD = 20.0  # below this, a proxy is skipped (not removed - it can recover)
COOLDOWN_SECONDS_AFTER_FAILURE = 30.0


@dataclass
class ProxyRecord:
    url: str
    health_score: float = INITIAL_HEALTH_SCORE
    success_count: int = 0
    failure_count: int = 0
    last_failure_at: float | None = None

    @property
    def is_healthy(self) -> bool:
        if self.health_score < UNHEALTHY_THRESHOLD:
            return False
        if self.last_failure_at is not None:
            if time.monotonic() - self.last_failure_at < COOLDOWN_SECONDS_AFTER_FAILURE:
                return False
        return True

    def record_success(self) -> None:
        self.success_count += 1
        self.health_score = min(MAX_HEALTH_SCORE, self.health_score + SUCCESS_SCORE_DELTA)

    def record_failure(self) -> None:
        self.failure_count += 1
        self.health_score = max(MIN_HEALTH_SCORE, self.health_score + FAILURE_SCORE_DELTA)
        self.last_failure_at = time.monotonic()


@dataclass
class ProxyPool:
    proxies: list[ProxyRecord] = field(default_factory=list)

    @classmethod
    def from_settings(cls) -> "ProxyPool":
        settings = get_settings()
        return cls(proxies=[ProxyRecord(url=u) for u in settings.proxy_urls])

    def get_proxy(self) -> str | None:
        """Return a proxy URL weighted toward healthier proxies, or None
        (direct connection) if the pool is empty or all proxies are
        currently unhealthy/cooling down."""
        if not self.proxies:
            return None

        healthy = [p for p in self.proxies if p.is_healthy]
        if not healthy:
            log.warning(
                "proxy_pool_exhausted",
                extra={"pool_size": len(self.proxies), "falling_back_to": "direct_connection"},
            )
            return None

        # Weighted random choice favors healthier proxies without always
        # picking the single best one (avoids hammering one proxy).
        weights = [p.health_score for p in healthy]
        chosen = random.choices(healthy, weights=weights, k=1)[0]
        return chosen.url

    def report_result(self, proxy_url: str | None, success: bool) -> None:
        if proxy_url is None:
            return
        for p in self.proxies:
            if p.url == proxy_url:
                if success:
                    p.record_success()
                else:
                    p.record_failure()
                    log.warning(
                        "proxy_marked_unhealthy" if not p.is_healthy else "proxy_failure_recorded",
                        extra={"proxy_url": proxy_url, "health_score": p.health_score},
                    )
                return

    def stats(self) -> list[dict]:
        return [
            {
                "url": p.url,
                "health_score": p.health_score,
                "success_count": p.success_count,
                "failure_count": p.failure_count,
                "healthy": p.is_healthy,
            }
            for p in self.proxies
        ]
