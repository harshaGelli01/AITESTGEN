"""Signed-in discovery without a browser: the outcome judgement, the
coordinator's handling of sign-in states and expiry, the single re-sign-in,
and that the credential never reaches logs or Temporal."""

import asyncio
import contextlib
import dataclasses
import logging

import pytest
from a11y_fakesite import ORIGIN, FakeSite, build, fast_settings, html, text
from accessibility_worker.cookies import matcher
from accessibility_worker.fallback import BrowserFallback, RenderResult
from accessibility_worker.signin import (
    FAILED,
    SIGNED_IN,
    SIGNED_IN_BROWSER_ONLY,
    UNCERTAIN,
    Evidence,
    SignInResult,
    SignInSession,
    judge,
)
from test_a11y_browser_fallback import FakeRenderer, rendered
from workflows import AccessibilityDiscoverPagesInput, AccessibilityDiscoverPagesOutput

GOOD = [{"name": "sid", "value": "good", "domain": "app.example.com", "path": "/"}]


def url(path: str) -> str:
    return f"{ORIGIN}{path}"


# --- judge: the plan's 6b table ------------------------------------------------


def ev(**kw: object) -> Evidence:
    base = {"reached_app": True, "no_password_field": True, "submitted": True}
    base.update(kw)
    return Evidence(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("evidence", "protected", "expected"),
    [
        (ev(protected_now_reachable=True), True, (SIGNED_IN, None)),
        (ev(session_changed=True), False, (SIGNED_IN, None)),
        (ev(no_password_field=False), True, (FAILED, "credentials_rejected")),
        (ev(reached_app=False), False, (FAILED, "credentials_rejected")),
        (ev(submitted=False, session_changed=False), False, (FAILED, "login_form_not_found")),
        # "No password field" alone is never proof of a sign-in:
        (ev(session_changed=False), False, (UNCERTAIN, None)),
        (ev(protected_now_reachable=False), True, (FAILED, "credentials_rejected")),
        (ev(submitted=False, session_changed=True), False, (UNCERTAIN, None)),
    ],
)
def test_judge(evidence: Evidence, protected: bool, expected: tuple[str, str | None]) -> None:
    if protected and evidence.protected_now_reachable is False:
        evidence.reached_app = False  # protected page still sends us to sign in
    assert judge(evidence, protected) == expected


# --- the coordinator with a fake session -----------------------------------------


class FakeSession:
    def __init__(self, status: str, *, reason: str | None = None, fetcher=None) -> None:
        self._final = status
        self.status: str | None = None
        self.reason = reason
        self.expired = False
        self.generation = 0
        self.fetcher = fetcher
        self.redirect_actions: list[str] = []
        self.re_sign_ins = 0
        self.re_sign_in_works = True

    @property
    def active(self) -> bool:
        return self.status in (SIGNED_IN, SIGNED_IN_BROWSER_ONLY) and not self.expired

    @property
    def browser_may_be_signed_in(self) -> bool:
        return self.status in (SIGNED_IN, SIGNED_IN_BROWSER_ONLY, UNCERTAIN) and not self.expired

    async def start(self) -> None:
        self.status = self._final
        if self.status == SIGNED_IN and self.fetcher is not None:
            self.fetcher.cookie_header = matcher(GOOD)

    async def on_http_login_redirect(self, url: str, generation: int) -> str:
        action = self.redirect_actions.pop(0) if self.redirect_actions else "keep"
        if action == "retry":
            return "retry" if await self.re_sign_in(generation) else "keep"
        if action == "browser":
            self.status = SIGNED_IN_BROWSER_ONLY
        return action

    async def re_sign_in(self, generation: int) -> bool:
        self.re_sign_ins += 1
        if not self.re_sign_in_works or self.re_sign_ins > 1:
            self.expired = True
            return False
        if self.fetcher is not None:
            self.fetcher.cookie_header = matcher(GOOD)
        self.generation += 1
        return True


def protected_site() -> FakeSite:
    site = FakeSite()
    site.page("/", html(text() + '<a href="/about">a</a><a href="/account">acc</a>'))
    site.page("/about", html(text()))
    site.page("/login", html('<form><input type="password"></form>'))
    site.protect("/account", html(text() + '<a href="/account/settings">s</a>'))
    site.protect("/account/settings", html(text()))
    return site


def signed_in_build(site: FakeSite, status: str, **kw: object):
    coordinator, store, fetcher = build(
        site, auth_method="standard_login", login_url=f"{ORIGIN}/login", **kw
    )
    session = FakeSession(status, fetcher=fetcher)
    coordinator.session = session
    return coordinator, store, fetcher, session


async def test_signed_in_http_reaches_pages_behind_sign_in() -> None:
    site = protected_site()
    coordinator, store, _, _ = signed_in_build(site, SIGNED_IN)

    outcome = await coordinator.run()

    assert store.by_path("/account").visit_status == "visited"
    assert store.by_path("/account/settings").visit_status == "visited"
    assert outcome.sign_in_status == SIGNED_IN
    assert outcome.status == "complete", outcome.limitations
    # The session cookie only ever went to the app's own origin.
    assert all(host_path.startswith("app.example.com") for host_path, _ in site.cookies_seen)


