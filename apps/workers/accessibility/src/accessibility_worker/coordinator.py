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
* Pages HTTP couldn't fully explore go to the `FallbackHandler`, which works
  alongside the HTTP workers. Its results come back through `on_rendered`:
  merged into the same page row, and their links go into this same frontier
  (same filters, same priority). HTTP workers only finish when the frontier
  is empty, nothing is in flight *and* the fallback has nothing pending.
* Finish order: HTTP workers end → the fallback drains (links it finds after
  HTTP stopped become `not_visited`) → not-visited rows saved → outcome.

Persistence and the browser fallback are injected (`Store`,
`FallbackHandler`) so the whole run is testable without a database.

Menus that only work when clicked are explored by the browser's safe
navigation clicking (`nav_explorer.py`) on the pages it opens; the URLs they
lead to come back here with the source "menu".
"""

import asyncio
import contextlib
import heapq
import itertools
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from domain.accessibility_urls import hash_route

from accessibility_worker.fallback import BrowserOutcome, FallbackHandler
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
    pages_rendered: int = 0


@dataclass
class BrowserResult:
    """One browser result for a saved page. `error` is an allow-listed code
    (`fallback.BROWSER_ERROR_CODES`), never a message."""

    status: str  # rendered | failed | skipped_budget
    error: str | None = None
    title: str | None = None


@dataclass
class Outcome:
    status: str  # complete | incomplete | failed
    counters: Counters
    limitations: list[dict] = field(default_factory=list)
    failure_reason: str | None = None
    sign_in_status: str | None = None


class SignInState(Protocol):
    """The run's sign-in (`signin.SignInSession`; a fake in tests)."""

    status: str | None
    reason: str | None
    expired: bool
    generation: int

    @property
    def active(self) -> bool: ...

    @property
    def browser_may_be_signed_in(self) -> bool: ...

    async def start(self) -> None: ...

    async def on_http_login_redirect(self, url: str, generation: int) -> str: ...

    async def re_sign_in(self, generation: int) -> bool: ...


class Store(Protocol):
    async def save_page(self, record: PageRecord) -> None: ...

    async def add_source(self, url: str, source: str) -> None: ...

    async def save_browser_result(self, url: str, result: BrowserResult) -> None: ...

    async def save_progress(self, stage: str, counters: Counters) -> None: ...


def _without_query(url: str) -> str:
    """The page a URL points at, ignoring its query: scheme, host, path and
    — in a hash-routed app — the route (`/#/Login` isn't `/`)."""
    parts = urlsplit(url)
    page = f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/') or '/'}"
    route = hash_route(parts.fragment).partition("?")[0]
    return f"{page}#{route}" if route else page


class LoginPage:
    """The application's login page, as one shared rule for HTTP, the browser
    and sign-in: a URL matches when it's that page (query ignored). Set from
    the configured login URL; when none is configured it's learned from sign-in
    (the page the form was submitted from), so "sent to the login page" can be
    recognised either way."""

    def __init__(self, login_url: str | None, start_url: str) -> None:
        self._key = _without_query(urljoin(start_url, login_url)) if login_url else None

    def __call__(self, url: str) -> bool:
        return self._key is not None and _without_query(url) == self._key

    @property
    def known(self) -> bool:
        return self._key is not None

    def learn(self, url: str) -> None:
        if self._key is None:
            self._key = _without_query(url)


