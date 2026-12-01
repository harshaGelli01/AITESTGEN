"""The guarded browser: one Chromium per run, every byte of its traffic
through the egress proxy and every request through `browser_policy.decide`.

* `GuardedBrowser` launches Chromium with the egress proxy (no bypass, not
  even loopback) and WebRTC limited to proxied TCP. Every context it makes —
  including the one `establish_session` asks for during sign-in, through
  `new_context` — gets the same options (service workers blocked, downloads
  off) and the same routing *before* any page opens.
* `sign_in_window()` is the only time POST (and navigation to other approved
  domains) is allowed, and only for pages created while it is open.
* A page we didn't open (a popup) is closed as soon as it appears; its first
  requests already went through the same routing and proxy, so closing it is
  tidiness, not the control.
* `PlaywrightRenderer` is the fallback's `Renderer`: open, settle, read,
  re-check where the page ended up. Errors are reported as fixed codes.
"""

import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urljoin, urlsplit

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    Request,
    Response,
    Route,
    ViewportSize,
    WebSocketRoute,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from accessibility_worker.browser_policy import Kind, Phase, decide, kind_of
from accessibility_worker.egress_proxy import Connector, EgressProxy, _open
from accessibility_worker.fallback import RenderResult
from accessibility_worker.http_fetcher import USER_AGENT
from accessibility_worker.nav_explorer import NavMemory, explore
from accessibility_worker.net_guard import NetGuard
from accessibility_worker.settings import DiscoverySettings
from accessibility_worker.urls import path_for_log

logger = logging.getLogger(__name__)

VIEWPORT: ViewportSize = {"width": 1920, "height": 1080}
_CLOSE_STEP_SECONDS = 5
_LAUNCH_ARGS = ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]


def _port(url: str) -> int | None:
    try:
        parts = urlsplit(url)
        return parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None


