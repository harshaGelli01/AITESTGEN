"""Real sign-in in real headless Chromium: the shared `establish_session`
driving a local cookie-session app and a token (localStorage) app through
the guarded browser, with right and wrong passwords. Same no-network setup
as test_a11y_browser.py: `.test` hosts, every connection through the egress
proxy to one local server, whose log is the ground truth.
"""

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
from accessibility_worker.browser import GuardedBrowser
from accessibility_worker.net_guard import NetGuard
from accessibility_worker.signin import FAILED, SIGNED_IN, sign_in

PUBLIC_IP = "93.184.216.34"
APP = "http://app.a11y.test"
USER, PASSWORD = "tester@example.test", "correct-horse"


async def resolver(host: str, port: int) -> list[str]:
    return [PUBLIC_IP] if host.endswith("a11y.test") else []


def page(body: str) -> bytes:
    return f"<html><head><title>T</title></head><body>{body}</body></html>".encode()


LOGIN_FORM = page(
    '<form method="post" action="/session"><input type="email" name="user">'
    '<input type="password" name="pw"><button type="submit">Sign in</button></form>'
)
TOKEN_LOGIN = page(
    '<form id="f"><input type="email" id="u"><input type="password" id="p">'
    '<button type="submit">Sign in</button></form><p id="err"></p>'
    "<script>document.getElementById('f').addEventListener('submit', async (e) => {"
    "e.preventDefault();"
    "const r = await fetch('/api/token', {method: 'POST', headers: {'Content-Type': 'application/json'},"
    "body: JSON.stringify({user: document.getElementById('u').value,"
    " pw: document.getElementById('p').value})});"
    "if (r.ok) { localStorage.setItem('token', (await r.json()).token); location.href = '/thome'; }"
    "else { document.getElementById('err').textContent = 'Wrong password'; }"
    "});</script>"
)
TOKEN_HOME = page(
    '<div id="root"></div><script>'
    "if (!localStorage.getItem('token')) { location.href = '/tlogin'; }"
    "else { document.getElementById('root').innerHTML = '<a href=\"/treports\">Reports</a>'; }"
    "</script>"
)


@dataclass
class App:
    posts: list[str] = field(default_factory=list)
    port: int = 0


