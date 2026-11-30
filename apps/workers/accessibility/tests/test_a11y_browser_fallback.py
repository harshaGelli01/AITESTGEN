"""Browser fallback alongside the HTTP crawl, with a fake renderer (no
Chromium): queueing, budgets, retries, failures, cancellation, and results
merged back into the HTTP frontier."""

import asyncio
import logging
from collections.abc import Callable

import pytest
from a11y_fakesite import ORIGIN, FakeSite, build, fast_settings, html, text
from accessibility_worker.fallback import BrowserFallback, BrowserOutcome, RenderResult
from accessibility_worker.strategy import BROWSER_RECOMMENDED, BROWSER_REQUIRED, Decision


def shell(title: str = "App") -> str:
    return (
        f'<html><head><title>{title}</title></head><body><div id="root"></div>'
        "<noscript>You need to enable JavaScript to run this app.</noscript></body></html>"
    )


def rendered(*paths: str, title: str = "Rendered") -> str:
    return html(text() + "".join(f'<a href="{p}">{p}</a>' for p in paths), title=title)


class FakeRenderer:
    def __init__(
        self,
        pages: dict[str, RenderResult | list[RenderResult]] | None = None,
        *,
        delay: float = 0.0,
        fail_start: bool = False,
        on_render: Callable[[str], None] | None = None,
    ) -> None:
        self.pages = pages or {}
        self.delay = delay
        self.fail_start = fail_start
        self.on_render = on_render
        self.calls: list[str] = []
        self.started = False
        self.closed = False
        self.inflight = 0
        self.peak = 0

    async def start(self) -> None:
        if self.fail_start:
            raise RuntimeError("Executable doesn't exist")
        self.started = True

    async def render(self, url: str) -> RenderResult:
        self.calls.append(url)
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            if self.on_render:
                self.on_render(url)
            if self.delay:
                await asyncio.sleep(self.delay)
            result = self.pages.get(url, RenderResult(final_url=url, html=rendered()))
            if isinstance(result, list):
                return result.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        finally:
            self.inflight -= 1

    async def close(self) -> None:
        self.closed = True


def url(path: str) -> str:
    return f"{ORIGIN}{path}"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_rendered_links_go_to_the_http_frontier_and_are_visited() -> None:
    site = FakeSite()
    site.page("/", shell())
    site.page("/about", html(text()))
    site.page("/pricing", html(text()))
    renderer = FakeRenderer(
        {url("/"): RenderResult(final_url=url("/"), html=rendered("/about", "/pricing"))},
        delay=0.05,  # HTTP must wait for the browser, not finish first
    )
    settings = fast_settings()
    coordinator, store, _ = build(
        site, settings=settings, fallback=BrowserFallback(renderer, settings)
    )

    outcome = await coordinator.run()

    assert renderer.calls == [url("/")]
    assert site.requested("/about") and site.requested("/pricing")
    assert store.browser[url("/")].status == "rendered"
    assert store.browser[url("/")].title == "Rendered"
    assert store.by_path("/about").sources == ["link"]
    assert coordinator.counters.pages_rendered == 1
    assert coordinator.counters.pages_need_browser == 0
    # Explored by the browser: no "needs a browser" / "site is an SPA" gap.
    assert outcome.status == "complete", outcome.limitations


async def test_a_link_seen_by_http_and_the_browser_is_one_page() -> None:
    site = FakeSite()
    site.page("/", html(text() + '<a href="/app">app</a><a href="/docs">docs</a>'))
    site.page("/app", shell())
    site.page("/docs", html(text()))
    renderer = FakeRenderer(
        {url("/app"): RenderResult(final_url=url("/app"), html=rendered("/docs", "/docs#x"))}
    )
    coordinator, store, _ = build(site, fallback=BrowserFallback(renderer, fast_settings()))

    await coordinator.run()

    assert sorted(store.pages) == [url("/"), url("/app"), url("/docs")]
    assert sum(1 for h in site.hits if h.url.endswith("/docs")) == 1


