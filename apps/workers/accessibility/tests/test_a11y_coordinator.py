"""Whole discovery runs against a fake site (plan §13)."""

import asyncio
import itertools

from a11y_fakesite import ORIGIN, PUBLIC_IP, FakeSite, build, fast_settings, gz, html, text


def links(*paths: str) -> str:
    return "".join(f'<a href="{p}">{p.strip("/") or "home"}</a>' for p in paths)


async def test_a_static_site_is_found_completely_over_http() -> None:
    site = FakeSite()
    site.page("/", html(text() + links("/about", "/pricing")))
    site.page("/about", html(text() + links("/", "/team")))
    site.page("/pricing", html(text()))
    site.page("/team", html(text()))
    coordinator, store, _ = build(site)

    outcome = await coordinator.run()

    assert outcome.status == "complete" and outcome.limitations == []
    assert sorted(store.pages) == [f"{ORIGIN}{p}" for p in ("/", "/about", "/pricing", "/team")]
    assert all(p.decision.kind == "HTTP_SUFFICIENT" for p in store.pages.values())
    assert store.by_path("/").sources == ["start", "link"]  # /about links back to it
    assert store.by_path("/pricing").sources == ["link"]
    assert store.stages == ["reading_sitemap", "crawling", "finishing"]


async def test_an_spa_shell_is_listed_and_reported_not_explored() -> None:
    site = FakeSite()
    site.page(
        "/",
        '<html><head><title>App</title></head><body><div id="root"></div>'
        "<noscript>You need to enable JavaScript to run this app.</noscript></body></html>",
    )
    coordinator, store, _ = build(site)

    outcome = await coordinator.run()

    assert outcome.status == "incomplete"
    codes = {item["code"] for item in outcome.limitations}
    assert {"site_is_spa", "needs_browser"} <= codes
    page = store.by_path("/")
    assert (page.decision.kind, page.decision.reason_code, page.visit_status) == (
        "BROWSER_REQUIRED",
        "spa_shell",
        "visited",
    )


async def test_a_hybrid_site_marks_only_the_shell_pages() -> None:
    site = FakeSite()
    site.page("/", html(text() + links("/app", "/docs")))
    site.page(
        "/app",
        '<html><body><div id="app"></div><noscript>Please enable JavaScript</noscript></body></html>',
    )
    site.page("/docs", html(text()))
    coordinator, store, _ = build(site)

    outcome = await coordinator.run()

    assert store.by_path("/app").decision.reason_code == "spa_shell"
    assert store.by_path("/docs").decision.kind == "HTTP_SUFFICIENT"
    assert outcome.counters.pages_need_browser == 1
    assert "site_is_spa" not in {item["code"] for item in outcome.limitations}


async def test_sitemap_only_pages_are_found_including_an_index_and_gzip() -> None:
    site = FakeSite()
    site.page(
        "/robots.txt",
        "User-agent: *\nDisallow: /hidden\nSitemap: https://app.example.com/index.xml\n",
        content_type="text/plain",
    )
    site.page(
        "/index.xml",
        '<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<sitemap><loc>https://app.example.com/a.xml</loc></sitemap>"
        "<sitemap><loc>https://app.example.com/b.xml.gz</loc></sitemap></sitemapindex>",
        content_type="application/xml",
    )
    site.page(
        "/a.xml",
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://app.example.com/hidden</loc></url>'
        "<url><loc>https://elsewhere.test/x</loc></url></urlset>",
        content_type="application/xml",
    )
    site.pages["/b.xml.gz"] = (
        200,
        {"content-type": "application/gzip"},
        gz(
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://app.example.com/lonely</loc></url></urlset>'
        ),
    )
    site.page("/", html(text()))
    site.page("/hidden", html(text()))
    site.page("/lonely", html(text()))
    coordinator, store, _ = build(site)

    outcome = await coordinator.run()

    assert outcome.status == "complete"
    assert store.by_path("/hidden").sources == ["sitemap"]  # robots Disallow isn't applied
    assert "/lonely" in {p.removeprefix(ORIGIN) for p in store.pages}
    assert not any("elsewhere.test" in h.url for h in site.hits)


