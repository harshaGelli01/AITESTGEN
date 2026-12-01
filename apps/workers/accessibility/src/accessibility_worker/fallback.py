"""Where pages that plain HTTP couldn't fully explore go.

The coordinator `submit`s every BROWSER_REQUIRED / BROWSER_RECOMMENDED page
it has saved. A handler works *alongside* the HTTP crawl and reports each
result back to the coordinator (`RenderSink.on_rendered`), whose links then
go into the same HTTP frontier. `pending()` tells the coordinator whether
browser work is still outstanding; `drain()` waits for it before the run
finishes; `close()` always runs.

* `RecordOnlyFallback` — no browser: the page and its decision are already
  saved; the run reports "N pages need a browser". Used when a run needs no
  browser, and when the browser can't be used at all.
* `BrowserFallback` — renders pages with a `Renderer` (Playwright in
  `browser.py`; a fake in tests) under the browser budgets below.

Budget accounting (BrowserFallback), all inside the run's deadline:
* Page budget (`browser_max_pages`): unique URLs whose *first* render attempt
  started. A retry of the same URL doesn't take another slot.
* Time window (`browser_max_seconds`): wall-clock, opened when the first
  render starts — browser start-up and sign-in are outside it (they have
  their own caps) but inside the run's deadline.
* No attempt (first or retry) starts unless a whole worst-case attempt
  (`render_attempt_worst`) still fits in both the window and the run's
  deadline, so a render never runs past the deadline.
* Pages left when a budget runs out are reported `skipped_budget`.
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

from accessibility_worker.settings import DiscoverySettings
from accessibility_worker.strategy import BROWSER_REQUIRED, Decision
from accessibility_worker.urls import path_for_log, url_pattern

logger = logging.getLogger(__name__)

# The only values `browser_error` may hold. Anything else a renderer reports
# becomes `network_error`: a Playwright message carries full URLs (with
# query strings that can hold tokens), so it is never stored.
BROWSER_ERROR_CODES = frozenset(
    {
        "timeout",
        "network_error",
        "blocked_request",
        "blocked_redirect",
        "http_4xx",
        "http_5xx",
        "page_crashed",
        "too_large",
        "sign_in_required",
        "browser_unavailable",
        # The one code allowed on a rendered page: it rendered, but the
        # page's scripts tried to POST and were blocked.
        "post_blocked",
    }
)
_RETRYABLE = frozenset({"timeout", "network_error"})
CLOSE_TIMEOUT_SECONDS = 10


def sanitize_error(code: str | None) -> str | None:
    if code is None:
        return None
    return code if code in BROWSER_ERROR_CODES else "network_error"


@dataclass
class RenderResult:
    """What a `Renderer` returns for one attempt. `html` only when it rendered."""

    final_url: str
    html: str | None = None
    error_code: str | None = None
    landed_on_login: bool = False
    posts_blocked: int = 0
    # Safe menu clicking: URLs reached, action-like items skipped, items left.
    nav_urls: list[str] = field(default_factory=list)
    nav_actions_skipped: int = 0
    nav_unexplored: int = 0


@dataclass
class BrowserOutcome:
    """What the coordinator gets back for one submitted page."""

    url: str
    decision: Decision
    status: str  # rendered | failed | skipped_budget
    error_code: str | None = None
    final_url: str | None = None
    html: str | None = None
    landed_on_login: bool = False
    posts_blocked: int = 0
    nav_urls: list[str] = field(default_factory=list)


class Renderer(Protocol):
    async def start(self) -> None: ...

    async def render(self, url: str) -> RenderResult: ...

    async def close(self) -> None: ...


class RenderSink(Protocol):
    async def on_rendered(self, outcome: BrowserOutcome) -> None: ...

    async def on_fallback_changed(self) -> None: ...


class FallbackHandler(Protocol):
    def bind(self, sink: RenderSink, deadline: float) -> None: ...

    async def submit(self, url: str, decision: Decision) -> None: ...

    async def resubmit(self, url: str, decision: Decision) -> None: ...

    def pending(self) -> int: ...

    async def drain(self, deadline: float) -> None: ...

    async def close(self) -> None: ...

    @property
    def stats(self) -> Counter[str]: ...

    @property
    def budget_cause(self) -> str | None: ...


class RecordOnlyFallback:
    def __init__(self) -> None:
        self._stats: Counter[str] = Counter()

    def bind(self, sink: RenderSink, deadline: float) -> None:
        return None

    async def submit(self, url: str, decision: Decision) -> None:
        self._stats["recorded"] += 1

    async def resubmit(self, url: str, decision: Decision) -> None:
        return None

    def pending(self) -> int:
        return 0

    async def drain(self, deadline: float) -> None:
        return None

    async def close(self) -> None:
        return None

    @property
    def stats(self) -> Counter[str]:
        return self._stats

    @property
    def budget_cause(self) -> str | None:
        return None


class BrowserFallback:
    def __init__(
        self,
        renderer: Renderer,
        settings: DiscoverySettings,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._renderer = renderer
        self._settings = settings
        self._clock = clock
        self._sink: RenderSink | None = None
        self._deadline = float("inf")
        # (REQUIRED first, unseen pattern first, arrival order)
        self._heap: list[tuple[int, int, int, str]] = []
        self._decisions: dict[str, Decision] = {}
        self._seq = itertools.count()
        self._patterns: Counter[str] = Counter()
        self._started_urls: set[str] = set()
        self._window_end: float | None = None
        self._inflight = 0
        self._reporting = 0
        self._starting = False
        self._state = "idle"  # idle | running | unavailable | closed
        self._exhausted = False
        self._budget_cause: str | None = None
        self._cond = asyncio.Condition()
        self._workers: list[asyncio.Task[None]] = []
        self._start_task: asyncio.Task[None] | None = None
        self._stats: Counter[str] = Counter()

    # --- FallbackHandler -----------------------------------------------------

    def bind(self, sink: RenderSink, deadline: float) -> None:
        self._sink = sink
        self._deadline = deadline

    async def submit(self, url: str, decision: Decision) -> None:
        if url in self._decisions or self._state == "closed":
            return
        self._decisions[url] = decision
        if self._state == "unavailable":
            self._stats["unavailable"] += 1
            await self._report(BrowserOutcome(url, decision, "failed", "browser_unavailable"))
            return
        if self._exhausted:  # a budget already ran out: nothing more will render
            self._stats["skipped_budget"] += 1
            await self._report(BrowserOutcome(url, decision, "skipped_budget"))
            return
        rank = 0 if decision.kind == BROWSER_REQUIRED else 1
        novelty = 0 if self._patterns[url_pattern(url)] == 0 else 1
        self._patterns[url_pattern(url)] += 1
        async with self._cond:
            heapq.heappush(self._heap, (rank, novelty, next(self._seq), url))
            self._cond.notify_all()
        if self._state == "idle":
            # Launch in the background so the HTTP worker that submitted this
            # page isn't held up by the browser starting.
            self._state = "running"
            self._starting = True
            self._start_task = asyncio.create_task(self._start())

    async def resubmit(self, url: str, decision: Decision) -> None:
        """Render a page once more (after signing in again). Its first
        attempt already holds a page slot, so this doesn't take another."""
        self._decisions.pop(url, None)
        await self.submit(url, decision)

    def pending(self) -> int:
        return len(self._heap) + self._inflight + self._reporting + (1 if self._starting else 0)

    async def drain(self, deadline: float) -> None:
        """Wait for queued and in-flight renders. They stop starting new
        attempts on their own budgets; the extra margin only guards against a
        renderer that ignores its own timeouts."""
        if self._state != "running":
            return
        limit = max(0.0, deadline - self._clock()) + self._settings.render_attempt_worst + 5
        try:
            async with asyncio.timeout(limit):
                async with self._cond:
                    await self._cond.wait_for(lambda: self.pending() == 0)
        except TimeoutError:
            logger.warning("browser work outlived its budget; stopping it")
            await self._stop_workers()
            await self._skip_queued("time")

    async def close(self) -> None:
        if self._state == "closed":
            return
        self._state = "closed"
        await self._stop_workers()
        with contextlib.suppress(Exception):
            async with asyncio.timeout(CLOSE_TIMEOUT_SECONDS):
                await asyncio.shield(self._renderer.close())

    @property
    def stats(self) -> Counter[str]:
        return self._stats

    @property
    def budget_cause(self) -> str | None:
        return self._budget_cause

    # --- internals -----------------------------------------------------------

    async def _start(self) -> None:
        try:
            await self._renderer.start()
        except Exception:
            logger.warning("browser could not start; pages needing it stay listed")
            self._state = "unavailable"
            # `_starting` stays set until every queued page is reported, so
            # the coordinator can't finish while those saves are in flight.
            async with self._cond:
                queued = self._take_all()
            for url in queued:
                self._stats["unavailable"] += 1
                await self._report(
                    BrowserOutcome(url, self._decisions[url], "failed", "browser_unavailable")
                )
            async with self._cond:
                self._starting = False
                self._cond.notify_all()
            await self._changed()
            return
        if self._state == "closed":
            return
        self._workers = [
            asyncio.create_task(self._work())
            for _ in range(max(1, self._settings.browser_concurrency))
        ]
        self._starting = False
        logger.info("browser started")
        async with self._cond:
            self._cond.notify_all()

    def _take_all(self) -> list[str]:
        urls = [item[3] for item in sorted(self._heap)]
        self._heap.clear()
        return urls

    def _fits(self) -> str | None:
        """None when one more attempt may start; otherwise which budget ran out."""
        now = self._clock()
        worst = self._settings.render_attempt_worst
        if now + worst > self._deadline:
            return "time"
        if self._window_end is not None and now + worst > self._window_end:
            return "time"
        return None

    async def _work(self) -> None:
        while True:
            async with self._cond:
                await self._cond.wait_for(lambda: bool(self._heap) or self._exhausted)
                if not self._heap:
                    return
                _, _, _, url = heapq.heappop(self._heap)
                cause = self._fits()
                if cause is None and url not in self._started_urls:
                    if len(self._started_urls) >= self._settings.browser_max_pages:
                        cause = "pages"
                if cause is not None:
                    heapq.heappush(self._heap, (0, 0, -1, url))
                    self._exhausted = True
                    self._cond.notify_all()
                    break
                self._started_urls.add(url)
                if self._window_end is None:
                    self._window_end = self._clock() + self._settings.browser_max_seconds
                self._inflight += 1
            try:
                outcome = await self._render_with_retry(url)
                await self._report(outcome)
            finally:
                async with self._cond:
                    self._inflight -= 1
                    self._cond.notify_all()
                await self._changed()
        await self._skip_queued(cause)

    async def _render_with_retry(self, url: str) -> BrowserOutcome:
        decision = self._decisions[url]
        result = await self._attempt(url)
        if result.error_code in _RETRYABLE and self._fits() is None:
            logger.info("browser retry %s (%s)", path_for_log(url), result.error_code)
            result = await self._attempt(url)
        if result.error_code is not None:
            self._stats["failed"] += 1
            return BrowserOutcome(
                url,
                decision,
                "failed",
                sanitize_error(result.error_code),
                final_url=result.final_url,
                landed_on_login=result.landed_on_login,
            )
        self._stats["rendered"] += 1
        if result.posts_blocked:
            self._stats["post_blocked"] += 1
        self._stats["nav_actions_skipped"] += result.nav_actions_skipped
        self._stats["nav_unexplored"] += result.nav_unexplored
        return BrowserOutcome(
            url,
            decision,
            "rendered",
            "post_blocked" if result.posts_blocked else None,
            final_url=result.final_url,
            html=result.html,
            posts_blocked=result.posts_blocked,
            nav_urls=list(result.nav_urls),
        )

    async def _attempt(self, url: str) -> RenderResult:
        try:
            return await self._renderer.render(url)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the message may hold a URL: log the type only
            logger.info("browser render error %s (%s)", path_for_log(url), type(exc).__name__)
            return RenderResult(final_url=url, error_code="network_error")

    async def _skip_queued(self, cause: str | None) -> None:
        async with self._cond:
            skipped = self._take_all()
            self._exhausted = True
            self._reporting += 1  # counted in pending() until the saves are done
        try:
            if skipped:
                self._budget_cause = self._budget_cause or cause or "time"
            for url in skipped:
                self._stats["skipped_budget"] += 1
                await self._report(BrowserOutcome(url, self._decisions[url], "skipped_budget"))
        finally:
            async with self._cond:
                self._reporting -= 1
                self._cond.notify_all()
            await self._changed()

    async def _stop_workers(self) -> None:
        if self._start_task is not None and not self._start_task.done():
            self._start_task.cancel()
            with contextlib.suppress(BaseException):
                await self._start_task
        self._starting = False
        for task in self._workers:
            task.cancel()
        for task in self._workers:
            with contextlib.suppress(BaseException):
                await task
        self._workers = []
        self._inflight = 0

    async def _report(self, outcome: BrowserOutcome) -> None:
        if self._sink is not None:
            await self._sink.on_rendered(outcome)

    async def _changed(self) -> None:
        if self._sink is not None:
            await self._sink.on_fallback_changed()
