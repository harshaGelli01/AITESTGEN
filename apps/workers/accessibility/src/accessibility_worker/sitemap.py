"""robots.txt `Sitemap:` lines, else `/sitemap.xml`; sitemap indexes up to
`sitemap_max_depth` levels, at most `sitemap_max_files` files of at most
`sitemap_max_bytes` each, `.gz` supported. Only same-origin entries are kept
(the caller checks approval through `NetGuard` again before visiting).

robots.txt `Disallow` is deliberately not applied: it addresses search
engines, and this is the owner's own, approved application.

XML is parsed with the standard library only after the size check; expat
resolves no external entities and caps entity expansion.
"""

import gzip
import io
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from accessibility_worker.http_fetcher import HttpFetcher
from accessibility_worker.settings import DiscoverySettings
from accessibility_worker.urls import normalize, same_origin

logger = logging.getLogger(__name__)


@dataclass
class SitemapResult:
    urls: list[str] = field(default_factory=list)
    # A sitemap was named or tried but couldn't be read (shown as a limitation).
    unreadable: bool = False


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _decompress(body: bytes, limit: int) -> bytes | None:
    if body[:2] != b"\x1f\x8b":
        return body
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as gz:
            data = gz.read(limit + 1)
    except OSError, EOFError:
        return None
    return data if len(data) <= limit else None


def parse_sitemap(xml: bytes) -> tuple[list[str], list[str]]:
    """(page URLs, child sitemap URLs) of one sitemap or sitemap index."""
    root = ET.fromstring(xml)
    pages: list[str] = []
    children: list[str] = []
    kind = _local(root.tag)
    for entry in root:
        loc = next((child.text for child in entry if _local(child.tag) == "loc"), None)
        if not loc:
            continue
        (children if kind == "sitemapindex" else pages).append(loc.strip())
    return pages, children


async def read_sitemaps(
    fetcher: HttpFetcher, start_url: str, settings: DiscoverySettings
) -> SitemapResult:
    result = SitemapResult()
    named: list[str] = []
    robots = await fetcher.fetch(
        normalize("/robots.txt", start_url) or start_url, max_bytes=512 * 1024
    )
    if robots.ok:
        for line in robots.body.decode("utf-8", "replace").splitlines():
            key, _, value = line.partition(":")
            if key.strip().lower() == "sitemap":
                target = normalize(value.strip(), start_url)
                if target and same_origin(target, start_url):
                    named.append(target)
    fallback = not named
    queue = [
        (url, 0)
        for url in dict.fromkeys(named or [normalize("/sitemap.xml", start_url) or start_url])
    ]
    seen: set[str] = set()
    files = 0
    while queue and files < settings.sitemap_max_files:
        url, depth = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        files += 1
        response = await fetcher.fetch(url, max_bytes=settings.sitemap_max_bytes)
        if not response.ok:
            # A missing /sitemap.xml that nobody named is normal, not a limitation.
            if not (fallback and response.status == 404):
                result.unreadable = True
            continue
        body = _decompress(response.body, settings.sitemap_max_bytes)
        try:
            if body is None:
                raise ValueError("bad gzip")
            pages, children = parse_sitemap(body)
        except ET.ParseError, ValueError:
            # A soft-404 HTML page at /sitemap.xml isn't a broken sitemap either.
            if not (fallback and response.is_html):
                result.unreadable = True
            continue
        for page in pages:
            target = normalize(page, url)
            if target and same_origin(target, start_url):
                result.urls.append(target)
        if depth < settings.sitemap_max_depth:
            for child in children:
                target = normalize(child, url)
                if target and same_origin(target, start_url):
                    queue.append((target, depth + 1))
    result.urls = list(dict.fromkeys(result.urls))
    logger.info("sitemap: %d urls from %d files", len(result.urls), files)
    return result