def login_matcher(login_url: str | None, start_url: str) -> LoginPage:
    return LoginPage(login_url, start_url)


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
        session: SignInState | None = None,
        login_page: LoginPage | None = None,
    ) -> None:
        self.session = session
        self._retried: set[str] = set()
        self._render_retried: set[str] = set()
        self.start_url = normalize(start_url) or start_url
        self.login = login_page or LoginPage(login_url, self.start_url)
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
        # Pages behind sign-in only go to the browser when its session is
        # signed in (Release 2 sign-in sets this); a signed-out browser would
        # just land on the login page and spend the budget.
        self.browser_signed_in = False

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
        self.fallback.bind(self, self._deadline)
        try:
            self.guard.check_url(self.start_url)
        except Blocked:
            return Outcome("failed", self.counters, failure_reason="start_blocked")

        if self.session is not None:
            # Inside the run's deadline; its own cap is in SignInSession.
            await self.store.save_progress("signing_in", self.counters)
            await self.session.start()
            self.browser_signed_in = self.session.browser_may_be_signed_in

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
        # Browser work finishes first, so links it finds after HTTP stopped
        # are kept as not-visited rather than lost.
        await self.fallback.drain(self._deadline)
        await self._save_not_visited()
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
                    if self._inflight == 0 and (
                        self.fallback.pending() == 0 or self.clock() >= self._deadline
                    ):
                        # Nothing left for HTTP. Browser work past the deadline
                        # is cut off by its own budget in drain().
                        self._changed.notify_all()
                        return
                    # Woken by HTTP visits and browser results; the timeout only
                    # re-checks the deadline in case nothing else wakes us.
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(1.0):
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
        generation = self.session.generation if self.session is not None else 0
        result = await self.fetcher.fetch(url)
        # Sent to the sign-in page: the page is this URL (behind sign-in), not
        # the login page — each protected page keeps its own row.
        to_login = bool(result.redirects) and self.login(result.final_url) and not self.login(url)
        if to_login and self.session is not None and self.session.active:
            action = await self.session.on_http_login_redirect(url, generation)
            if action == "retry" and url not in self._retried:
                # Signed in again: fetch this page once more.
                self._retried.add(url)
                self._done.discard(url)
                self._pattern_seen[url_pattern(url)] -= 1
                self._reserved -= 1
                self._requeue(url)
                return
            self.browser_signed_in = self.session.browser_may_be_signed_in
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
        await self._queue_links(links)
        await self.store.save_progress("crawling", self.counters)

    async def _queue_links(self, links: list[tuple[str, str]]) -> None:
        for link_url, source in links:
            # True when the link points at a page already saved: record the new source.
            if self._enqueue(link_url, source):
                await self.store.add_source(link_url, source)

    def _menu_links(self, urls: list[str], page_url: str) -> list[tuple[str, str]]:
        """Where clicked menu items led: same filters as links."""
        found: list[tuple[str, str]] = []
        for raw in urls:
            target = normalize(raw)
            if target is None or target == page_url or not self._allowed(target):
                continue
            if is_destructive("", target):
                continue
            found.append((target, "menu"))
        return found

    def _links_of(self, signals: PageSignals, base: str, page_url: str) -> list[tuple[str, str]]:
        """Links worth queueing: same origin, approved, not sign-out/destructive."""
        links: list[tuple[str, str]] = []
        for link in signals.links:
            target = normalize(link.href, base)
            if target is None or target == page_url or not self._allowed(target):
                continue
            if is_destructive(link.text, target):
                logger.info("skipped sign-out/destructive link %s", path_for_log(target))
                continue
            links.append((target, "link"))
        return links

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
        site = SiteContext(
            len(self._sitemap.urls),
            self.counters.pages_visited,
            self.auth_method,
            signed_in=self.session is not None and self.session.active,
        )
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
            links = self._links_of(signals, base, page_url)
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
        needs_browser = decision is not None and decision.kind in (
            BROWSER_REQUIRED,
            BROWSER_RECOMMENDED,
        )
        if needs_browser and decision is not None:
            if decision.reason_code == "sign_in_required":
                self.counters.pages_need_sign_in += 1
            else:
                self.counters.pages_need_browser += 1
        logger.info(
            "page %s -> %s/%s",
            path_for_log(record.url),
            decision.kind if decision else "-",
            decision.reason_code if decision else "-",
        )
        # Saved before it goes to the browser, so a browser result always
        # has a row to merge into.
        await self.store.save_page(record)
        if needs_browser and decision is not None:
            if decision.reason_code != "sign_in_required" or self.browser_signed_in:
                await self.fallback.submit(record.url, decision)

    # --- browser results (RenderSink) --------------------------------------------

    async def on_rendered(self, outcome: BrowserOutcome) -> None:
        sign_in_page = outcome.decision.reason_code == "sign_in_required"
        session = self.session
        if (
            outcome.landed_on_login
            and session is not None
            and session.active
            and outcome.url not in self._render_retried
        ):
            # The browser's session ran out: sign in again (at most once per
            # run) and render this page once more.
            self._render_retried.add(outcome.url)
            if await session.re_sign_in(session.generation):
                await self.fallback.resubmit(outcome.url, outcome.decision)
                return
            self.browser_signed_in = session.browser_may_be_signed_in
        if outcome.status != "rendered" or outcome.html is None:
            await self.store.save_browser_result(
                outcome.url, BrowserResult(outcome.status, outcome.error_code)
            )
            return
        base_url = outcome.final_url or outcome.url
        signals, base = extract(outcome.html, base_url=base_url)
        links = self._links_of(signals, base, outcome.url)
        links += self._menu_links(outcome.nav_urls, outcome.url)
        self.counters.pages_rendered += 1
        # The page is now explored: it no longer counts as needing a browser.
        if sign_in_page:
            self.counters.pages_need_sign_in = max(0, self.counters.pages_need_sign_in - 1)
        else:
            self.counters.pages_need_browser = max(0, self.counters.pages_need_browser - 1)
        await self.store.save_browser_result(
            outcome.url, BrowserResult("rendered", outcome.error_code, signals.title)
        )
        logger.info("rendered %s: %d links", path_for_log(outcome.url), len(links))
        async with self._changed:
            # Into the same frontier as HTTP links (same filters, same
            # priority); the DB work happens after the lock is released.
            known = [(u, s) for u, s in links if self._enqueue(u, s)]
            self._changed.notify_all()
        for link_url, source in known:
            await self.store.add_source(link_url, source)
        await self.store.save_progress("crawling", self.counters)

    async def on_fallback_changed(self) -> None:
        async with self._changed:
            self._changed.notify_all()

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
        stats = self.fallback.stats
        skipped, failed_renders = stats["skipped_budget"], stats["failed"]
        unavailable, post_blocked = stats["unavailable"], stats["post_blocked"]
        # Pages the browser explored aren't a gap any more. `site_is_spa` only
        # stands while the browser couldn't explore the site's shell pages.
        if self._site_is_spa and c.pages_rendered == 0:
            limitations.append({"code": "site_is_spa"})
        if skipped:
            limitations.append(
                {"code": "browser_budget", "count": skipped, "cause": self.fallback.budget_cause}
            )
        if failed_renders:
            limitations.append({"code": "browser_failed", "count": failed_renders})
        if unavailable:
            limitations.append({"code": "browser_unavailable", "count": unavailable})
        if post_blocked:
            limitations.append({"code": "browser_post_blocked", "count": post_blocked})
        if stats["nav_actions_skipped"]:
            limitations.append(
                {"code": "nav_actions_skipped", "count": stats["nav_actions_skipped"]}
            )
        if stats["nav_unexplored"]:
            limitations.append({"code": "nav_unexplored", "count": stats["nav_unexplored"]})
        # What still needs a browser and isn't already explained above.
        still_needs = c.pages_need_browser - skipped - failed_renders - unavailable
        if still_needs > 0:
            limitations.append({"code": "needs_browser", "count": still_needs})
        session = self.session
        if session is not None and session.status == "failed":
            limitations.append({"code": "sign_in_failed", "reason": session.reason})
        if session is not None and session.expired:
            limitations.append({"code": "session_expired", "count": c.pages_need_sign_in})
        elif session is not None and session.status == "uncertain" and c.pages_need_sign_in:
            limitations.append({"code": "sign_in_uncertain", "count": c.pages_need_sign_in})
        elif c.pages_need_sign_in:
            limitations.append({"code": "sign_in_required", "count": c.pages_need_sign_in})
        if c.pages_failed:
            limitations.append({"code": "pages_failed", "count": c.pages_failed})
        if self._sitemap.unreadable:
            limitations.append({"code": "sitemap_unreadable"})
        if self._overflow:
            limitations.append({"code": "not_visited_overflow", "count": self._overflow})
        sign_in_status = session.status if session is not None else None
        status = "incomplete" if limitations else "complete"
        return Outcome(status, c, limitations, sign_in_status=sign_in_status)