async def test_required_pages_render_before_recommended_ones() -> None:
    settings = fast_settings(browser_concurrency=1)
    gate = asyncio.Event()
    renderer = FakeRenderer()
    original_start = renderer.start

    async def slow_start() -> None:
        await gate.wait()
        await original_start()

    renderer.start = slow_start  # type: ignore[method-assign]
    outcomes: list[BrowserOutcome] = []

    class Sink:
        async def on_rendered(self, outcome: BrowserOutcome) -> None:
            outcomes.append(outcome)

        async def on_fallback_changed(self) -> None:
            return None

    fallback = BrowserFallback(renderer, settings)
    fallback.bind(Sink(), deadline=float("inf"))
    rec = Decision(BROWSER_RECOMMENDED, "nav_needs_js", "")
    req = Decision(BROWSER_REQUIRED, "spa_shell", "")
    await fallback.submit(url("/a"), rec)
    await fallback.submit(url("/b"), rec)
    await fallback.submit(url("/c"), req)
    gate.set()
    await fallback.drain(float("inf"))
    await fallback.close()

    assert renderer.calls == [url("/c"), url("/a"), url("/b")]
    assert renderer.closed


async def test_the_page_budget_skips_the_rest_and_says_why() -> None:
    site = FakeSite()
    site.page("/", html(text() + "".join(f'<a href="/s{i}">s</a>' for i in range(4))))
    for i in range(4):
        site.page(f"/s{i}", shell())
    renderer = FakeRenderer()
    settings = fast_settings(browser_max_pages=2)
    coordinator, store, _ = build(
        site, settings=settings, fallback=BrowserFallback(renderer, settings)
    )

    outcome = await coordinator.run()

    assert len(renderer.calls) == 2
    statuses = sorted(store.browser[url(f"/s{i}")].status for i in range(4))
    assert statuses == ["rendered", "rendered", "skipped_budget", "skipped_budget"]
    budget = next(item for item in outcome.limitations if item["code"] == "browser_budget")
    assert budget == {"code": "browser_budget", "count": 2, "cause": "pages"}
    # Not reported twice: the skipped pages aren't also "needs a browser".
    assert "needs_browser" not in {item["code"] for item in outcome.limitations}


async def test_the_browser_time_window_stops_new_renders() -> None:
    clock = Clock()
    site = FakeSite()
    site.page("/", html(text() + "".join(f'<a href="/s{i}">s</a>' for i in range(4))))
    for i in range(4):
        site.page(f"/s{i}", shell())

    def advance(_: str) -> None:
        clock.now += 30  # each render takes 30 s of the 60 s window

    renderer = FakeRenderer(on_render=advance)
    settings = fast_settings(browser_max_seconds=60, browser_concurrency=1, nav_explore_seconds=0)
    coordinator, store, _ = build(
        site,
        settings=settings,
        fallback=BrowserFallback(renderer, settings, clock=clock),
        clock=clock,
    )

    outcome = await coordinator.run()

    # Window opens at the first render (t=0, ends at 60). Each attempt needs
    # 25 s: starts at 0 and 30 fit, at 60 it doesn't.
    assert len(renderer.calls) == 2
    budget = next(item for item in outcome.limitations if item["code"] == "browser_budget")
    assert (budget["count"], budget["cause"]) == (2, "time")


async def test_no_render_starts_unless_it_fits_before_the_run_deadline() -> None:
    clock = Clock()
    site = FakeSite()
    site.page("/", html(text() + "".join(f'<a href="/s{i}">s</a>' for i in range(4))))
    for i in range(4):
        site.page(f"/s{i}", shell())

    def advance(_: str) -> None:
        clock.now += 10

    renderer = FakeRenderer(on_render=advance)
    # Run deadline at t=40; one attempt needs 25 s, so attempts may start at
    # t=0 and t=10 (ending by 35) but not at t=20.
    settings = fast_settings(max_seconds=40, browser_concurrency=1, nav_explore_seconds=0)
    coordinator, _, _ = build(
        site,
        settings=settings,
        fallback=BrowserFallback(renderer, settings, clock=clock),
        clock=clock,
    )

    outcome = await coordinator.run()

    assert len(renderer.calls) == 2
    assert clock.now <= 40
    assert any(item["code"] == "browser_budget" for item in outcome.limitations)


