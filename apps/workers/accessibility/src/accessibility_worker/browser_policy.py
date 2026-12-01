"""The one request policy for all browser traffic.

Every place browser traffic can be stopped calls `decide()`: Playwright
routing (every HTTP(S) request from every page, frame, popup and worker in
the context), WebSocket routing, and `render()`'s own check of the URL it is
about to open and the URL it ended on. There is no second rulebook.

The egress proxy (`egress_proxy.py`) then enforces address and port for every
connection whatever its kind; each layer checks every request.

| kind                | CRAWL                       | SIGN_IN (sign-in pages only) |
|---------------------|-----------------------------|------------------------------|
| navigation_main     | GET, app origin             | GET/POST, approved domain    |
| navigation_subframe | GET, any host               | GET/POST, approved domain    |
| subresource         | GET/HEAD, any host          | GET/HEAD, any host           |
| script_request      | GET/HEAD, any host          | + POST to an approved domain |
| websocket           | app origin                  | approved domain              |
| PUT/PATCH/DELETE/OPTIONS/other | deny             | deny                         |

POST outside the sign-in window is denied: a page's scripts sending data
while it loads could change the application just by the page being opened,
and discovery must be read-only. Those pages are flagged `post_blocked`.
"""

from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit, urlunsplit

from accessibility_worker.net_guard import Blocked, NetGuard


class Kind(StrEnum):
    NAVIGATION_MAIN = "navigation_main"
    NAVIGATION_SUBFRAME = "navigation_subframe"
    SUBRESOURCE = "subresource"
    SCRIPT_REQUEST = "script_request"
    WEBSOCKET = "websocket"


class Phase(StrEnum):
    CRAWL = "crawl"
    SIGN_IN = "sign_in"


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    reason: str = "allowed"


ALLOW = Verdict(True)
_READ = frozenset({"GET", "HEAD"})
_SCRIPT_KINDS = frozenset({"xhr", "fetch", "eventsource", "ping", "beacon"})


def kind_of(resource_type: str, is_navigation: bool, is_main_frame: bool) -> Kind:
    """Map a Playwright request to a policy kind."""
    if is_navigation:
        return Kind.NAVIGATION_MAIN if is_main_frame else Kind.NAVIGATION_SUBFRAME
    if resource_type == "websocket":
        return Kind.WEBSOCKET
    if resource_type in _SCRIPT_KINDS:
        return Kind.SCRIPT_REQUEST
    return Kind.SUBRESOURCE


def _as_http(url: str) -> str | None:
    """ws/wss → http/https so the same domain/origin checks apply."""
    parts = urlsplit(url)
    scheme = {"ws": "http", "wss": "https", "http": "http", "https": "https"}.get(parts.scheme)
    if scheme is None:
        return None
    return urlunsplit((scheme, parts.netloc, parts.path, parts.query, ""))


def _check(guard: NetGuard, url: str, *, same_origin: bool) -> str | None:
    """None when allowed; otherwise the reason."""
    try:
        guard.check_url(url, same_origin=same_origin)
    except Blocked as blocked:
        return "off_origin" if blocked.code == "blocked_redirect" else blocked.code
    return None


def decide(
    guard: NetGuard,
    kind: Kind,
    method: str,
    url: str,
    *,
    phase: Phase,
    from_sign_in_page: bool,
) -> Verdict:
    method = method.upper()
    http_url = _as_http(url)
    if http_url is None:
        return Verdict(False, "scheme")
    signing_in = phase is Phase.SIGN_IN and from_sign_in_page

    if kind is Kind.WEBSOCKET:
        reason = _check(guard, http_url, same_origin=not signing_in)
        return ALLOW if reason is None else Verdict(False, reason)

    if method == "POST":
        if not signing_in or kind is Kind.SUBRESOURCE:
            return Verdict(False, "post_blocked")
        reason = _check(guard, http_url, same_origin=False)
        return ALLOW if reason is None else Verdict(False, reason)
    if method not in _READ:
        return Verdict(False, "method")
    if kind in (Kind.NAVIGATION_MAIN, Kind.NAVIGATION_SUBFRAME) and method != "GET":
        return Verdict(False, "method")

    if kind is Kind.NAVIGATION_MAIN:
        # The crawl stays on the application's origin; sign-in may pass
        # through other approved domains (an identity provider).
        reason = _check(guard, http_url, same_origin=not signing_in)
        return ALLOW if reason is None else Verdict(False, reason)
    if kind is Kind.NAVIGATION_SUBFRAME and signing_in:
        reason = _check(guard, http_url, same_origin=False)
        return ALLOW if reason is None else Verdict(False, reason)
    # Subframes, subresources and scripts' reads may use any host (CDNs,
    # embeds); the egress proxy checks the address of every one.
    return ALLOW
