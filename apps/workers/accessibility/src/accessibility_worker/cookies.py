"""Which signed-in browser cookies go with an HTTP request.

After sign-in, the browser's cookies are copied (in memory only) so the HTTP
crawler can read signed-in pages too. httpx's own cookie jar can't be used:
requests go to the pinned IP, so the jar would file cookies under the IP.
Instead the `Cookie` header is built per request from the *logical* URL with
the RFC 6265 rules: domain, path, secure flag, expiry. The fetcher only asks
for URLs on the application's own origin.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit


def _domain_matches(host: str, cookie_domain: str) -> bool:
    if cookie_domain.startswith("."):  # a domain cookie: the domain and its subdomains
        domain = cookie_domain[1:]
        return host == domain or host.endswith("." + domain)
    return host == cookie_domain  # host-only


def _path_matches(path: str, cookie_path: str) -> bool:
    cookie_path = cookie_path or "/"
    if path == cookie_path:
        return True
    if not path.startswith(cookie_path):
        return False
    return cookie_path.endswith("/") or path[len(cookie_path)] == "/"


def cookie_header(
    cookies: Sequence[Mapping[str, Any]], url: str, now: float | None = None
) -> str | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    now = time.time() if now is None else now
    pairs: list[tuple[int, str]] = []
    for cookie in cookies:
        domain = str(cookie.get("domain", "")).lower()
        if not domain or not _domain_matches(host, domain):
            continue
        if not _path_matches(path, str(cookie.get("path") or "/")):
            continue
        if cookie.get("secure") and parts.scheme != "https":
            continue
        expires = cookie.get("expires", -1)
        if expires not in (None, -1) and float(expires) <= now:
            continue
        cookie_path = str(cookie.get("path") or "/")
        pairs.append((len(cookie_path), f"{cookie['name']}={cookie['value']}"))
    if not pairs:
        return None
    pairs.sort(key=lambda item: -item[0])  # longer paths first, as browsers send them
    return "; ".join(pair for _, pair in pairs)


def matcher(cookies: Sequence[Mapping[str, Any]]) -> Callable[[str], str | None]:
    snapshot = [dict(c) for c in cookies]
    return lambda url: cookie_header(snapshot, url)