async def test_a_retry_does_not_take_another_page_slot() -> None:
    site = FakeSite()
    site.page("/", html(text() + '<a href="/a">a</a><a href="/b">b</a>'))
    site.page("/a", shell())
    site.page("/b", shell())
    timeout = RenderResult(final_url=url("/a"), error_code="timeout")
    renderer = FakeRenderer({url("/a"): [timeout, timeout]})
    settings = fast_settings(browser_max_pages=2, browser_concurrency=1)
    coordinator, store, _ = build(
        site, settings=settings, fallback=BrowserFallback(renderer, settings)
    )

    outcome = await coordinator.run()

    assert renderer.calls.count(url("/a")) == 2  # first attempt + one retry
    assert url("/b") in renderer.calls  # the retry didn't use /b's slot
    assert store.browser[url("/a")].status == "failed"
    assert store.browser[url("/a")].error == "timeout"
    assert store.browser[url("/b")].status == "rendered"
    assert {"code": "browser_failed", "count": 1} in outcome.limitations


async def test_a_timeout_then_success_is_rendered() -> None:
    site = FakeSite()
    site.page("/", shell())
    renderer = FakeRenderer(
        {
            url("/"): [
                RenderResult(final_url=url("/"), error_code="timeout"),
                RenderResult(final_url=url("/"), html=rendered()),
            ]
        }
    )
    coordinator, store, _ = build(site, fallback=BrowserFallback(renderer, fast_settings()))

    await coordinator.run()

    assert store.browser[url("/")].status == "rendered"


async def test_a_browser_that_cannot_start_leaves_the_run_finishing() -> None:
    site = FakeSite()
    site.page("/", shell())
    renderer = FakeRenderer(fail_start=True)
    coordinator, store, _ = build(site, fallback=BrowserFallback(renderer, fast_settings()))

    outcome = await coordinator.run()

    assert outcome.status == "incomplete"
    assert {"code": "browser_unavailable", "count": 1} in outcome.limitations
    assert store.browser[url("/")].status == "failed"
    assert store.browser[url("/")].error == "browser_unavailable"


async def test_browser_errors_are_stored_as_codes_only(caplog: pytest.LogCaptureFixture) -> None:
    secret = "token=s3cr3t-value"
    site = FakeSite()
    site.page("/", html(text() + '<a href="/a">a</a><a href="/b">b</a>'))
    site.page("/a", shell())
    site.page("/b", shell())
    renderer = FakeRenderer(
        {
            url("/a"): RenderResult(
                final_url=url("/a"), error_code=f"net::ERR_FAILED at {ORIGIN}/a?{secret}"
            ),
            url("/b"): RuntimeError(f"Timeout 20000ms exceeded navigating to {ORIGIN}/b?{secret}"),  # type: ignore[dict-item]
        }
    )
    coordinator, store, _ = build(site, fallback=BrowserFallback(renderer, fast_settings()))

    with caplog.at_level(logging.DEBUG):
        await coordinator.run()

    assert store.browser[url("/a")].error == "network_error"
    assert store.browser[url("/b")].error == "network_error"
    assert "s3cr3t" not in caplog.text


async def test_cancelling_the_run_closes_the_browser() -> None:
    site = FakeSite()
    site.page("/", shell())
    renderer = FakeRenderer(delay=30)
    fallback = BrowserFallback(renderer, fast_settings())
    coordinator, _, _ = build(site, fallback=fallback)

    task = asyncio.create_task(coordinator.run())
    for _ in range(200):
        if renderer.calls:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await fallback.close()  # what the activity does in its `finally`

    assert renderer.closed
    assert fallback.pending() == 0