async def test_a_missing_sitemap_is_not_a_limitation_but_a_broken_one_is() -> None:
    site = FakeSite()
    site.page("/", html(text()))
    coordinator, _, _ = build(site)
    assert (await coordinator.run()).status == "complete"

    site.page("/sitemap.xml", "<urlset><url><loc>broken", content_type="application/xml")
    coordinator, _, _ = build(site)
    outcome = await coordinator.run()
    assert {"code": "sitemap_unreadable"} in outcome.limitations


async def test_a_sign_in_app_finds_public_pages_and_reports_protected_ones() -> None:
    site = FakeSite()
    site.page("/", html(text() + links("/public", "/account", "/orders")))
    site.page("/public", html(text()))
    site.redirect("/account", "/login?next=/account")
    site.redirect("/orders", "/login?next=/orders")
    site.page(
        "/login?next=%2Faccount",
        html('<form><input name="u"><input type="password"></form>', title="Sign in"),
    )
    site.page(
        "/login?next=%2Forders",
        html('<form><input name="u"><input type="password"></form>', title="Sign in"),
    )
    coordinator, store, _ = build(site, auth_method="standard_login", login_url=f"{ORIGIN}/login")

    outcome = await coordinator.run()

    assert outcome.status == "incomplete"
    assert {"code": "sign_in_required", "count": 2} in outcome.limitations
    for path in ("/account", "/orders"):
        page = store.by_path(path)
        assert page.decision.reason_code == "sign_in_required" and page.title is None
    assert store.by_path("/public").decision.kind == "HTTP_SUFFICIENT"
    assert not any("authorization" in h.url.lower() for h in site.hits)


async def test_a_redirect_to_an_unapproved_domain_is_never_followed() -> None:
    site = FakeSite()
    site.page("/", html(text() + links("/out")))
    site.redirect("/out", "https://evil.test/steal")
    coordinator, store, _ = build(site)

    outcome = await coordinator.run()

    page = store.by_path("/out")
    assert (page.decision.kind, page.decision.reason_code, page.visit_status) == (
        "FAILED",
        "blocked_redirect",
        "failed",
    )
    assert not any("evil.test" in h.url for h in site.hits)
    assert {"code": "pages_failed", "count": 1} in outcome.limitations


async def test_a_host_resolving_to_a_private_address_is_never_requested() -> None:
    site = FakeSite()
    site.page("/", html(text()))

    async def rebinding(host: str, port: int) -> list[str]:
        return ["10.0.0.7"]

    coordinator, store, _ = build(site, resolver=rebinding)
    outcome = await coordinator.run()

    assert (outcome.status, outcome.failure_reason) == ("failed", "start_blocked")
    assert site.hits == []


async def test_connections_are_pinned_to_the_checked_address() -> None:
    site = FakeSite()
    site.page("/", html(text()))
    coordinator, _, _ = build(site)
    seen: list[str] = []
    original = site.handler

    async def spy(request):  # type: ignore[no-untyped-def]
        seen.append(request.url.host)
        return await original(request)

    site.handler = spy  # type: ignore[method-assign]
    coordinator2, _, _ = build(site)
    await coordinator2.run()
    assert seen and set(seen) == {PUBLIC_IP}
    assert {h.host_header for h in site.hits} == {"app.example.com"}


async def test_sign_out_and_destructive_links_are_never_requested() -> None:
    site = FakeSite()
    site.page(
        "/",
        html(
            text() + '<a href="/logout">Sign out</a><a href="/items/9/delete">Delete</a>'
            '<a href="/x">Remove account</a><a href="/ok">Read more</a>'
        ),
    )
    site.page("/ok", html(text()))
    coordinator, store, _ = build(site)

    await coordinator.run()

    assert not any(site.requested(p) for p in ("/logout", "/items/9/delete", "/x"))
    assert f"{ORIGIN}/ok" in store.pages


async def test_concurrency_and_per_host_throttle_are_respected() -> None:
    site = FakeSite(delay=0.02)
    site.page("/", html(text() + links(*[f"/p{i}" for i in range(12)])))
    for i in range(12):
        site.page(f"/p{i}", html(text()))
    coordinator, _, _ = build(
        site, settings=fast_settings(concurrency=4, per_host=2, min_gap_seconds=0.05)
    )

    await coordinator.run()

    pages = sorted(h.at for h in site.hits if "/p" in h.url)
    assert site.peak_per_host <= 2 and site.peak <= 4
    assert min(b - a for a, b in itertools.pairwise(pages)) >= 0.045