def serve() -> tuple[ThreadingHTTPServer, App]:
    app = App()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes = b"", **headers: str) -> None:
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            signed_in = "sid=good" in (self.headers.get("Cookie") or "")
            if path in ("/login", "/tlogin"):
                self._send(200, LOGIN_FORM if path == "/login" else TOKEN_LOGIN)
            elif path == "/home":
                if signed_in:
                    self._send(200, page('<a href="/reports">Reports</a>'))
                else:
                    self._send(302, Location="/login")
            elif path == "/thome":
                self._send(200, TOKEN_HOME)
            elif path == "/nologin":
                self._send(200, page("<p>Nothing to sign in to here.</p>"))
            else:
                self._send(404, page("not found"))

        def do_POST(self) -> None:
            path = self.path.split("?")[0]
            app.posts.append(path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode()
            if path == "/session":
                form = parse_qs(raw)
                if form.get("user") == [USER] and form.get("pw") == [PASSWORD]:
                    self._send(303, Location="/home", Set_Cookie="sid=good; Path=/; HttpOnly")
                else:
                    self._send(200, LOGIN_FORM)
            elif path == "/api/token":
                body = json.loads(raw or "{}")
                if body.get("user") == USER and body.get("pw") == PASSWORD:
                    data = json.dumps({"token": "t0ken"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self._send(401)
            else:
                self._send(404)

        def log_message(self, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    app.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, app


@dataclass
class Env:
    app: App
    browser: GuardedBrowser
    guard: NetGuard


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    server, app = serve()

    async def connector(ip: str, port: int):
        return await asyncio.open_connection("127.0.0.1", app.port)

    guard = NetGuard(["a11y.test"], f"{APP}/", resolver=resolver)
    browser = GuardedBrowser(guard, [f"{APP}/"], connector=connector)
    await browser.start()  # a missing Chromium fails here, it doesn't skip
    try:
        yield Env(app, browser, guard)
    finally:
        await browser.close()
        server.shutdown()


def credential(password: str) -> bytes:
    return json.dumps({"username": USER, "password": password}).encode()


async def run_sign_in(env: Env, *, start: str, login: str, password: str, protected: bool):
    return await sign_in(
        env.browser,
        env.guard,
        start_url=f"{APP}{start}",
        login_url=f"{APP}{login}",
        credential=credential(password),
        max_seconds=90,
        start_was_protected=protected,
        is_login_url=lambda u: u.split("?")[0].endswith(login),
        heartbeat=lambda: None,
    )


async def test_cookie_app_with_the_right_password_is_signed_in(env: Env) -> None:
    result = await run_sign_in(
        env, start="/home", login="/login", password=PASSWORD, protected=True
    )
    assert (result.status, result.reason) == (SIGNED_IN, None)
    assert result.evidence.submitted and result.evidence.protected_now_reachable
    assert result.context is not None
    cookies = await result.context.cookies()
    assert any(c["name"] == "sid" and c["value"] == "good" for c in cookies)
    assert env.app.posts == ["/session"]  # one attempt


async def test_cookie_app_with_a_wrong_password_fails_after_one_attempt(env: Env) -> None:
    result = await run_sign_in(env, start="/home", login="/login", password="nope", protected=True)
    assert (result.status, result.reason) == (FAILED, "credentials_rejected")
    assert result.context is None
    assert env.app.posts == ["/session"]  # never retried


async def test_token_app_with_the_right_password_is_signed_in(env: Env) -> None:
    result = await run_sign_in(
        env, start="/thome", login="/tlogin", password=PASSWORD, protected=False
    )
    assert (result.status, result.reason) == (SIGNED_IN, None)
    assert result.evidence.submitted and result.evidence.session_changed
    assert env.app.posts == ["/api/token"]
    assert result.context is not None
    check = await result.context.new_page()
    await check.goto(f"{APP}/thome")
    assert await check.locator('a[href="/treports"]').count() == 1
    await check.close()


async def test_token_app_with_a_wrong_password_is_not_signed_in(env: Env) -> None:
    result = await run_sign_in(
        env, start="/thome", login="/tlogin", password="nope", protected=False
    )
    assert result.status == FAILED
    assert env.app.posts == ["/api/token"]


async def test_a_login_url_without_a_form_is_reported(env: Env) -> None:
    result = await run_sign_in(
        env, start="/nologin", login="/nologin", password=PASSWORD, protected=False
    )
    assert (result.status, result.reason) == (FAILED, "login_form_not_found")
    assert env.app.posts == []


async def test_a_login_url_on_an_unapproved_host_is_never_opened(env: Env) -> None:
    result = await sign_in(
        env.browser,
        env.guard,
        start_url=f"{APP}/home",
        login_url="http://login.elsewhere.test/login",
        credential=credential(PASSWORD),
        max_seconds=30,
        start_was_protected=True,
        is_login_url=lambda u: False,
        heartbeat=lambda: None,
    )
    assert (result.status, result.reason) == (FAILED, "blocked")
    assert env.app.posts == []


async def test_after_sign_in_the_window_is_closed(env: Env) -> None:
    result = await run_sign_in(
        env, start="/home", login="/login", password=PASSWORD, protected=True
    )
    assert result.context is not None
    before = list(env.app.posts)
    page = await result.context.new_page()
    await page.goto(f"{APP}/login")
    await page.fill('input[type="email"]', USER)
    await page.fill('input[type="password"]', PASSWORD)
    await page.evaluate("document.forms[0].submit()")
    await asyncio.sleep(1.0)
    await page.close()
    assert env.app.posts == before  # crawl phase: the same POST is refused