async def test_sign_in_pages_wait_for_a_signed_in_browser() -> None:
    site = FakeSite()
    site.page("/", html(text() + '<a href="/account">account</a>'))
    site.redirect("/account", "/login")
    site.page("/login", html('<form><input type="password"></form>'))

    renderer = FakeRenderer()
    coordinator, store, _ = build(
        site,
        auth_method="standard_login",
        login_url=f"{ORIGIN}/login",
        fallback=BrowserFallback(renderer, fast_settings()),
    )
    await coordinator.run()
    assert renderer.calls == []  # a signed-out browser would only see the login page
    assert url("/account") not in store.browser

    renderer = FakeRenderer(
        {
            url("/account"): RenderResult(
                final_url=f"{ORIGIN}/login", error_code="sign_in_required", landed_on_login=True
            )
        }
    )
    coordinator, store, _ = build(
        site,
        auth_method="standard_login",
        login_url=f"{ORIGIN}/login",
        fallback=BrowserFallback(renderer, fast_settings()),
    )
    coordinator.browser_signed_in = True
    outcome = await coordinator.run()
    assert renderer.calls == [url("/account")]
    assert store.browser[url("/account")].error == "sign_in_required"
    assert coordinator.counters.pages_need_sign_in == 1
    assert any(item["code"] == "sign_in_required" for item in outcome.limitations)


async def test_links_found_by_the_browser_after_http_stopped_are_kept() -> None:
    site = FakeSite()
    site.page("/", shell())
    renderer = FakeRenderer(
        {url("/"): RenderResult(final_url=url("/"), html=rendered("/x", "/y"))}, delay=0.05
    )
    settings = fast_settings(max_pages=1)
    coordinator, store, _ = build(
        site, settings=settings, fallback=BrowserFallback(renderer, settings)
    )

    outcome = await coordinator.run()

    assert store.by_path("/x").visit_status == "not_visited"
    assert store.by_path("/y").visit_status == "not_visited"
    assert {"code": "max_pages", "count": 2} in outcome.limitations


async def test_blocked_posts_are_reported_on_a_rendered_page() -> None:
    site = FakeSite()
    site.page("/", shell())
    renderer = FakeRenderer(
        {url("/"): RenderResult(final_url=url("/"), html=rendered(), posts_blocked=3)}
    )
    coordinator, store, _ = build(site, fallback=BrowserFallback(renderer, fast_settings()))

    outcome = await coordinator.run()

    assert store.browser[url("/")].status == "rendered"
    assert store.browser[url("/")].error == "post_blocked"
    assert {"code": "browser_post_blocked", "count": 1} in outcome.limitations


async def test_browser_concurrency_is_bounded() -> None:
    site = FakeSite()
    site.page("/", html(text() + "".join(f'<a href="/s{i}">s</a>' for i in range(6))))
    for i in range(6):
        site.page(f"/s{i}", shell())
    renderer = FakeRenderer(delay=0.05)
    coordinator, _, _ = build(
        site, fallback=BrowserFallback(renderer, fast_settings(browser_concurrency=2))
    )

    await coordinator.run()

    assert len(renderer.calls) == 6
    assert renderer.peak == 2


async def test_pages_reached_through_menus_join_the_crawl_and_gaps_are_reported() -> None:
    site = FakeSite()
    site.page("/", shell())
    site.page("/orders", html(text()))
    renderer = FakeRenderer(
        {
            url("/"): RenderResult(
                final_url=url("/#/Dashboard"),
                html=rendered(),
                nav_urls=[url("/#/Jobs"), url("/orders"), "https://elsewhere.test/x", url("/logout")],
                nav_actions_skipped=2,
                nav_unexplored=3,
            )
        }
    )
    settings = fast_settings()
    coordinator, store, _ = build(site, settings=settings, fallback=BrowserFallback(renderer, settings))

    outcome = await coordinator.run()

    assert store.by_path("/orders").sources == ["menu"]
    assert store.by_path("/orders").visit_status == "visited"
    assert url("/#/Jobs") in store.pages and store.pages[url("/#/Jobs")].sources == ["menu"]
    assert "https://elsewhere.test/x" not in store.pages  # same filters as links
    assert url("/logout") not in store.pages
    assert {"code": "nav_actions_skipped", "count": 2} in outcome.limitations
    assert {"code": "nav_unexplored", "count": 3} in outcome.limitations
