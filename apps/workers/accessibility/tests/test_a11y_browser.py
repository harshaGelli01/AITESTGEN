"""Real headless Chromium against the guarded browser (release gate 1).

No network: hostnames are under `.test` (they don't resolve anywhere), a fake
resolver answers for them, and the egress proxy's connector sends every
allowed connection to one local test server — so the only way a request can
reach that server is through the proxy, and the server's log is the ground
truth of what actually left the browser. A request the policy or the proxy
refused never shows up there.

A skipped test here counts as a failure of the release gate, so a missing
Chromium fails loudly instead of skipping.
"""

import asyncio
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from accessibility_worker.browser import GuardedBrowser, PlaywrightRenderer
from accessibility_worker.net_guard import NetGuard
from accessibility_worker.settings import DiscoverySettings

PUBLIC_IP = "93.184.216.34"
APP = "http://app.a11y.test"
ANSWERS = {
    "app.a11y.test": [PUBLIC_IP],
    "idp.a11y.test": [PUBLIC_IP],
    "other.test": [PUBLIC_IP],  # public, but not an approved domain
    "private.a11y.test": ["10.0.0.9"],
    "meta.a11y.test": ["169.254.169.254"],
}


async def resolver(host: str, port: int) -> list[str]:
    return ANSWERS.get(host, [])


def page(body: str, head: str = "") -> bytes:
    return f"<html><head><title>T</title>{head}</head><body>{body}</body></html>".encode()


SCRIPT = "<script>{}</script>"
PAGES: dict[str, tuple[str, bytes]] = {
    "app.a11y.test/": (
        "text/html",
        page(
            '<div id="root"></div>'
            + SCRIPT.format(
                "document.getElementById('root').innerHTML ="
                " '<a href=\"/rendered-link\">Rendered</a>';"
            )
        ),
    ),
    "app.a11y.test/post": (
        "text/html",
        page(
            SCRIPT.format(
                "fetch('/api-get');"
                "fetch('/api', {method: 'POST', body: 'x'});"
                "fetch('/api', {method: 'DELETE'});"
                "fetch('/api', {method: 'PUT', body: 'x'});"
                "fetch('/api', {method: 'PATCH', body: 'x'});"
                "navigator.sendBeacon('/beacon', 'x');"
                "fetch('http://other.test/api', {method: 'POST', body: 'x'});"
            )
        ),
    ),
    "app.a11y.test/form": (
        "text/html",
        page(
            '<form method="post" action="/submit"><input name="a" value="1"></form>'
            + SCRIPT.format("document.forms[0].submit();")
        ),
    ),
    "app.a11y.test/cross": (
        "text/html",
        page(
            '<img src="http://other.test/img.png"><iframe src="http://other.test/frame"></iframe>'
        ),
    ),
    "app.a11y.test/private": (
        "text/html",
        page(
            '<img src="http://private.a11y.test/x.png">'
            '<img src="http://meta.a11y.test/latest/meta-data/">'
            '<img src="http://127.0.0.1:{LOCAL_PORT}/loopback.png">'
            '<link rel="preconnect" href="http://private.a11y.test">'
        ),
    ),
    "app.a11y.test/sw": (
        "text/html",
        page(
            '<p id="r">-</p>'
            + SCRIPT.format(
                "const r = document.getElementById('r');"
                "if (!('serviceWorker' in navigator)) { r.textContent = 'blocked'; }"
                "else navigator.serviceWorker.register('/sw.js')"
                ".then(() => r.textContent = 'registered', () => r.textContent = 'blocked');"
            )
        ),
    ),
    "app.a11y.test/sw.js": ("application/javascript", b"self.addEventListener('fetch', () => {});"),
    "app.a11y.test/ws": (
        "text/html",
        page(SCRIPT.format("try { new WebSocket('ws://other.test/socket'); } catch (e) {}")),
    ),
    "app.a11y.test/worker": (
        "text/html",
        page(SCRIPT.format("new Worker('/w.js');")),
    ),
    "app.a11y.test/w.js": (
        "application/javascript",
        b"fetch('/worker-delete', {method: 'DELETE'});"
        b"fetch('/worker-post', {method: 'POST', body: 'x'});"
        b"fetch('http://private.a11y.test/worker');"
        b"fetch('/worker-get');",
    ),
    "app.a11y.test/popup": (
        "text/html",
        page(SCRIPT.format("window.open('/popup-target');")),
    ),
    "app.a11y.test/popup-target": ("text/html", page("popup")),
    "app.a11y.test/login": (
        "text/html",
        page(
            '<form method="post" action="/session"><input name="user">'
            '<input type="password" name="pw"></form>'
        ),
    ),
    "app.a11y.test/account": ("text/html", page('<input type="password">')),
    "app.a11y.test/landing": ("text/html", page('<a href="/after-redirect">next</a>')),
    "app.a11y.test/login307": (
        "text/html",
        page(
            '<form method="post" action="/session307"><input name="user">'
            '<input type="password" name="pw"></form>'
        ),
    ),
    "other.test/frame": ("text/html", page("frame")),
    "app.a11y.test/menu": (
        "text/html",
        page(
            "<nav>"
            """<a href="javascript:void(0)" onclick="location.hash='#/Jobs'">Job Requests</a>"""
            """<a href="javascript:void(0)" onclick="location.href='/orders'">Orders</a>"""
            """<a href="javascript:void(0)" onclick="location.href='/logout'">Sign out</a>"""
            """<a href="javascript:void(0)" onclick="fetch('/api/x', {method: 'DELETE'});"""
            """ location.hash='#/deleted'">Delete all</a>"""
            """<button type="button" onclick="document.getElementById('sub').style.display='block'">"""
            """Reports</button><div id="sub" style="display:none">"""
            """<a href="javascript:void(0)" onclick="location.hash='#/Reports/Monthly'">Monthly</a></div>"""
            '<a href="/real">Real link</a>'
            """<form><button type="button" onclick="location.hash='#/formthing'">Go</button></form>"""
            "</nav>"
            """<div class="pagination"><a href="javascript:void(0)" onclick="location.hash='#/page2'">"""
            """Next page</a></div>"""
        ),
    ),
    "app.a11y.test/orders": ("text/html", page("orders")),
}


