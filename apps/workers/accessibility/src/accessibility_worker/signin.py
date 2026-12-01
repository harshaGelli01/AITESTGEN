"""Signed-in discovery: sign in once with the saved credentials, judge
whether it really worked, share the session with the HTTP crawler, and sign
in again at most once if the session expires.

* Sign-in itself is the shared `discovery_worker.session.establish_session`
  (unchanged). It gets the `GuardedBrowser`, so its context has the request
  policy and the egress proxy before its first page opens, and it runs inside
  the sign-in window — the only time a POST may leave the browser.
* `establish_session` never reports failure, and "no password field" alone
  isn't proof, so the outcome is judged from several signals (`judge`):
  signed in / failed (with a fixed reason) / uncertain. Only the booleans
  are logged; nothing from the page, the cookies or the credential is.
* One attempt per sign-in, never retried after a failure (accounts lock
  out), and one re-sign-in per run. Credentials live only in this object's
  memory for the length of the run.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from discovery_worker.session import establish_session
from playwright.async_api import BrowserContext
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from accessibility_worker.browser import GuardedBrowser, PlaywrightRenderer
from accessibility_worker.cookies import matcher
from accessibility_worker.html_extract import extract
from accessibility_worker.http_fetcher import HttpFetcher
from accessibility_worker.net_guard import Blocked, NetGuard
from accessibility_worker.settings import DiscoverySettings
from accessibility_worker.urls import same_origin

logger = logging.getLogger(__name__)

SIGNED_IN = "signed_in"
SIGNED_IN_BROWSER_ONLY = "signed_in_browser_only"
UNCERTAIN = "uncertain"
FAILED = "failed"
FAILED_REASONS = frozenset({"credentials_rejected", "login_form_not_found", "blocked", "timeout"})
_CHECK_NAV_SECONDS = 20
_PASSWORD_VISIBLE_SECONDS = 8


@dataclass
class Evidence:
    """(a)–(e) from the plan, as booleans only."""

    reached_app: bool = False  # (a) same origin and not the login page
    no_password_field: bool = False  # (b) no visible password field within 8 s
    submitted: bool = False  # (c) a sign-in POST actually went out
    session_changed: bool = False  # (d) session cookies/storage appeared or changed
    protected_now_reachable: bool | None = None  # (e) only when the start page was protected
    storage_keys: int = 0  # count only, an input to (d); never the keys or values


@dataclass
class SignInResult:
    status: str  # signed_in | failed | uncertain
    reason: str | None = None  # a FAILED_REASONS code when failed
    evidence: Evidence = field(default_factory=Evidence)
    context: BrowserContext | None = None


def judge(evidence: Evidence, start_was_protected: bool) -> tuple[str, str | None]:
    """The plan's 6b table. A sign-in is only 'signed in' with positive proof:
    a form was submitted, the app is reached without a password field, and
    either a previously protected start page is now reachable or the session
    visibly changed. Anything weaker is 'uncertain', never 'signed in'."""
    if not evidence.submitted and not evidence.session_changed:
        # Nothing was sent, so nothing was rejected: there was no usable form.
        return FAILED, "login_form_not_found"
    if not evidence.reached_app or not evidence.no_password_field:
        return FAILED, "credentials_rejected"
    proof = evidence.protected_now_reachable if start_was_protected else evidence.session_changed
    if evidence.submitted and proof:
        return SIGNED_IN, None
    return UNCERTAIN, None


def _session_changed(
    before: list[Any] | None, after: list[Any], guard: NetGuard, storage_keys: int
) -> bool:
    def approved(cookie: dict[str, Any]) -> bool:
        host = str(cookie.get("domain", "")).lstrip(".")
        try:
            guard.check_url(f"https://{host}/", same_origin=False)
        except Blocked:
            return False
        return True

    def keyed(cookies: list[Any]) -> set[tuple[str, str, str]]:
        return {(c["domain"], c["name"], c["value"]) for c in cookies if approved(c)}

    return bool(keyed(after) - keyed(before or [])) or storage_keys > 0


class _ContextRecorder:
    """What `establish_session` sees as its browser: the guarded browser,
    remembering every context it made so a failed attempt can close them."""

    def __init__(self, browser: GuardedBrowser) -> None:
        self._browser = browser
        self.contexts: list[BrowserContext] = []

    async def new_context(self, **kwargs: Any) -> BrowserContext:
        context = await self._browser.new_context(**kwargs)
        self.contexts.append(context)
        return context


async def start_page_protected(
    fetcher: HttpFetcher, start_url: str, is_login_url: Callable[[str], bool]
) -> bool:
    """One cookie-free GET of the start page: does it send us to sign in?"""
    result = await fetcher.fetch(start_url)
    if is_login_url(result.final_url) and not is_login_url(start_url):
        return True
    if result.is_html and result.body:
        signals, _ = extract(result.body.decode("utf-8", "replace"), base_url=start_url)
        return signals.login_form
    return False


async def sign_in(
    browser: GuardedBrowser,
    guard: NetGuard,
    *,
    start_url: str,
    login_url: str | None,
    credential: bytes,
    max_seconds: float,
    start_was_protected: bool,
    is_login_url: Callable[[str], bool],
    heartbeat: Callable[[], None],
) -> SignInResult:
    try:
        guard.check_url(login_url or start_url, same_origin=False)
    except Blocked:
        return SignInResult(FAILED, "blocked")
    if not browser.started:
        await browser.start()
    recorder = _ContextRecorder(browser)
    denied_before = sum(browser.denied.values())
    try:
        async with asyncio.timeout(max_seconds):
            async with browser.sign_in_window():
                context = await establish_session(
                    recorder,  # type: ignore[arg-type]  # duck-typed Browser.new_context
                    auth_method="standard_login",
                    credential=credential,
                    base_url=start_url,
                    login_url=login_url,
                    heartbeat=heartbeat,
                )
                # No login URL configured: the page the form was sent from is it.
                learn = getattr(is_login_url, "learn", None)
                if learn is not None and browser.sign_in_form_url:
                    learn(browser.sign_in_form_url)
                evidence = await _check(context, start_url, is_login_url)
                evidence.submitted = browser.sign_in_posts > 0
                evidence.session_changed = _session_changed(
                    browser.pre_submit_cookies,
                    await context.cookies(),
                    guard,
                    evidence.storage_keys,
                )
    except TimeoutError:
        await _close_all(browser, recorder)
        return SignInResult(FAILED, "timeout")
    except Exception as exc:  # never log the message: it can carry URLs
        await _close_all(browser, recorder)
        blocked = sum(browser.denied.values()) > denied_before
        logger.info("sign-in did not complete (%s)", type(exc).__name__)
        return SignInResult(FAILED, "blocked" if blocked else "login_form_not_found")
    if start_was_protected:
        evidence.protected_now_reachable = evidence.reached_app
    status, reason = judge(evidence, start_was_protected)
    logger.info(
        "sign-in %s%s: reached_app=%s no_password_field=%s submitted=%s "
        "session_changed=%s protected_now_reachable=%s",
        status,
        f" ({reason})" if reason else "",
        evidence.reached_app,
        evidence.no_password_field,
        evidence.submitted,
        evidence.session_changed,
        evidence.protected_now_reachable,
    )
    if status == FAILED:
        await _close_all(browser, recorder)
        return SignInResult(status, reason, evidence)
    for other in recorder.contexts:
        if other is not context:
            await browser.close_context(other)
    return SignInResult(status, reason, evidence, context)


async def _check(
    context: BrowserContext, start_url: str, is_login_url: Callable[[str], bool]
) -> Evidence:
    evidence = Evidence()
    page = await context.new_page()
    try:
        await page.goto(start_url, wait_until="domcontentloaded", timeout=_CHECK_NAV_SECONDS * 1000)
        final = page.url
        evidence.reached_app = same_origin(final, start_url) and not is_login_url(final)
        try:
            await page.wait_for_selector(
                'input[type="password"]',
                state="visible",
                timeout=_PASSWORD_VISIBLE_SECONDS * 1000,
            )
            evidence.no_password_field = False
        except PlaywrightTimeoutError:
            evidence.no_password_field = True
        with contextlib.suppress(Exception):
            evidence.storage_keys = int(
                await page.evaluate(
                    "() => Object.keys(localStorage).length + Object.keys(sessionStorage).length"
                )
            )
    finally:
        with contextlib.suppress(Exception):
            await page.close()
    return evidence


async def _close_all(browser: GuardedBrowser, recorder: _ContextRecorder) -> None:
    for context in recorder.contexts:
        await browser.close_context(context)


class SignInFn(Protocol):
    def __call__(self, *, max_seconds: float) -> Awaitable[SignInResult]: ...


class SignInSession:
    """The run's sign-in state, shared by the coordinator's HTTP and browser
    paths. `status` is what the run reports."""

    def __init__(
        self,
        *,
        browser: GuardedBrowser,
        renderer: PlaywrightRenderer,
        fetcher: HttpFetcher,
        guard: NetGuard,
        settings: DiscoverySettings,
        start_url: str,
        login_url: str | None,
        credential: bytes,
        is_login_url: Callable[[str], bool],
        heartbeat: Callable[[], None] = lambda: None,
        signer: SignInFn | None = None,
    ) -> None:
        self._browser = browser
        self._renderer = renderer
        self._fetcher = fetcher
        self._guard = guard
        self._settings = settings
        self._start_url = start_url
        self._login_url = login_url
        self._credential = credential
        self._is_login_url = is_login_url
        self._heartbeat = heartbeat
        self._signer = signer or self._sign_in
        self._protected = False
        self._lock = asyncio.Lock()
        self._re_signed = False
        self.generation = 0
        self.status: str | None = None
        self.reason: str | None = None
        self.expired = False

    @property
    def active(self) -> bool:
        """Signed in, so an expiry can be detected and repaired."""
        return self.status in (SIGNED_IN, SIGNED_IN_BROWSER_ONLY) and not self.expired

    @property
    def browser_may_be_signed_in(self) -> bool:
        return self.status in (SIGNED_IN, SIGNED_IN_BROWSER_ONLY, UNCERTAIN) and not self.expired

    async def _sign_in(self, *, max_seconds: float) -> SignInResult:
        return await sign_in(
            self._browser,
            self._guard,
            start_url=self._start_url,
            login_url=self._login_url,
            credential=self._credential,
            max_seconds=max_seconds,
            start_was_protected=self._protected,
            is_login_url=self._is_login_url,
            heartbeat=self._heartbeat,
        )

    async def start(self) -> None:
        self._protected = await start_page_protected(
            self._fetcher, self._start_url, self._is_login_url
        )
        result = await self._signer(max_seconds=self._settings.sign_in_max_seconds)
        self.status, self.reason = result.status, result.reason
        if result.context is None:
            return
        await self._use(result.context)
        if self.status == SIGNED_IN and self._protected:
            # Cookies alone may not carry the session (tokens in storage).
            check = await self._fetcher.fetch(self._start_url)
            if self._is_login_url(check.final_url):
                self._go_browser_only()

    async def _use(self, context: BrowserContext) -> None:
        self._renderer.adopt(context)
        self._fetcher.cookie_header = matcher(await context.cookies())

    def _go_browser_only(self) -> None:
        if self.status == SIGNED_IN:
            logger.info("signed-in pages need the browser (session not in cookies)")
            self.status = SIGNED_IN_BROWSER_ONLY

    async def on_http_login_redirect(self, url: str, generation: int) -> str:
        """HTTP was sent to sign in after a successful sign-in. Returns
        'retry' (session repaired: fetch again), 'browser' (only the browser
        carries the session: let it open the page) or 'keep' (record it)."""
        if self.status == SIGNED_IN_BROWSER_ONLY and not self.expired:
            return "browser"
        if not self.active:
            return "keep"
        # Does the browser still get in? Then HTTP's cookies just don't carry
        # the session — not an expiry.
        probe = await self._renderer.render(url)
        if not probe.landed_on_login and probe.error_code is None:
            self._go_browser_only()
            return "browser"
        return "retry" if await self.re_sign_in(generation) else "keep"

    async def re_sign_in(self, generation: int) -> bool:
        """At most once per run. Callers pass the generation they saw before
        their request: if someone already signed in again since, just retry."""
        async with self._lock:
            if generation != self.generation:
                return self.active
            if self._re_signed or not self.active:
                self.expired = True
                return False
            self._re_signed = True
            async with self._renderer.paused():
                old = self._renderer.context
                result = await self._signer(max_seconds=self._settings.re_sign_in_max_seconds)
                if result.status != SIGNED_IN or result.context is None:
                    logger.info("re-sign-in did not succeed; the session has expired")
                    self.expired = True
                    if result.context is not None:
                        await self._browser.close_context(result.context)
                    return False
                await self._use(result.context)
                if old is not None and old is not result.context:
                    await self._browser.close_context(old)
                self.generation += 1
                logger.info("signed in again after the session expired")
                return True

    def forget_credential(self) -> None:
        self._credential = b""
