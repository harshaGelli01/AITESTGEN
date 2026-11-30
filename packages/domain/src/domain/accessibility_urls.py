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


def normalize_page_url(url: str, base: str | None = None) -> str | None:
    """Absolute, comparable http(s) URL, or None for anything not crawlable.
    Drops the fragment, default port and tracking parameters; lowercases the
    scheme and host; sorts the query; keeps the path (and its trailing slash)
    as served."""
    raw = (url or "").strip()
    if not raw or raw.lower().startswith(_SKIPPED_SCHEMES) or raw.startswith("#"):
        return None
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
    return urlunsplit((scheme, netloc, parts.path or "/", query, ""))


def page_url_pattern(url: str) -> str:
    """The URL with id-like path segments as `{id}` — groups `/orders/17` and
    `/orders/18`. For grouping and crawl priority only; nothing is dropped by
    pattern."""
    parts = urlsplit(url)
    segments = ["{id}" if _ID_SEGMENT.match(s) else s for s in parts.path.split("/")]
    query_keys = sorted({k for k, _ in parse_qsl(parts.query, keep_blank_values=True)})
    pattern = "/".join(segments)
    return pattern + ("?" + "&".join(f"{k}=" for k in query_keys) if query_keys else "")