@dataclass
class Hit:
    method: str
    host: str
    path: str


@dataclass
class Site:
    hits: list[Hit] = field(default_factory=list)
    port: int = 0

    def got(self, host: str, path: str, method: str | None = None) -> bool:
        return any(
            h.host == host and h.path == path and (method is None or h.method == method)
            for h in self.hits
        )

    def hosts(self) -> set[str]:
        return {h.host for h in self.hits}


def serve() -> tuple[ThreadingHTTPServer, Site]:
    site = Site()

    class Handler(BaseHTTPRequestHandler):
        def _any(self) -> None:
            host = (self.headers.get("Host") or "").split(":")[0]
            path = self.path.split("?")[0]
            site.hits.append(Hit(self.command, host, path))
            redirects = {
                ("GET", "/redirect-away"): (302, "http://other.test/"),
                ("GET", "/redirect-same"): (302, "/landing"),
                ("GET", "/redirect-twice"): (301, "/redirect-away"),
                ("POST", "/session307"): (307, "http://other.test/steal"),
            }
            if (self.command, path) in redirects and host == "app.a11y.test":
                status, location = redirects[(self.command, path)]
                self.send_response(status)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            content_type, body = PAGES.get(f"{host}{path}", ("text/html", page("not found")))
            body = body.replace(b"{LOCAL_PORT}", str(site.port).encode())
            self.send_response(200 if f"{host}{path}" in PAGES else 404)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _any

        def log_message(self, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, site


@dataclass
class Env:
    site: Site
    browser: GuardedBrowser
    renderer: PlaywrightRenderer


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    server, site = serve()

    async def connector(ip: str, port: int):
        return await asyncio.open_connection("127.0.0.1", site.port)

    guard = NetGuard(["a11y.test"], f"{APP}/", resolver=resolver)
    browser = GuardedBrowser(guard, [f"{APP}/"], connector=connector)
    settings = DiscoverySettings(browser_nav_timeout=10, browser_settle_seconds=1.5)
    renderer = PlaywrightRenderer(
        browser, settings, is_login_url=lambda u: u.split("?")[0] == f"{APP}/login"
    )
    await renderer.start()  # a missing Chromium fails here, it doesn't skip
    try:
        yield Env(site, browser, renderer)
    finally:
        await renderer.close()
        server.shutdown()


async def settle() -> None:
    await asyncio.sleep(0.5)  # let late script requests reach the server


async def test_links_added_by_javascript_are_found(env: Env) -> None:
    result = await env.renderer.render(f"{APP}/")
    assert result.error_code is None
    assert result.html is not None and 'href="/rendered-link"' in result.html


async def test_script_post_put_patch_delete_never_leave_the_browser(env: Env) -> None:
    result = await env.renderer.render(f"{APP}/post")
    await settle()
    assert env.site.got("app.a11y.test", "/api-get", "GET")  # reads still work
    for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        assert not any(h.method == method for h in env.site.hits), method
    assert not env.site.got("other.test", "/api")
    assert result.error_code is None and result.posts_blocked >= 2  # fetch + beacon


async def test_a_form_post_navigation_is_refused(env: Env) -> None:
    await env.renderer.render(f"{APP}/form")
    await settle()
    assert not env.site.got("app.a11y.test", "/submit")


async def test_other_hosts_may_serve_reads_but_not_be_navigated_to(env: Env) -> None:
    result = await env.renderer.render(f"{APP}/cross")
    await settle()
    assert result.error_code is None
    assert env.site.got("other.test", "/img.png", "GET")
    assert env.site.got("other.test", "/frame", "GET")

    direct = await env.renderer.render("http://other.test/")
    assert direct.error_code == "blocked_request"
    assert not env.site.got("other.test", "/")


async def test_every_hop_of_a_page_redirect_is_checked(env: Env) -> None:
    # Playwright routing doesn't see a redirect's next hop; the renderer
    # follows hops itself, so an off-origin hop is never requested at all.
    away = await env.renderer.render(f"{APP}/redirect-away")
    twice = await env.renderer.render(f"{APP}/redirect-twice")
    await settle()
    assert away.error_code == "blocked_redirect"
    assert twice.error_code == "blocked_redirect"
    assert not env.site.got("other.test", "/")

    same = await env.renderer.render(f"{APP}/redirect-same")
    assert same.error_code is None
    assert same.final_url == f"{APP}/landing"
    assert same.html is not None and "/after-redirect" in same.html


async def test_private_metadata_and_loopback_addresses_are_never_reached(env: Env) -> None:
    await env.renderer.render(f"{APP}/private")
    await settle()
    assert not {"private.a11y.test", "meta.a11y.test", "127.0.0.1"} & env.site.hosts()
    refused = {host for host, _, verdict in env.browser.proxy.seen if verdict != "allowed"}
    assert {"private.a11y.test", "meta.a11y.test", "127.0.0.1"} <= refused


async def test_service_workers_are_not_registered(env: Env) -> None:
    result = await env.renderer.render(f"{APP}/sw")
    await settle()
    assert result.html is not None and '<p id="r">blocked</p>' in result.html
    assert not env.site.got("app.a11y.test", "/sw.js")


async def test_a_websocket_to_another_origin_is_closed(env: Env) -> None:
    await env.renderer.render(f"{APP}/ws")
    await settle()
    assert not any(h.host == "other.test" for h in env.site.hits)
    assert not any(host == "other.test" for host, _, _ in env.browser.proxy.seen)
    assert env.browser.denied["websocket_off_origin"] == 1


async def test_requests_from_a_dedicated_worker_follow_the_same_policy(env: Env) -> None:
    # Decides plan risk 3: if routing didn't see worker requests, the
    # DELETE/POST would reach the server here.
    await env.renderer.render(f"{APP}/worker")
    await asyncio.sleep(1.5)
    assert env.site.got("app.a11y.test", "/w.js")
    assert env.site.got("app.a11y.test", "/worker-get", "GET")
    assert not env.site.got("app.a11y.test", "/worker-delete")
    assert not env.site.got("app.a11y.test", "/worker-post")
    assert "private.a11y.test" not in env.site.hosts()


async def test_popups_are_closed(env: Env) -> None:
    await env.renderer.render(f"{APP}/popup")
    await asyncio.sleep(1.0)
    assert env.browser.denied["popup"] == 1


async def test_a_page_that_lands_on_the_login_url_is_reported(env: Env) -> None:
    env.renderer.check_password_field = True
    result = await env.renderer.render(f"{APP}/account")
    assert (result.error_code, result.landed_on_login) == ("sign_in_required", True)


async def test_post_is_allowed_only_from_a_sign_in_page_inside_the_window(env: Env) -> None:
    context = env.renderer.context
    assert context is not None
    submit = "document.forms[0].submit()"

    async with env.browser.sign_in_window():
        login = await context.new_page()
        await login.goto(f"{APP}/login")
        async with login.expect_navigation():
            await login.evaluate(submit)
        await login.close()
    assert env.site.got("app.a11y.test", "/session", "POST")

    before = sum(1 for h in env.site.hits if h.method == "POST")
    after = await context.new_page()  # the window is closed now
    await after.goto(f"{APP}/login")
    await after.evaluate(submit)
    await asyncio.sleep(1.0)
    await after.close()
    assert sum(1 for h in env.site.hits if h.method == "POST") == before


async def test_a_sign_in_post_is_never_resent_to_an_unapproved_host(env: Env) -> None:
    context = env.renderer.context
    assert context is not None
    async with env.browser.sign_in_window():
        login = await context.new_page()
        await login.goto(f"{APP}/login307")
        await login.evaluate("document.forms[0].submit()")
        await asyncio.sleep(1.5)
        await login.close()
    assert env.site.got("app.a11y.test", "/session307", "POST")
    assert not env.site.got("other.test", "/steal")
    assert env.browser.denied["redirect_off_origin"] == 1


async def test_every_connection_that_reached_the_server_went_through_the_proxy(
    env: Env,
) -> None:
    for path in ("/", "/cross", "/private", "/post", "/worker"):
        await env.renderer.render(f"{APP}{path}")
    await asyncio.sleep(1.0)
    allowed = {host for host, _, verdict in env.browser.proxy.seen if verdict == "allowed"}
    # The server is reachable only through the proxy's connector, and every
    # host it saw was one the proxy checked and allowed.
    assert env.site.hosts() <= allowed
    assert env.browser.proxy.stats["allowed"] >= 1


async def test_menu_items_without_links_are_clicked_safely(env: Env) -> None:
    result = await env.renderer.render(f"{APP}/menu")
    await settle()
    assert result.error_code is None
    found = set(result.nav_urls)
    assert f"{APP}/menu#/Jobs" in found
    assert f"{APP}/orders" in found
    assert f"{APP}/menu#/Reports/Monthly" in found  # revealed by a dropdown
    for never in ("#/deleted", "/logout", "#/formthing", "#/page2"):
        assert not any(u.endswith(never) for u in found), never
    assert not env.site.got("app.a11y.test", "/logout")
    assert not env.site.got("app.a11y.test", "/api/x")
    assert result.nav_actions_skipped >= 2  # Sign out, Delete all

    again = await env.renderer.render(f"{APP}/menu")  # same menu on another page
    assert again.nav_urls == []  # nothing is clicked twice in a run