async def test_a_failed_sign_in_still_finds_the_public_pages() -> None:
    site = protected_site()
    coordinator, store, _, session = signed_in_build(site, FAILED)
    session.reason = "credentials_rejected"

    outcome = await coordinator.run()

    assert store.by_path("/about").visit_status == "visited"
    assert store.by_path("/account").decision.reason_code == "sign_in_required"
    assert {"code": "sign_in_failed", "reason": "credentials_rejected"} in outcome.limitations
    assert any(item["code"] == "sign_in_required" for item in outcome.limitations)
    assert outcome.sign_in_status == FAILED


async def test_an_expired_session_is_repaired_once_and_the_page_retried() -> None:
    site = protected_site()
    coordinator, store, fetcher, session = signed_in_build(site, SIGNED_IN)
    original_start = session.start

    async def start_then_expire() -> None:
        await original_start()
        fetcher.cookie_header = None  # the session runs out right away

    session.start = start_then_expire  # type: ignore[method-assign]
    session.redirect_actions = ["retry"]

    outcome = await coordinator.run()

    assert session.re_sign_ins == 1
    assert store.by_path("/account").visit_status == "visited"
    assert store.by_path("/account/settings").visit_status == "visited"
    assert outcome.status == "complete", outcome.limitations


async def test_a_session_that_cannot_be_repaired_is_reported_expired() -> None:
    site = protected_site()
    coordinator, store, fetcher, session = signed_in_build(site, SIGNED_IN)
    session.re_sign_in_works = False
    original_start = session.start

    async def start_then_expire() -> None:
        await original_start()
        fetcher.cookie_header = None

    session.start = start_then_expire  # type: ignore[method-assign]
    session.redirect_actions = ["retry"]

    outcome = await coordinator.run()

    assert session.re_sign_ins == 1  # one attempt only
    codes = [item["code"] for item in outcome.limitations]
    assert "session_expired" in codes and "sign_in_required" not in codes
    assert store.by_path("/account").decision.reason_code == "sign_in_required"


async def test_an_uncertain_sign_in_is_never_reported_as_signed_in() -> None:
    site = protected_site()
    coordinator, _, _, _ = signed_in_build(site, UNCERTAIN)

    outcome = await coordinator.run()

    assert outcome.sign_in_status == UNCERTAIN
    assert {"code": "sign_in_uncertain", "count": 1} in outcome.limitations


async def test_a_token_session_sends_protected_pages_to_the_browser() -> None:
    site = protected_site()
    renderer = FakeRenderer(
        {url("/account"): RenderResult(final_url=url("/account"), html=rendered("/account/team"))}
    )
    site.page("/account/team", html(text()))
    coordinator, store, fetcher = build(
        site,
        auth_method="standard_login",
        login_url=f"{ORIGIN}/login",
        fallback=BrowserFallback(renderer, fast_settings()),
    )
    session = FakeSession(SIGNED_IN)  # cookies not given to HTTP: the token is in the browser
    session.redirect_actions = ["browser", "browser"]
    coordinator.session = session

    outcome = await coordinator.run()

    assert url("/account") in renderer.calls
    assert store.browser[url("/account")].status == "rendered"
    assert store.by_path("/account/team").visit_status == "visited"
    assert outcome.sign_in_status == SIGNED_IN_BROWSER_ONLY


# --- SignInSession: one re-sign-in, shared by concurrent callers -----------------


class _Ctx:
    async def cookies(self) -> list[dict]:
        return GOOD


class _Renderer:
    def __init__(self) -> None:
        self.context = None
        self.paused_calls = 0

    def adopt(self, context) -> None:
        self.context = context

    @contextlib.asynccontextmanager
    async def paused(self):
        self.paused_calls += 1
        yield

    async def render(self, url: str) -> RenderResult:
        return RenderResult(final_url=f"{ORIGIN}/login", landed_on_login=True)


class _Fetcher:
    cookie_header = None

    async def fetch(self, url: str):
        @dataclasses.dataclass
        class R:
            final_url: str = url
            is_html: bool = False
            body: bytes = b""

        return R()


class _Browser:
    async def close_context(self, context) -> None:
        return None


def session_with(results: list[SignInResult]) -> tuple[SignInSession, list[float]]:
    calls: list[float] = []

    async def signer(*, max_seconds: float) -> SignInResult:
        calls.append(max_seconds)
        await asyncio.sleep(0.01)
        return results.pop(0)

    session = SignInSession(
        browser=_Browser(),  # type: ignore[arg-type]
        renderer=_Renderer(),  # type: ignore[arg-type]
        fetcher=_Fetcher(),  # type: ignore[arg-type]
        guard=None,  # type: ignore[arg-type]
        settings=fast_settings(),
        start_url=f"{ORIGIN}/",
        login_url=f"{ORIGIN}/login",
        credential=b'{"username": "u", "password": "hunter2-secret"}',
        is_login_url=lambda u: u.endswith("/login"),
        signer=signer,
    )
    return session, calls


