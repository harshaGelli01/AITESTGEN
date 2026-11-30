"""What one HTML response says about itself — `PageSignals` for the Discovery
Strategy Manager, plus its title and links.

ponytail: the standard library's `html.parser`, not `selectolax` as planned —
no new third-party dependency (its Python 3.14 wheels couldn't be confirmed),
and it is fast enough for at most ~100 pages of 5 MB per run. Swap in
selectolax/lxml behind this same `extract()` if profiling ever shows parsing
as the bottleneck.
"""

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin

_SKIP_TEXT = frozenset({"script", "style", "noscript", "template", "svg", "head", "title"})
_MOUNT_IDS = frozenset({"root", "app", "__next", "__nuxt", "___gatsby"})
_VOID = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)
_JS_REQUIRED = re.compile(
    r"(enable|requires?|need)\W+(\w+\W+){0,3}javascript|javascript\W+(\w+\W+){0,3}(required|enabled?)",
    re.I,
)
_REFRESH_URL = re.compile(r"url\s*=\s*['\"]?([^'\"\s;]+)", re.I)


@dataclass
class Link:
    href: str
    text: str


@dataclass
class PageSignals:
    status: int | None = None
    content_type: str = ""
    final_url: str = ""
    redirected_to_login: bool = False
    title: str | None = None
    visible_text_chars: int = 0
    internal_links: int = 0
    nav_present: bool = False
    nav_href_links: int = 0
    nav_hrefless_items: int = 0
    mount_text_chars: int | None = None
    noscript_js_required: bool = False
    inline_script_chars: int = 0
    login_form: bool = False
    meta_refresh_target: str | None = None
    meta_refresh_only: bool = False
    links: list[Link] = field(default_factory=list)


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        # One entry per open element: (tag, opened nav, opened mount, opened anchor).
        self.stack: list[tuple[str, bool, bool, bool]] = []
        self.skip_depth = 0
        self.nav_depth = 0
        self.text_chars = 0
        self.title_parts: list[str] = []
        self.in_title = 0
        self.noscript_text: list[str] = []
        self.in_noscript = 0
        self.in_script = 0
        self.script_chars = 0
        self.mount_open = 0
        self.mount_chars: list[int] = []
        self.anchor: tuple[str, list[str]] | None = None
        self.links: list[Link] = []
        self.nav_present = False
        self.nav_href_links = 0
        self.nav_hrefless = 0
        self.login_form = False
        self.base_href: str | None = None
        self.refresh: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "base" and a.get("href") and self.base_href is None:
            self.base_href = a["href"]
        if tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            match = _REFRESH_URL.search(a.get("content", ""))
            self.refresh = match.group(1) if match else ""
        if tag == "input" and a.get("type", "").lower() == "password":
            self.login_form = True
        if self.nav_depth and tag == "input" and a.get("type", "").lower() in ("button", "submit"):
            self.nav_hrefless += 1
        if tag in _VOID:
            return
        if tag in _SKIP_TEXT:
            self.skip_depth += 1
        self.in_title += tag == "title"
        self.in_noscript += tag == "noscript"
        self.in_script += tag == "script"
        is_nav = tag in ("nav", "header", "menu") or a.get("role") == "navigation"
        if is_nav:
            self.nav_present = True
            self.nav_depth += 1
        is_mount = a.get("id") in _MOUNT_IDS or tag == "app-root" or "ng-version" in a
        if is_mount:
            if self.mount_open == 0:
                self.mount_chars.append(0)
            self.mount_open += 1
        is_anchor = tag == "a" and self.anchor is None
        if is_anchor:
            href = a.get("href", "").strip()
            self.anchor = (href, [])
            if self.nav_depth:
                if href and href != "#" and not href.lower().startswith("javascript:"):
                    self.nav_href_links += 1
                else:
                    self.nav_hrefless += 1
        elif self.nav_depth and (
            tag == "button" or "onclick" in a or "routerlink" in a or "ng-click" in a
        ):
            self.nav_hrefless += 1
        self.stack.append((tag, is_nav, is_mount, is_anchor))

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID or all(entry[0] != tag for entry in self.stack):
            return
        while self.stack:
            top, was_nav, was_mount, was_anchor = self.stack.pop()
            if top in _SKIP_TEXT:
                self.skip_depth -= 1
            self.in_title -= top == "title"
            self.in_noscript -= top == "noscript"
            self.in_script -= top == "script"
            if was_nav:
                self.nav_depth -= 1
            if was_mount:
                self.mount_open -= 1
            if was_anchor and self.anchor is not None:
                href, parts = self.anchor
                if href:
                    self.links.append(Link(href, " ".join("".join(parts).split())))
                self.anchor = None
            if top == tag:
                break

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.in_script:
            self.script_chars += len(data)
        if self.in_noscript:
            self.noscript_text.append(data)
        if self.anchor is not None:
            self.anchor[1].append(data)
        if self.skip_depth:
            return
        chars = len("".join(data.split()))
        self.text_chars += chars
        if self.mount_open:
            self.mount_chars[-1] += chars


def extract(html: str, *, base_url: str) -> tuple[PageSignals, str]:
    """Signals and links of one page, and the URL relative links resolve
    against (`<base href>` when present)."""
    parser = _Parser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # malformed markup: keep whatever was read
        pass
    title = " ".join("".join(parser.title_parts).split()) or None
    signals = PageSignals(
        title=title[:300] if title else None,
        visible_text_chars=parser.text_chars,
        nav_present=parser.nav_present,
        nav_href_links=parser.nav_href_links,
        nav_hrefless_items=parser.nav_hrefless,
        noscript_js_required=bool(_JS_REQUIRED.search(" ".join(parser.noscript_text))),
        inline_script_chars=parser.script_chars,
        login_form=parser.login_form,
        meta_refresh_target=parser.refresh or None,
        links=parser.links,
    )
    # The most text any SPA mount point holds; None when the page has none.
    signals.mount_text_chars = max(parser.mount_chars) if parser.mount_chars else None
    signals.meta_refresh_only = parser.refresh is not None and not parser.links
    base = urljoin(base_url, parser.base_href) if parser.base_href else base_url
    return signals, base