async def test_the_page_cap_keeps_the_rest_as_not_visited() -> None:
    site = FakeSite()
    site.page("/", html(text() + links(*[f"/p{i}" for i in range(10)])))
    for i in range(10):
        site.page(f"/p{i}", html(text()))
    coordinator, store, _ = build(site, settings=fast_settings(max_pages=4, not_visited_max=3))

    outcome = await coordinator.run()

    visited = [p for p in store.pages.values() if p.visit_status == "visited"]
    not_visited = [p for p in store.pages.values() if p.visit_status == "not_visited"]
    assert (len(visited), len(not_visited)) == (4, 3)
    assert outcome.status == "incomplete"
    assert {"code": "max_pages", "count": 7} in outcome.limitations
    assert {"code": "not_visited_overflow", "count": 4} in outcome.limitations
    assert outcome.counters.not_visited == 3


async def test_the_time_limit_stops_the_run_honestly() -> None:
    site = FakeSite()
    site.page("/", html(text() + links("/a", "/b")))
    site.page("/a", html(text()))
    site.page("/b", html(text()))
    ticks = itertools.count()
    # Each clock read moves 100s on: the deadline (900s) passes after a few fetches.
    coordinator, store, _ = build(
        site,
        settings=fast_settings(max_seconds=250, concurrency=1),
        clock=lambda: next(ticks) * 100.0,
    )

    outcome = await coordinator.run()

    assert outcome.status == "incomplete"
    assert outcome.limitations[0]["code"] == "max_duration"
    assert any(p.visit_status == "not_visited" for p in store.pages.values())


async def test_url_variants_collapse_and_id_pages_are_kept_by_pattern_priority() -> None:
    site = FakeSite()
    orders = [f"/orders/{i}" for i in range(1, 21)]
    site.page("/", html(text() + links("/a?utm_source=x", "/a#top", "/a", *orders, "/zebra")))
    site.page("/a", html(text()))
    site.page("/zebra", html(text()))
    for path in orders:
        site.page(path, html(text()))
    coordinator, store, _ = build(site, settings=fast_settings(concurrency=1))

    await coordinator.run()

    assert sum(1 for url in store.pages if url.startswith(f"{ORIGIN}/a")) == 1
    order_pages = [p for p in store.pages.values() if p.url_pattern == "/orders/{id}"]
    assert len(order_pages) == 20  # nothing dropped by pattern
    requested = [
        h.url.removeprefix("app.example.com")
        for h in site.hits
        if not h.url.endswith((".txt", ".xml"))
    ]
    # /zebra (a new pattern) is read before the 6th order page.
    assert requested.index("/zebra") < requested.index("/orders/6")


async def test_cancelling_keeps_saved_pages() -> None:
    site = FakeSite(delay=0.05)
    site.page("/", html(text() + links(*[f"/p{i}" for i in range(30)])))
    for i in range(30):
        site.page(f"/p{i}", html(text()))
    coordinator, store, fetcher = build(site, settings=fast_settings(concurrency=1))

    task = asyncio.create_task(coordinator.run())
    while len(store.pages) < 3:
        await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    await fetcher.close()

    assert 3 <= len(store.pages) < 31
    assert coordinator.counters.pages_visited == len(store.pages)


async def test_an_unreachable_start_page_fails_the_run() -> None:
    site = FakeSite()
    site.page("/", "boom", status=500)
    coordinator, _, _ = build(site)

    outcome = await coordinator.run()

    assert (outcome.status, outcome.failure_reason) == ("failed", "unreachable")


def test_the_workflow_carries_the_run_id_only() -> None:
    import dataclasses

    from workflows import AccessibilityDiscoverPagesInput, AccessibilityDiscoverPagesOutput

    assert [f.name for f in dataclasses.fields(AccessibilityDiscoverPagesInput)] == ["run_id"]
    assert [f.name for f in dataclasses.fields(AccessibilityDiscoverPagesOutput)] == [
        "status",
        "pages_visited",
        "not_visited",
    ]
