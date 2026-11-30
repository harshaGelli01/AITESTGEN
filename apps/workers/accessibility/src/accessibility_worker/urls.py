"""URL normalisation, grouping patterns, and the sign-out / destructive link
filter that runs before a link may enter the crawl queue."""

import re
from urllib.parse import urlsplit

from domain.accessibility_urls import normalize_page_url as normalize
from domain.accessibility_urls import page_url_pattern as url_pattern
from safety_classifier import classify

__all__ = ["is_destructive", "normalize", "origin", "path_for_log", "same_origin", "url_pattern"]

# Never followed, matched on the link text and on the URL path/query. Enough
# on its own: the shared safety classifier is a second opinion, not the gate.
_DESTRUCTIVE = re.compile(
    r"log[\s_-]?out|log[\s_-]?off|sign[\s_-]?out|sign[\s_-]?off|"
    r"\bdelete\b|\bremove\b|\bdestroy\b|\bunsubscribe\b|\bdeactivate\b|\breset\b|"
    r"cancel[\s_-]?subscription",
    re.IGNORECASE,
)


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def same_origin(a: str, b: str) -> bool:
    return origin(a) == origin(b)


def path_for_log(url: str) -> str:
    """What logs may show: the path, never the query (it can carry tokens)."""
    return urlsplit(url).path or "/"


def is_destructive(text: str, url: str) -> bool:
    """A sign-out or destructive link: never queued, never requested."""
    parts = urlsplit(url)
    target = f"{parts.path} {parts.query}"
    if _DESTRUCTIVE.search(text or "") or _DESTRUCTIVE.search(target):
        return True
    bucket, _ = classify(text or "")
    return bucket == "destructive"
