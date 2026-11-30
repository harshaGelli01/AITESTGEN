"""One page-discovery run: sitemap, then a bounded link crawl over HTTP.

* Frontier by priority: the start URL, then URLs of patterns not seen yet,
  then more of a seen pattern up to `pattern_representatives`, then the rest
  — nothing is ever dropped because of its pattern.
* The page cap counts unique visited pages and is reserved before each fetch
  (single-threaded asyncio: the check and the increment can't interleave);
  the deadline is checked before each fetch.
* Every page is saved as soon as it is read (`Store`), so a cancelled or
  timed-out run keeps what it found.
* Links are filtered (other origin, unapproved domain, sign-out /
  destructive) before they enter the queue, so they're never requested.
* When a limit stops the run, the URLs still queued are saved as
  `not_visited` (excluded, at most `not_visited_max`) — never silently lost.

Persistence and the browser fallback are injected (`Store`,
`FallbackHandler`) so the whole run is testable without a database.
"""

import asyncio
import heapq
import itertools
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

from accessibility_worker.fallback import FallbackHandler
from accessibility_worker.html_extract import PageSignals, extract
from accessibility_worker.http_fetcher import FetchResult, HttpFetcher
from accessibility_worker.net_guard import Blocked, NetGuard
from accessibility_worker.settings import DiscoverySettings
from accessibility_worker.sitemap import SitemapResult, read_sitemaps
from accessibility_worker.strategy import (
    BROWSER_RECOMMENDED,
    BROWSER_REQUIRED,
    FAILED,
    Decision,
    SiteContext,
    decide,
    failed,
)
from accessibility_worker.urls import is_destructive, normalize, path_for_log, url_pattern

logger = logging.getLogger(__name__)


@dataclass
class PageRecord:
    url: str
    url_pattern: str
    sources: list[str]
    visit_status: str  # visited | not_visited | failed
    title: str | None = None
    decision: Decision | None = None
    http_status: int | None = None
    fetch_error: str | None = None


@dataclass
class Counters:
    pages_visited: int = 0
    pages_failed: int = 0
    pages_need_browser: int = 0
    pages_need_sign_in: int = 0
    not_visited: int = 0


@dataclass
class Outcome:
    status: str  # complete | incomplete | failed
    counters: Counters
    limitations: list[dict] = field(default_factory=list)
    failure_reason: str | None = None


class Store(Protocol):
    async def save_page(self, record: PageRecord) -> None: ...

    async def add_source(self, url: str, source: str) -> None: ...

    async def save_progress(self, stage: str, counters: Counters) -> None: ...


