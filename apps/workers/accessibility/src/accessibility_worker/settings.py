"""Every limit and threshold of a page-discovery run, in one place.

Read from the environment (`A11Y_*`) with the defaults below, so tuning a
limit or a Discovery Strategy Manager threshold never touches the logic.
"""

import ipaddress
import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    try:
        return int(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    try:
        return float(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def _cidrs(raw: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    networks = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part:
            networks.append(ipaddress.ip_network(part, strict=False))
    return tuple(networks)


@dataclass(frozen=True)
class Thresholds:
    """The Discovery Strategy Manager's knobs (`strategy.decide`)."""

    # Below this much visible text a page is "thin".
    text_min: int = 200
    # An SPA mount point (#root, #app, ...) holding at most this much text is empty.
    mount_text_max: int = 50
    # Inline script characters that, with thin text, mark a bundle-heavy shell.
    bundle_chars_min: int = 100_000
    # Navigation items that only work with JavaScript (no href) before RECOMMENDED fires.
    nav_hrefless_min: int = 3
    # "Low coverage": no sitemap and fewer than this many pages visited so far.
    coverage_low_pages: int = 10

    @classmethod
    def from_env(cls) -> Thresholds:
        d = cls()
        return cls(
            text_min=_int("A11Y_TEXT_MIN", d.text_min),
            mount_text_max=_int("A11Y_MOUNT_TEXT_MAX", d.mount_text_max),
            bundle_chars_min=_int("A11Y_BUNDLE_CHARS_MIN", d.bundle_chars_min),
            nav_hrefless_min=_int("A11Y_NAV_HREFLESS_MIN", d.nav_hrefless_min),
            coverage_low_pages=_int("A11Y_COVERAGE_LOW_PAGES", d.coverage_low_pages),
        )


@dataclass(frozen=True)
class DiscoverySettings:
    max_pages: int = 100
    max_seconds: float = 15 * 60
    concurrency: int = 4
    per_host: int = 2
    min_gap_seconds: float = 0.25
    retry_after_max_seconds: float = 10
    connect_timeout: float = 10
    read_timeout: float = 20
    max_body_bytes: int = 5 * 1024 * 1024
    # Retries after the first attempt, and the wait before each.
    retry_backoff: tuple[float, ...] = (0.5, 2.0)
    max_redirects: int = 5
    pattern_representatives: int = 5
    sitemap_max_files: int = 10
    sitemap_max_bytes: int = 5 * 1024 * 1024
    sitemap_max_depth: int = 2
    not_visited_max: int = 500
    allowed_private_cidrs: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    thresholds: Thresholds = field(default_factory=Thresholds)
    # Browser fallback. Every limit sits inside `max_seconds` (the run's
    # deadline); see BrowserFallback for exactly how each one is counted.
    browser_max_pages: int = 40
    browser_max_seconds: float = 8 * 60
    browser_concurrency: int = 2
    browser_nav_timeout: float = 20
    browser_settle_seconds: float = 4
    sign_in_max_seconds: float = 120
    re_sign_in_max_seconds: float = 60
    # Safe menu clicking (nav_explorer.py), part of each render.
    nav_clicks_per_page: int = 15
    nav_clicks_per_run: int = 60
    nav_explore_seconds: float = 20

    @property
    def render_attempt_worst(self) -> float:
        """The longest one render attempt can take (navigation + settle +
        reading the page), so no attempt starts unless this much time is left."""
        return self.browser_nav_timeout + self.browser_settle_seconds + 1 + self.nav_explore_seconds

    @classmethod
    def from_env(cls) -> DiscoverySettings:
        d = cls()
        return cls(
            max_pages=_int("A11Y_DISCOVERY_MAX_PAGES", d.max_pages),
            max_seconds=_float("A11Y_DISCOVERY_MAX_MINUTES", d.max_seconds / 60) * 60,
            concurrency=_int("A11Y_HTTP_CONCURRENCY", d.concurrency),
            per_host=_int("A11Y_HTTP_PER_HOST", d.per_host),
            min_gap_seconds=_float("A11Y_HTTP_MIN_GAP_SECONDS", d.min_gap_seconds),
            pattern_representatives=_int("A11Y_PATTERN_REPRESENTATIVES", d.pattern_representatives),
            not_visited_max=_int("A11Y_NOT_VISITED_MAX", d.not_visited_max),
            allowed_private_cidrs=_cidrs(os.environ.get("A11Y_ALLOWED_PRIVATE_CIDRS", "")),
            thresholds=Thresholds.from_env(),
            browser_max_pages=_int("A11Y_BROWSER_MAX_PAGES", d.browser_max_pages),
            browser_max_seconds=_float("A11Y_BROWSER_MAX_MINUTES", d.browser_max_seconds / 60) * 60,
            browser_concurrency=_int("A11Y_BROWSER_CONCURRENCY", d.browser_concurrency),
            browser_nav_timeout=_float("A11Y_BROWSER_NAV_TIMEOUT_SECONDS", d.browser_nav_timeout),
            browser_settle_seconds=_float("A11Y_BROWSER_SETTLE_SECONDS", d.browser_settle_seconds),
            sign_in_max_seconds=_float("A11Y_SIGN_IN_MAX_SECONDS", d.sign_in_max_seconds),
            nav_clicks_per_page=_int("A11Y_NAV_CLICKS_PER_PAGE", d.nav_clicks_per_page),
            nav_clicks_per_run=_int("A11Y_NAV_CLICKS_PER_RUN", d.nav_clicks_per_run),
            nav_explore_seconds=_float("A11Y_NAV_EXPLORE_SECONDS", d.nav_explore_seconds),
        )