class GuardedBrowser:
    def __init__(
        self,
        guard: NetGuard,
        app_urls: list[str],
        *,
        connector: Connector = _open,
    ) -> None:
        self.guard = guard
        ports = {80, 443} | {p for u in app_urls if (p := _port(u)) is not None}
        self.proxy = EgressProxy(guard, ports, connector=connector)
        self.phase = Phase.CRAWL
        self.denied: Counter[str] = Counter()
        self._sign_in_pages: set[Page] = set()
        self._posts_blocked: dict[Page, int] = {}
        self._redirects: dict[Page, str] = {}
        # Sign-in evidence (signin.py): how many sign-in POSTs went out, and
        # the cookies just before the first one. Booleans are derived from
        # these; the values themselves are never logged or stored.
        self.sign_in_posts = 0
        self.pre_submit_cookies: list[Any] | None = None
        self.sign_in_form_url: str | None = None  # the page the form was sent from
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._contexts: list[BrowserContext] = []
        self._tasks: set[asyncio.Task[Any]] = set()

    async def start(self) -> None:
        proxy_url = await self.proxy.start()
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=True,
            proxy={"server": proxy_url, "bypass": "<-loopback>"},
            args=_LAUNCH_ARGS,
        )

    # `establish_session` calls browser.new_context(viewport=...): our options
    # and routing are applied whatever it asks for.
    async def new_context(self, **kwargs: Any) -> BrowserContext:
        assert self._browser is not None, "start() first"
        kwargs.pop("storage_state", None)  # never accepted: no saved sessions
        context = await self._browser.new_context(
            viewport=kwargs.get("viewport") or VIEWPORT,
            user_agent=USER_AGENT,
            service_workers="block",
            accept_downloads=False,
        )
        await context.route("**/*", self._route)
        await context.route_web_socket("**/*", self._route_ws)
        context.on("page", self._on_page)
        self._contexts.append(context)
        return context

    @property
    def started(self) -> bool:
        return self._browser is not None

    @contextlib.asynccontextmanager
    async def sign_in_window(self) -> AsyncIterator[None]:
        """The only time POST (and navigation to other approved domains) is
        allowed — for pages opened while it is open. Closed on every exit."""
        self.phase = Phase.SIGN_IN
        self.sign_in_posts = 0
        self.pre_submit_cookies = None
        self.sign_in_form_url = None
        try:
            yield
        finally:
            self.phase = Phase.CRAWL
            self._sign_in_pages.clear()

    def posts_blocked(self, page: Page) -> int:
        return self._posts_blocked.get(page, 0)

    def forget(self, page: Page) -> None:
        self._posts_blocked.pop(page, None)
        self._redirects.pop(page, None)
        self._sign_in_pages.discard(page)

    async def close_context(self, context: BrowserContext) -> None:
        with contextlib.suppress(Exception):
            async with asyncio.timeout(_CLOSE_STEP_SECONDS):
                await context.close()
        if context in self._contexts:
            self._contexts.remove(context)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for context in list(self._contexts):
            await self.close_context(context)
        if self._browser is not None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(_CLOSE_STEP_SECONDS):
                    await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(_CLOSE_STEP_SECONDS):
                    await self._playwright.stop()
            self._playwright = None
        await self.proxy.close()
        if self.denied:
            logger.info("browser requests refused: %s", dict(self.denied))

    # --- enforcement points ---------------------------------------------------

    def _on_page(self, page: Page) -> None:
        if self.phase is Phase.SIGN_IN:
            self._sign_in_pages.add(page)
            return
        task = asyncio.ensure_future(self._close_if_popup(page))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _close_if_popup(self, page: Page) -> None:
        with contextlib.suppress(Exception):
            if await page.opener() is not None:
                self.denied["popup"] += 1
                await page.close()

    async def _route(self, route: Route, request: Request) -> None:
        page: Page | None = None
        main_frame = False
        with contextlib.suppress(Exception):  # service-worker requests have no frame
            frame = request.frame
            page = frame.page
            main_frame = frame.parent_frame is None
        kind = kind_of(request.resource_type, request.is_navigation_request(), main_frame)
        verdict = decide(
            self.guard,
            kind,
            request.method,
            request.url,
            phase=self.phase,
            from_sign_in_page=page is not None and page in self._sign_in_pages,
        )
        if verdict.allowed:
            if self.phase is Phase.SIGN_IN and request.method.upper() == "POST":
                if self.sign_in_posts == 0 and page is not None:
                    self.sign_in_form_url = page.url
                    with contextlib.suppress(Exception):
                        async with asyncio.timeout(2):
                            self.pre_submit_cookies = await page.context.cookies()
                self.sign_in_posts += 1
            with contextlib.suppress(PlaywrightError):
                await self._forward(route, request, kind, page)
            return
        self._refuse_count(verdict.reason, page)
        host = urlsplit(request.url).hostname or "-"
        logger.info("browser refused %s %s to %s (%s)", kind, request.method, host, verdict.reason)
        with contextlib.suppress(PlaywrightError):
            await route.abort("blockedbyclient")

    async def _forward(self, route: Route, request: Request, kind: Kind, page: Page | None) -> None:
        """Send an allowed request on. Playwright routing never sees a
        redirect's next hop (confirmed in the real-Chromium tests), so the
        requests whose redirects matter are fetched without following them:

        * a crawl page load: a redirect is handed to `render()`, which checks
          the target with the same policy and opens it itself — every hop of
          a crawl navigation is checked;
        * a POST (only possible in the sign-in window): a 307/308 would send
          the form again to its target, so that target is checked first.

        Everything else continues as is: its later hops can only be GETs
        (POST is refused before it starts), and the egress proxy checks the
        address of every hop.
        """
        signing_in = page is not None and page in self._sign_in_pages
        crawl_page_load = kind is Kind.NAVIGATION_MAIN and not signing_in
        if not crawl_page_load and request.method.upper() != "POST":
            await route.continue_()
            return
        response = await route.fetch(max_redirects=0)
        location = response.headers.get("location")
        if not (300 <= response.status < 400 and location):
            await route.fulfill(response=response)
            return
        target = urljoin(request.url, location)
        if crawl_page_load:
            # Held back: a 204 leaves the page where it is (no error page to
            # interrupt the next navigation) and render() opens the target
            # after checking it.
            if page is not None:
                self._redirects[page] = target
            await route.fulfill(status=204, body="")
            return
        keeps_post = response.status in (307, 308)
        verdict = decide(
            self.guard,
            kind,
            "POST" if keeps_post else "GET",
            target,
            phase=self.phase,
            from_sign_in_page=signing_in,
        )
        if not verdict.allowed:
            self._refuse_count(f"redirect_{verdict.reason}", page)
            logger.info("browser refused a redirect to %s", urlsplit(target).hostname or "-")
            await route.abort("blockedbyclient")
            return
        await route.fulfill(response=response)

    def take_redirect(self, page: Page) -> str | None:
        return self._redirects.pop(page, None)

    def has_redirect(self, page: Page) -> bool:
        return page in self._redirects

    def _refuse_count(self, reason: str, page: Page | None) -> None:
        self.denied[reason] += 1
        if reason == "post_blocked" and page is not None:
            self._posts_blocked[page] = self._posts_blocked.get(page, 0) + 1

    async def _route_ws(self, ws: WebSocketRoute) -> None:
        verdict = decide(
            self.guard,
            Kind.WEBSOCKET,
            "GET",
            ws.url,
            phase=self.phase,
            from_sign_in_page=self.phase is Phase.SIGN_IN,
        )
        if verdict.allowed:
            ws.connect_to_server()
            return
        self.denied[f"websocket_{verdict.reason}"] += 1
        logger.info("browser refused websocket to %s", urlsplit(ws.url).hostname or "-")
        with contextlib.suppress(PlaywrightError):
            await ws.close()


