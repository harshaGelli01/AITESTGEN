"""Page URL rules shared by the Accessibility API and its discovery worker:
one normalisation (so the same page is always the same row) and one
grouping pattern."""

import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}
_TRACKING = re.compile(r"^(utm_.*|gclid|fbclid)$", re.IGNORECASE)
_SKIPPED_SCHEMES = ("mailto:", "tel:", "javascript:", "data:", "ftp:", "file:", "blob:")

_ID_SEGMENT = re.compile(
    r"^(\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,}|"
    r"(?=[^/]*\d)[a-z0-9]+(?:-[a-z0-9]+)+)$",
    re.IGNORECASE,
)


def hash_route(fragment: str) -> str:
    """The route in a hash-routed app's fragment (`#/Accounts`, `#!/Accounts`)
    as `/Accounts`, or "" for an in-page anchor (`#section`) or the root
    route (`#/`). In a hash-routed app the route *is* the page."""
    if fragment.startswith("!/"):
        fragment = fragment[1:]
    if not fragment.startswith("/"):
        return ""
    route = fragment.rstrip("/")
    return route if route not in ("", "/") else ""


def normalize_page_url(url: str, base: str | None = None) -> str | None:
    """Absolute, comparable http(s) URL, or None for anything not crawlable.
    Drops default port and tracking parameters; lowercases the scheme and
    host; sorts the query; keeps the path (and its trailing slash) as served.
    The fragment is dropped unless it's a hash route (`#/Accounts`), which
    is a page of its own in a hash-routed app."""
    raw = (url or "").strip()
    if not raw or raw.lower().startswith(_SKIPPED_SCHEMES):
        return None
    if raw.startswith("#") and not hash_route(raw[1:]):
        return None  # an in-page anchor, not another page
    try:
        absolute = urljoin(base, raw) if base else raw
        parts = urlsplit(absolute)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    host = parts.hostname.lower().rstrip(".")
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = host if port in (None, _DEFAULT_PORTS[scheme]) else f"{host}:{port}"
    query = urlencode(
        sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not _TRACKING.match(k)
        )
    )
    route = hash_route(parts.fragment)
    return urlunsplit((scheme, netloc, parts.path or "/", query, "/" + route.lstrip("/") if route else ""))


def page_url_pattern(url: str) -> str:
    """The URL with id-like path segments as `{id}` — groups `/orders/17` and
    `/orders/18`. For grouping and crawl priority only; nothing is dropped by
    pattern."""
    parts = urlsplit(url)

    def shape(path: str, query: str) -> str:
        segments = ["{id}" if _ID_SEGMENT.match(s) else s for s in path.split("/")]
        keys = sorted({k for k, _ in parse_qsl(query, keep_blank_values=True)})
        return "/".join(segments) + ("?" + "&".join(f"{k}=" for k in keys) if keys else "")

    pattern = shape(parts.path, parts.query)
    route = hash_route(parts.fragment)
    if route:
        route_path, _, route_query = route.partition("?")
        pattern += "#" + shape(route_path, route_query)
    return pattern