def _without_query(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/') or '/'}"


class Coordinator:
    def __init__(
        self,
        *,
        start_url: str,
        login_url: str | None,
        auth_method: str,
        settings: DiscoverySettings,
        guard: NetGuard,
        fetcher: HttpFetcher,
        store: Store,
        fallback: FallbackHandler,
        heartbeat: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.start_url = normalize(start_url) or start_url
        self.login_key = (
            _without_query(normalize(login_url, self.start_url) or "") if login_url else None
        )
        self.auth_method = auth_method
        self.settings = settings
        self.guard = guard
        self.fetcher = fetcher
        self.store = store
        self.fallback = fallback
        self.heartbeat = heartbeat
        self.clock = clock
        self.counters = Counters()
        self._heap: list[tuple[int, int, str]] = []
        self._seq = itertools.count()
        self._sources: dict[str, list[str]] = {}
        self._queued: set[str] = set()
        self._done: set[str] = set()
        self._pattern_seen: Counter[str] = Counter()
        self._reserved = 0
        self._inflight = 0
        self._changed = asyncio.Condition()
        self._stop_reason: str | None = None
        self._sitemap = SitemapResult()
        self._site_is_spa = False
        self._start_failed: str | None = None
        self._deadline = 0.0
        self._overflow = 0
        self._unvisited_total = 0

    # --- frontier ------------------------------------------------------------

    def _tier(self, url: str) -> int:
        if url == self.start_url:
            return 0
        seen = self._pattern_seen[url_pattern(url)]
        if seen == 0:
            return 1
        return 2 if seen < self.settings.pattern_representatives else 3

    def _enqueue(self, url: str, source: str) -> bool:
        sources = self._sources.setdefault(url, [])
        new_source = source not in sources
        if new_source:
            sources.append(source)
        if url in self._done:
            return new_source  # already read: only its sources grow
        if url not in self._queued:
            self._queued.add(url)
            heapq.heappush(self._heap, (self._tier(url), next(self._seq), url))
        return False

    def _pop(self) -> str | None:
        while self._heap:
            tier, _, url = heapq.heappop(self._heap)
            if url not in self._queued:
                continue
            current = self._tier(url)
            if current > tier:  # its pattern filled up since it was queued
                heapq.heappush(self._heap, (current, next(self._seq), url))
                continue
            self._queued.discard(url)
            return url
        return None

    def _requeue(self, url: str) -> None:
        self._queued.add(url)
        heapq.heappush(self._heap, (self._tier(url), next(self._seq), url))

    # --- run -----------------------------------------------------------------

    async def run(self) -> Outcome:
        self._deadline = self.clock() + self.settings.max_seconds
        try:
            self.guard.check_url(self.start_url)
        except Blocked:
            return Outcome("failed", self.counters, failure_reason="start_blocked")

        await self.store.save_progress("reading_sitemap", self.counters)
        try:
            self._sitemap = await read_sitemaps(self.fetcher, self.start_url, self.settings)
        except Exception:  # a broken sitemap never fails the run
            logger.warning("sitemap could not be read", exc_info=True)
            self._sitemap = SitemapResult(unreadable=True)
        self._enqueue(self.start_url, "start")
        for url in self._sitemap.urls:
            if self._allowed(url):
                self._enqueue(url, "sitemap")

        await self.store.save_progress("crawling", self.counters)
        workers = [
            asyncio.create_task(self._worker()) for _ in range(max(1, self.settings.concurrency))
        ]
        try:
            await asyncio.gather(*workers)
        finally:
            for task in workers:
                task.cancel()

        await self.store.save_progress("finishing", self.counters)
        await self._save_not_visited()
        await self.fallback.drain(self._deadline)
        await self.store.save_progress("finishing", self.counters)
        return self._outcome()

    def _allowed(self, url: str) -> bool:
        try:
            self.guard.check_url(url)
        except Blocked:
            return False
        return True

    async def _worker(self) -> None:
        while True:
            async with self._changed:
                while True:
                    if self._stop_reason is not None:
                        return
                    url = self._pop()
                    if url is not None:
                        break
                    if self._inflight == 0:
                        self._changed.notify_all()
                        return
                    await self._changed.wait()
                if self._reserved >= self.settings.max_pages:
                    self._stop(url, "max_pages")
                    return
                if self.clock() >= self._deadline:
                    self._stop(url, "max_duration")
                    return
                self._reserved += 1
                self._inflight += 1
            try:
                await self._visit(url)
            finally:
                async with self._changed:
                    self._inflight -= 1
                    self._changed.notify_all()

    def _stop(self, url: str, reason: str) -> None:
        self._requeue(url)
        self._stop_reason = self._stop_reason or reason
        self._changed.notify_all()

    async def _visit(self, url: str) -> None:
        self.heartbeat()
        self._done.add(url)
        self._pattern_seen[url_pattern(url)] += 1
        result = await self.fetcher.fetch(url)
        # Sent to the sign-in page: the page is this URL (behind sign-in), not
        # the login page — each protected page keeps its own row.
        to_login = (
            self.login_key is not None
            and bool(result.redirects)
            and _without_query(result.final_url) == self.login_key
            and _without_query(url) != self.login_key
        )
        page_url = url
        if result.error_code is None and result.final_url != url and not to_login:
            page_url = result.final_url
            if page_url in self._done:
                self._reserved -= 1  # the same page under another URL: not a new one
                return
            self._done.add(page_url)
            self._queued.discard(page_url)
            merged = self._sources.setdefault(page_url, [])
            merged.extend(s for s in self._sources.get(url, []) if s not in merged)

        record, links = self._read(url, page_url, result, to_login)
        if record is None:
            self._reserved -= 1
            return
        await self._record(record)
        for link_url, source in links:
            # True when the link points at a page already saved: record the new source.
            if self._enqueue(link_url, source):
                await self.store.add_source(link_url, source)
        await self.store.save_progress("crawling", self.counters)

    def _read(
        self, url: str, page_url: str, result: FetchResult, to_login: bool
    ) -> tuple[PageRecord | None, list[tuple[str, str]]]:
        sources = self._sources.get(page_url) or self._sources.get(url) or ["link"]
        record = PageRecord(
            url=page_url,
            url_pattern=url_pattern(page_url),
            sources=list(sources),
            visit_status="visited",
            http_status=result.status,
        )
        site = SiteContext(len(self._sitemap.urls), self.counters.pages_visited, self.auth_method)
        if result.error_code is not None:
            record.decision = failed(result.error_code)
            record.visit_status, record.fetch_error = "failed", result.error
            if url == self.start_url:
                self._start_failed = result.error_code
            return record, []
        if result.status is not None and result.status >= 300 and result.status < 400:
            record.decision = failed("http_4xx", result.status)
            record.visit_status, record.fetch_error = "failed", "unfollowed redirect"
            return record, []
        if result.ok and not result.is_html and not to_login:
            return None, []  # a file (PDF, image, ...), not a page to check
        signals = PageSignals(
            status=result.status, content_type=result.content_type, final_url=page_url
        )
        links: list[tuple[str, str]] = []
        if result.is_html and result.body:
            signals, base = extract(result.body.decode("utf-8", "replace"), base_url=page_url)
            signals.status, signals.content_type, signals.final_url = (
                result.status,
                result.content_type,
                page_url,
            )
            for link in signals.links:
                target = normalize(link.href, base)
                if target is None or target == page_url or not self._allowed(target):
                    continue
                if is_destructive(link.text, target):
                    logger.info("skipped sign-out/destructive link %s", path_for_log(target))
                    continue
                links.append((target, "link"))
            signals.internal_links = len(links)
        signals.redirected_to_login = to_login
        record.title = None if to_login else signals.title  # not the login page's title
        record.decision = decide(signals, site, self.settings.thresholds)
        if record.decision.kind == FAILED:
            record.visit_status, record.fetch_error = "failed", record.decision.reason
            if url == self.start_url:
                self._start_failed = record.decision.reason_code
            return record, []
        if (
            url == self.start_url
            and record.decision.reason_code == "spa_shell"
            and not self._sitemap.urls
        ):
            self._site_is_spa = True
        return record, links

    async def _record(self, record: PageRecord) -> None:
        decision = record.decision
        if record.visit_status == "failed":
            self.counters.pages_failed += 1
        else:
            self.counters.pages_visited += 1
        if decision is not None and decision.kind in (BROWSER_REQUIRED, BROWSER_RECOMMENDED):
            if decision.reason_code == "sign_in_required":
                self.counters.pages_need_sign_in += 1
            else:
                self.counters.pages_need_browser += 1
            await self.fallback.submit(record.url, decision)
        logger.info(
            "page %s -> %s/%s",
            path_for_log(record.url),
            decision.kind if decision else "-",
            decision.reason_code if decision else "-",
        )
        await self.store.save_page(record)

    async def _save_not_visited(self) -> None:
        remaining: list[str] = []
        while (url := self._pop()) is not None:
            remaining.append(url)
        self._overflow = max(0, len(remaining) - self.settings.not_visited_max)
        for url in remaining[: self.settings.not_visited_max]:
            await self.store.save_page(
                PageRecord(
                    url=url,
                    url_pattern=url_pattern(url),
                    sources=list(self._sources.get(url, ["link"])),
                    visit_status="not_visited",
                )
            )
            self.counters.not_visited += 1
        self._unvisited_total = len(remaining)

    def _outcome(self) -> Outcome:
        c = self.counters
        if c.pages_visited == 0 and self._start_failed is not None:
            reason = (
                "start_blocked"
                if self._start_failed in ("blocked_address", "blocked_redirect")
                else "unreachable"
            )
            return Outcome("failed", c, failure_reason=reason)
        limitations: list[dict] = []
        if self._stop_reason == "max_pages":
            limitations.append({"code": "max_pages", "count": self._unvisited_total})
        elif self._stop_reason == "max_duration":
            limitations.append({"code": "max_duration", "count": self._unvisited_total})
        if self._site_is_spa:
            limitations.append({"code": "site_is_spa"})
        if c.pages_need_browser:
            limitations.append({"code": "needs_browser", "count": c.pages_need_browser})
        if c.pages_need_sign_in:
            limitations.append({"code": "sign_in_required", "count": c.pages_need_sign_in})
        if c.pages_failed:
            limitations.append({"code": "pages_failed", "count": c.pages_failed})
        if self._sitemap.unreadable:
            limitations.append({"code": "sitemap_unreadable"})
        if self._overflow:
            limitations.append({"code": "not_visited_overflow", "count": self._overflow})
        return Outcome("incomplete" if limitations else "complete", c, limitations)