class PlaywrightRenderer:
    """`Renderer` for `BrowserFallback`. The context comes from sign-in when
    the run signed in; otherwise a plain guarded one is made on start."""

    def __init__(
        self,
        browser: GuardedBrowser,
        settings: DiscoverySettings,
        *,
        is_login_url: Callable[[str], bool] = lambda url: False,
        check_password_field: bool = False,
        signed_in: Callable[[], bool] = lambda: False,
        explore_menus: bool = True,
    ) -> None:
        self.browser = browser
        self.settings = settings
        self.is_login_url = is_login_url
        self.check_password_field = check_password_field
        self.signed_in = signed_in
        self.explore_menus = explore_menus
        self.nav_memory = NavMemory()
        self.context: BrowserContext | None = None
        self._gate = asyncio.Condition()
        self._active = 0
        self._paused = False

    async def start(self) -> None:
        if not self.browser.started:
            await self.browser.start()
        if self.context is None:
            self.context = await self.browser.new_context()

    def adopt(self, context: BrowserContext | None) -> None:
        """Use the signed-in context (or none: a fresh one is made on start)."""
        self.context = context

    @contextlib.asynccontextmanager
    async def paused(self) -> AsyncIterator[None]:
        """Waits for in-flight renders and holds new ones back — so no crawl
        page is open while the sign-in window is (re-sign-in)."""
        async with self._gate:
            await self._gate.wait_for(lambda: not self._paused)
            self._paused = True
            await self._gate.wait_for(lambda: self._active == 0)
        try:
            yield
        finally:
            async with self._gate:
                self._paused = False
                self._gate.notify_all()

    async def render(self, url: str) -> RenderResult:
        async with self._gate:
            await self._gate.wait_for(lambda: not self._paused)
            self._active += 1
        try:
            return await self._render_page(url)
        finally:
            async with self._gate:
                self._active -= 1
                self._gate.notify_all()

    async def _render_page(self, url: str) -> RenderResult:
        assert self.context is not None
        pre = decide(
            self.browser.guard,
            Kind.NAVIGATION_MAIN,
            "GET",
            url,
            phase=Phase.CRAWL,
            from_sign_in_page=False,
        )
        if not pre.allowed:
            return RenderResult(final_url=url, error_code="blocked_request")
        page = await self.context.new_page()
        try:
            return await self._render(page, url)
        except PlaywrightTimeoutError:
            return RenderResult(final_url=url, error_code="timeout")
        except PlaywrightError as exc:
            text = str(exc)
            if "ERR_BLOCKED_BY_CLIENT" in text:
                code = "blocked_request"
            elif "crash" in text.lower():
                code = "page_crashed"
            else:
                code = "network_error"
            logger.info("browser could not open %s (%s)", path_for_log(url), code)
            return RenderResult(final_url=url, error_code=code)
        finally:
            self.browser.forget(page)
            with contextlib.suppress(Exception):
                async with asyncio.timeout(_CLOSE_STEP_SECONDS):
                    await page.close()

    async def _open(self, page: Page, url: str) -> tuple[Response | None, str | None]:
        """Open `url`, following redirects one checked hop at a time (the
        router hands each redirect back instead of letting Chromium follow
        it unseen). Returns (response, error code)."""
        target = url
        for _ in range(self.settings.max_redirects + 1):
            response: Response | None = None
            try:
                response = await page.goto(
                    target,
                    wait_until="domcontentloaded",
                    timeout=self.settings.browser_nav_timeout * 1000,
                )
            except PlaywrightError:
                # A held-back redirect ends the navigation (ERR_ABORTED).
                if not self.browser.has_redirect(page):
                    raise
            following = self.browser.take_redirect(page)
            if following is None:
                return response, None
            verdict = decide(
                self.browser.guard,
                Kind.NAVIGATION_MAIN,
                "GET",
                following,
                phase=Phase.CRAWL,
                from_sign_in_page=False,
            )
            if not verdict.allowed:
                return None, "blocked_redirect"
            target = following
        return None, "network_error"  # too many redirects

    async def _render(self, page: Page, url: str) -> RenderResult:
        response, error = await self._open(page, url)
        if error is not None:
            return RenderResult(final_url=url, error_code=error)
        with contextlib.suppress(PlaywrightTimeoutError):
            await page.wait_for_load_state(
                "networkidle", timeout=self.settings.browser_settle_seconds * 1000
            )
        final = page.url
        after = decide(
            self.browser.guard,
            Kind.NAVIGATION_MAIN,
            "GET",
            final,
            phase=Phase.CRAWL,
            from_sign_in_page=False,
        )
        if not after.allowed:
            return RenderResult(final_url=url, error_code="blocked_redirect")
        on_login = self.is_login_url(final) and not self.is_login_url(url)
        # ponytail: once signed in, only landing on the login page counts as
        # signed out — a password field alone is usually a change-password
        # form. An app that shows its login form inline (no redirect, no known
        # login URL) after a session expires would go unnoticed; recognising
        # that needs a login-form fingerprint from sign-in.
        if not on_login and self.check_password_field and not self.signed_in():
            on_login = await page.locator('input[type="password"]').count() > 0
        if on_login:
            return RenderResult(
                final_url=final, error_code="sign_in_required", landed_on_login=True
            )
        if response is not None and response.status >= 400:
            code = "http_5xx" if response.status >= 500 else "http_4xx"
            return RenderResult(final_url=final, error_code=code)
        html = await page.content()
        if len(html.encode("utf-8", "replace")) > self.settings.max_body_bytes:
            return RenderResult(final_url=final, error_code="too_large")
        result = RenderResult(final_url=final, html=html)
        if self.explore_menus:
            # Read first (above), then click: the page's own HTML is what's
            # kept; clicking only adds the URLs its menus lead to. A problem
            # while clicking never costs the page itself.
            try:
                nav = await explore(
                    page,
                    final,
                    self.nav_memory,
                    max_clicks_per_page=self.settings.nav_clicks_per_page,
                    max_clicks_per_run=self.settings.nav_clicks_per_run,
                    max_seconds=self.settings.nav_explore_seconds,
                    nav_timeout=self.settings.browser_nav_timeout,
                    is_login_url=self.is_login_url,
                )
            except Exception as exc:  # the message may hold a URL: type only
                logger.info("menu exploration stopped on %s (%s)", path_for_log(url), type(exc).__name__)
            else:
                result.nav_urls = nav.urls
                result.nav_actions_skipped = nav.actions_skipped
                result.nav_unexplored = nav.unexplored
        result.posts_blocked = self.browser.posts_blocked(page)
        return result

    async def close(self) -> None:
        await self.browser.close()
