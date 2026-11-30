"""A fake website behind `httpx.MockTransport`, a fake DNS resolver and an
in-memory `Store` — so a whole discovery run is tested without a network,
a browser or a database."""

import asyncio
import gzip
import time
from dataclasses import dataclass, field

import httpx
from accessibility_worker.coordinator import BrowserResult, Coordinator, Counters, PageRecord
from accessibility_worker.fallback import FallbackHandler, RecordOnlyFallback
from accessibility_worker.http_fetcher import HttpFetcher
from accessibility_worker.net_guard import NetGuard
from accessibility_worker.settings import DiscoverySettings

PUBLIC_IP = "93.184.216.34"
ORIGIN = "https://app.example.com"


def html(body: str, title: str = "Page", head: str = "") -> str:
    return f"<html><head><title>{title}</title>{head}</head><body>{body}</body></html>"


def text(n: int = 300) -> str:
    return "<p>" + ("word " * (n // 5)) + "</p>"


def gz(data: str) -> bytes:
    return gzip.compress(data.encode())


@dataclass
class Hit:
    url: str
    host_header: str
    at: float


@dataclass
class FakeSite:
    # "host/path?query" (or just "/path" for app.example.com) -> response
    pages: dict[str, tuple[int, dict[str, str], bytes | str]] = field(default_factory=dict)
    delay: float = 0.0
    hits: list[Hit] = field(default_factory=list)
    inflight: int = 0
    peak: int = 0
    peak_per_host: int = 0
    _per_host: dict[str, int] = field(default_factory=dict)
    # path -> the cookie it requires; without it the page redirects to /login.
    protected: dict[str, str] = field(default_factory=dict)
    valid_session: str = "sid=good"
    cookies_seen: list[tuple[str, str | None]] = field(default_factory=list)

    def protect(self, path: str, body: str) -> None:
        self.page(path, body)
        self.protected[path] = path

    def page(
        self,
        path: str,
        body: str,
        status: int = 200,
        content_type: str = "text/html",
        **headers: str,
    ) -> None:
        self.pages[path] = (status, {"content-type": content_type, **headers}, body)

    def redirect(self, path: str, location: str, status: int = 302) -> None:
        self.pages[path] = (status, {"location": location}, b"")

    def requested(self, path: str) -> bool:
        return any(h.url.endswith(path) for h in self.hits)

    async def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.headers["host"]
        path = request.url.raw_path.decode()
        self.hits.append(Hit(f"{host}{path}", host, time.monotonic()))
        self.inflight += 1
        self._per_host[host] = self._per_host.get(host, 0) + 1
        self.peak = max(self.peak, self.inflight)
        self.peak_per_host = max(self.peak_per_host, self._per_host[host])
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            key = path if host == "app.example.com" else f"{host}{path}"
            cookie = request.headers.get("cookie")
            self.cookies_seen.append((f"{host}{path}", cookie))
            if key in self.protected and self.valid_session not in (cookie or ""):
                return httpx.Response(302, headers={"location": "/login"})
            if key not in self.pages:
                return httpx.Response(
                    404, headers={"content-type": "text/html"}, text=html("Not found")
                )
            status, headers, body = self.pages[key]
            content = body.encode() if isinstance(body, str) else body
            return httpx.Response(status, headers=headers, content=content)
        finally:
            self.inflight -= 1
            self._per_host[host] -= 1


class MemoryStore:
    def __init__(self) -> None:
        self.pages: dict[str, PageRecord] = {}
        self.browser: dict[str, BrowserResult] = {}
        self.stages: list[str] = []

    async def save_browser_result(self, url: str, result: BrowserResult) -> None:
        assert url in self.pages, "a browser result must merge into a saved page"
        self.browser[url] = result

    async def save_page(self, record: PageRecord) -> None:
        self.pages[record.url] = record

    async def add_source(self, url: str, source: str) -> None:
        if url in self.pages and source not in self.pages[url].sources:
            self.pages[url].sources.append(source)

    async def save_progress(self, stage: str, counters: Counters) -> None:
        if not self.stages or self.stages[-1] != stage:
            self.stages.append(stage)

    def by_path(self, path: str) -> PageRecord:
        return self.pages[f"{ORIGIN}{path}"]


async def public_resolver(host: str, port: int) -> list[str]:
    return [PUBLIC_IP]


def fast_settings(**overrides: object) -> DiscoverySettings:
    base = {"min_gap_seconds": 0.0, "retry_backoff": (0.0, 0.0)}
    base.update(overrides)
    return DiscoverySettings(**base)  # type: ignore[arg-type]


def build(
    site: FakeSite,
    *,
    settings: DiscoverySettings | None = None,
    start: str = f"{ORIGIN}/",
    auth_method: str = "none",
    login_url: str | None = None,
    domains: tuple[str, ...] = ("example.com",),
    resolver=public_resolver,
    clock=time.monotonic,
    fallback: FallbackHandler | None = None,
    session=None,
    login_page=None,
) -> tuple[Coordinator, MemoryStore, HttpFetcher]:
    settings = settings or fast_settings()
    guard = NetGuard(domains, start, settings.allowed_private_cidrs, resolver=resolver)
    fetcher = HttpFetcher(settings, guard, transport=httpx.MockTransport(site.handler))
    store = MemoryStore()
    coordinator = Coordinator(
        start_url=start,
        login_url=login_url,
        auth_method=auth_method,
        settings=settings,
        guard=guard,
        fetcher=fetcher,
        store=store,
        fallback=fallback or RecordOnlyFallback(),
        session=session,
        login_page=login_page,
        clock=clock,
    )
    return coordinator, store, fetcher
