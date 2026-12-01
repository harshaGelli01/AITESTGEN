"""HTTP GET with every guard rail: `NetGuard` on each URL and each redirect
hop, connections pinned to the checked address, global and per-host
concurrency, a minimum gap between starts to one host, bounded retries,
timeouts and a body cap. Read-only: GET, never anything that changes state.
"""

import asyncio
import ipaddress
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

import httpx

from accessibility_worker.net_guard import Blocked, NetGuard
from accessibility_worker.settings import DiscoverySettings
from accessibility_worker.urls import normalize, path_for_log

logger = logging.getLogger(__name__)

_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_RETRY_STATUSES = frozenset({429, 502, 503, 504})
USER_AGENT = "VantageAccessibilityDiscovery/1.0"


@dataclass
class FetchResult:
    requested_url: str
    final_url: str
    status: int | None = None
    content_type: str = ""
    body: bytes = b""
    # Every URL redirected through, in order (not including `final_url`).
    redirects: list[str] = field(default_factory=list)
    # None on success; otherwise a strategy reason code:
    # network_error | blocked_address | blocked_redirect | too_large
    error_code: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error_code is None and self.status is not None and 200 <= self.status < 300

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type


class _HostGate:
    def __init__(self, limit: int) -> None:
        self.semaphore = asyncio.Semaphore(limit)
        self.lock = asyncio.Lock()
        self.last_start = 0.0


class HttpFetcher:
    def __init__(
        self,
        settings: DiscoverySettings,
        guard: NetGuard,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._guard = guard
        # Set after a successful sign-in: the `Cookie` header for a logical
        # URL. Only ever used for the application's own origin (checked per
        # request and per redirect hop); None keeps requests cookie-free.
        self.cookie_header: Callable[[str], str | None] | None = None
        self._global = asyncio.Semaphore(settings.concurrency)
        self._hosts: dict[str, _HostGate] = {}
        self._client = httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            timeout=httpx.Timeout(settings.read_timeout, connect=settings.connect_timeout),
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.5",
            },
            trust_env=False,  # no proxy from the environment: the guard must see the real target
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch(
        self, url: str, *, same_origin: bool = True, max_bytes: int | None = None
    ) -> FetchResult:
        result = FetchResult(requested_url=url, final_url=url)
        current = url
        for hop in range(self._settings.max_redirects + 1):
            try:
                host, port = self._guard.check_url(current, same_origin=same_origin)
                status, content_type, location, body, too_large = await self._get(
                    current, host, port, max_bytes
                )
            except Blocked as blocked:
                # A hop after the first that's refused is a blocked redirect;
                # the target is never requested.
                code = (
                    blocked.code
                    if hop == 0 or blocked.code == "network_error"
                    else "blocked_redirect"
                )
                result.error_code, result.error = code, str(blocked)
                return result
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                result.error_code, result.error = "network_error", type(exc).__name__
                return result
            result.final_url, result.status, result.content_type = current, status, content_type
            if status in _REDIRECTS and location:
                target = normalize(location, current)
                if target is None:
                    result.error_code, result.error = (
                        "blocked_redirect",
                        "redirect to a non-web address",
                    )
                    return result
                result.redirects.append(current)
                current = target
                continue
            if too_large:
                result.error_code, result.error = "too_large", "response is larger than the limit"
                return result
            result.body = body
            return result
        result.error_code, result.error = "network_error", "too many redirects"
        return result

    async def _gate(self, host: str) -> _HostGate:
        gate = self._hosts.get(host)
        if gate is None:
            gate = self._hosts[host] = _HostGate(self._settings.per_host)
        return gate

    async def _get(
        self, url: str, host: str, port: int, max_bytes: int | None
    ) -> tuple[int, str, str | None, bytes, bool]:
        attempts = 1 + len(self._settings.retry_backoff)
        for attempt in range(attempts):
            last = attempt == attempts - 1
            try:
                status, headers, body, too_large = await self._attempt(url, host, port, max_bytes)
            except httpx.ConnectError, httpx.TimeoutException:
                if last:
                    raise
                await asyncio.sleep(self._settings.retry_backoff[attempt])
                continue
            if status in _RETRY_STATUSES and not last:
                await asyncio.sleep(self._retry_wait(headers, attempt))
                continue
            return (
                status,
                headers.get("content-type", "").lower(),
                headers.get("location"),
                body,
                too_large,
            )
        raise AssertionError("unreachable")

    def _retry_wait(self, headers: httpx.Headers, attempt: int) -> float:
        wait = self._settings.retry_backoff[attempt]
        raw = headers.get("retry-after")
        if raw and raw.strip().isdigit():
            wait = max(wait, min(float(raw.strip()), self._settings.retry_after_max_seconds))
        return wait

    async def _attempt(
        self, url: str, host: str, port: int, max_bytes: int | None
    ) -> tuple[int, httpx.Headers, bytes, bool]:
        limit = max_bytes or self._settings.max_body_bytes
        gate = await self._gate(host)
        async with self._global, gate.semaphore:
            async with gate.lock:
                wait = gate.last_start + self._settings.min_gap_seconds - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                gate.last_start = time.monotonic()
            address = await self._guard.resolve_and_check(host, port)
            request = self._pinned_request(url, host, port, address)
            logger.info("GET %s", path_for_log(url))
            response = await self._client.send(request, stream=True)
            try:
                chunks: list[bytes] = []
                size = 0
                too_large = False
                if response.status_code not in _REDIRECTS:
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > limit:
                            too_large = True
                            break
                        chunks.append(chunk)
                return response.status_code, response.headers, b"".join(chunks), too_large
            finally:
                await response.aclose()

    def _pinned_request(self, url: str, host: str, port: int, address: str) -> httpx.Request:
        """The request goes to the checked address; `Host` and TLS SNI /
        certificate verification still use the real hostname."""
        parts = urlsplit(url)
        ip = ipaddress.ip_address(address)
        ip_host = f"[{ip}]" if ip.version == 6 else str(ip)
        default = 443 if parts.scheme == "https" else 80
        netloc = ip_host if port == default else f"{ip_host}:{port}"
        pinned = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
        host_header = host if port == default else f"{host}:{port}"
        extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
        headers = {"Host": host_header}
        cookie = self._cookie_for(url)
        if cookie:
            headers["Cookie"] = cookie
        return self._client.build_request("GET", pinned, headers=headers, extensions=extensions)

    def _cookie_for(self, url: str) -> str | None:
        if self.cookie_header is None:
            return None
        try:
            self._guard.check_url(url, same_origin=True)
        except Blocked:
            return None  # never send the session anywhere but the app's origin
        return self.cookie_header(url)