async def test_concurrent_expiries_sign_in_again_only_once() -> None:
    session, calls = session_with(
        [SignInResult(SIGNED_IN, context=_Ctx()), SignInResult(SIGNED_IN, context=_Ctx())]  # type: ignore[arg-type]
    )
    await session.start()
    generation = session.generation

    results = await asyncio.gather(*(session.re_sign_in(generation) for _ in range(4)))

    assert calls == [120, 60]  # first sign-in (2 min), one re-sign-in (1 min)
    assert all(results)  # the others just retry on the new session
    assert session.generation == generation + 1
    assert session._renderer.paused_calls == 1  # type: ignore[attr-defined]


async def test_a_second_expiry_is_final() -> None:
    session, calls = session_with(
        [SignInResult(SIGNED_IN, context=_Ctx()), SignInResult(SIGNED_IN, context=_Ctx())]  # type: ignore[arg-type]
    )
    await session.start()
    assert await session.re_sign_in(session.generation)
    assert not await session.re_sign_in(session.generation)
    assert session.expired and len(calls) == 2


async def test_a_failed_re_sign_in_expires_the_session() -> None:
    session, _ = session_with(
        [SignInResult(SIGNED_IN, context=_Ctx()), SignInResult(FAILED, "credentials_rejected")]  # type: ignore[arg-type]
    )
    await session.start()
    assert not await session.re_sign_in(session.generation)
    assert session.expired and not session.active


async def test_a_failed_first_sign_in_is_never_retried() -> None:
    session, calls = session_with([SignInResult(FAILED, "credentials_rejected")])
    await session.start()
    assert (session.status, session.reason) == (FAILED, "credentials_rejected")
    assert await session.on_http_login_redirect(f"{ORIGIN}/account", 0) == "keep"
    assert len(calls) == 1


async def test_the_credential_never_reaches_logs_or_temporal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session, _ = session_with(
        [SignInResult(SIGNED_IN, context=_Ctx()), SignInResult(FAILED, "credentials_rejected")]  # type: ignore[arg-type]
    )
    with caplog.at_level(logging.DEBUG):
        await session.start()
        await session.re_sign_in(session.generation)
    assert "hunter2" not in caplog.text and "good" not in caplog.text
    # The workflow's input and output carry only an id and counts.
    assert {f.name for f in dataclasses.fields(AccessibilityDiscoverPagesInput)} == {"run_id"}
    assert {f.name for f in dataclasses.fields(AccessibilityDiscoverPagesOutput)} == {
        "status",
        "pages_visited",
        "not_visited",
    }
    session.forget_credential()
    assert session._credential == b""  # type: ignore[attr-defined]


async def test_a_change_password_form_is_not_mistaken_for_signing_out() -> None:
    site = protected_site()
    site.page("/account/password", html(text() + '<form><input type="password" name="new"></form>'))
    site.protect("/account", html(text() + '<a href="/account/password">change password</a>'))
    coordinator, store, _, session = signed_in_build(site, SIGNED_IN)

    outcome = await coordinator.run()

    page = store.by_path("/account/password")
    assert (page.decision.kind, page.decision.reason_code) == ("HTTP_SUFFICIENT", "server_rendered")
    assert session.re_sign_ins == 0
    assert outcome.status == "complete", outcome.limitations


async def test_signed_out_a_password_field_still_means_sign_in() -> None:
    site = protected_site()
    site.page("/gate", html('<form><input type="password"></form>'))
    site.page("/", html(text() + '<a href="/gate">gate</a>'))
    coordinator, store, _, _ = signed_in_build(site, FAILED)

    await coordinator.run()

    assert store.by_path("/gate").decision.reason_code == "sign_in_required"


async def test_a_learned_login_page_lets_an_expiry_be_recognised() -> None:
    from accessibility_worker.coordinator import LoginPage

    site = protected_site()
    login = LoginPage(None, f"{ORIGIN}/")  # no login URL configured
    coordinator, store, fetcher = build(site, auth_method="standard_login", login_page=login)
    session = FakeSession(SIGNED_IN, fetcher=fetcher)
    original_start = session.start

    async def start_learn_then_expire() -> None:
        await original_start()
        login.learn(f"{ORIGIN}/login?ReturnUrl=%2f")  # what sign-in saw
        fetcher.cookie_header = None

    session.start = start_learn_then_expire  # type: ignore[method-assign]
    session.redirect_actions = ["retry"]
    coordinator.session = session

    await coordinator.run()

    assert session.re_sign_ins == 1  # the redirect to /login was recognised
    assert store.by_path("/account").visit_status == "visited"
