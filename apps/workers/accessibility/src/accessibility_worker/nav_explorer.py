"""Safe click-based navigation: find pages behind menus that only work when
clicked (`href="javascript:void(0)"`, click handlers, tabs, dropdowns).

Only navigation controls are clicked — controls inside a navigation area
(nav, menubar, menu, tab list, sidebar, header) and never inside a form,
table, grid or pagination. Anything labelled like an action (sign out,
delete, save, submit, approve, cancel, …) is skipped and counted. Clicking
happens in the guarded browser under the crawl's request policy, so a click
still can't POST, submit a form, leave the application's origin, open a
popup that stays, or reach a blocked address.

After each click: a changed URL is a page found (handed to the normal
pipeline: normalised, deduplicated, grouped) and the source page is opened
again; an unchanged URL means a dropdown or panel opened, and items it
revealed are explored next.

Loops are prevented by remembering what was clicked for the whole run:
a menu item by its label (menus repeat on every page), a tab by its page and
label. ponytail: a menu label that leads somewhere different depending on
the page it's clicked on is only followed from the first page; a fuller
version would key menu items by the menu's position as well.
"""

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from accessibility_worker.urls import is_destructive, normalize, path_for_log, url_pattern

logger = logging.getLogger(__name__)

# Labels that are actions, not navigation — never clicked. Checked as words,
# on top of the shared sign-out/destructive rules (`urls.is_destructive`).
_ACTION_WORDS = re.compile(
    r"\b(log\s*-?\s*out|log\s*off|sign\s*-?\s*out|sign\s*off|delete|remove|destroy|erase|"
    r"submit|save|approve|reject|decline|cancel|confirm|send|pay|purchase|buy|checkout|"
    r"order\s+now|place\s+order|transfer|withdraw|deposit\s+now|create|new|add|edit|update|"
    r"upload|import|download|export|print|reset|clear|archive|close\s+account|deactivate|"
    r"unsubscribe|accept|agree|book|refund|void|terminate)\b",
    re.IGNORECASE,
)

_COLLECT = """
() => {
  const SCOPES = 'nav,[role=navigation],[role=menubar],[role=menu],[role=tablist],header,aside,'
    + '[class*="nav" i],[class*="menu" i],[class*="sidebar" i],[class*="tabs" i]';
  const CONTROLS = 'a,[role=menuitem],[role=tab],[role=link],button,li[onclick],[ng-click],[data-ng-click]';
  const AVOID = 'form,table,[role=grid],[role=dialog],[class*="pagination" i],[aria-label*="pagination" i],[class*="pager" i]';
  const realHref = (el) => {
    if (el.tagName !== 'A') return false;
    const h = (el.getAttribute('href') || '').trim();
    return h !== '' && h !== '#' && !h.toLowerCase().startsWith('javascript:');
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  document.querySelectorAll('[data-a11y-nav]').forEach((el) => el.removeAttribute('data-a11y-nav'));
  const seen = new Set();
  const out = [];
  for (const scope of document.querySelectorAll(SCOPES)) {
    for (const el of scope.querySelectorAll(CONTROLS)) {
      if (seen.has(el)) continue;
      seen.add(el);
      if (realHref(el)) continue;                       // followed as a link already
      if (el.closest(AVOID)) continue;
      if (el.matches(':disabled,[aria-disabled="true"]')) continue;
      if (el.querySelector(CONTROLS)) continue;         // the innermost control only
      if (!visible(el)) continue;
      const label = ((el.getAttribute('aria-label') || el.innerText || el.title || '')
        .replace(/\\s+/g, ' ').trim()).slice(0, 80);
      if (!label) continue;
      const id = String(out.length);
      el.setAttribute('data-a11y-nav', id);
      out.push({ id, label, tab: el.getAttribute('role') === 'tab' || !!el.closest('[role=tablist]') });
      if (out.length >= 80) return out;
    }
  }
  return out;
}
"""


def is_action_label(label: str) -> bool:
    return bool(_ACTION_WORDS.search(label)) or is_destructive(label, "")


@dataclass
class NavMemory:
    """What has been clicked during the run (shared by every page)."""

    clicked: set[str] = field(default_factory=set)
    actions_skipped: set[str] = field(default_factory=set)
    clicks: int = 0


@dataclass
class NavResult:
    urls: list[str] = field(default_factory=list)
    actions_skipped: int = 0  # new action-like items skipped on this page
    unexplored: int = 0  # safe items left when a limit stopped exploring


def _same_page(a: str, b: str) -> bool:
    return (normalize(a) or a) == (normalize(b) or b)


async def explore(
    page: Page,
    source_url: str,
    memory: NavMemory,
    *,
    max_clicks_per_page: int,
    max_clicks_per_run: int,
    max_seconds: float,
    nav_timeout: float,
    is_login_url: Callable[[str], bool] = lambda url: False,
) -> NavResult:
    result = NavResult()
    deadline = time.monotonic() + max_seconds
    clicks_here = 0
    pattern = url_pattern(source_url)

    def key(item: dict) -> str:
        label = item["label"].lower()
        return f"tab:{pattern}:{label}" if item["tab"] else f"nav:{label}"

    while True:
        try:
            items: list[dict] = await page.evaluate(_COLLECT)
        except PlaywrightError:
            break
        pending = []
        for item in items:
            k = key(item)
            if k in memory.clicked:
                continue
            if is_action_label(item["label"]):
                memory.clicked.add(k)
                if item["label"].lower() not in memory.actions_skipped:
                    memory.actions_skipped.add(item["label"].lower())
                    result.actions_skipped += 1
                continue
            pending.append(item)
        if not pending:
            break
        if (
            clicks_here >= max_clicks_per_page
            or memory.clicks >= max_clicks_per_run
            or time.monotonic() >= deadline
        ):
            result.unexplored += len(pending)
            break

        item = pending[0]
        memory.clicked.add(key(item))
        memory.clicks += 1
        clicks_here += 1
        before = page.url
        try:
            await page.locator(f'[data-a11y-nav="{item["id"]}"]').click(
                timeout=3000, no_wait_after=True
            )
        except PlaywrightError:
            result.unexplored += 1
            await _reopen(page, source_url, nav_timeout)
            continue
        after = await _settled_url(page, before)
        if _same_page(after, before):
            continue  # a dropdown or panel opened: its items are collected next round
        if not is_login_url(after):
            result.urls.append(after)
            logger.info("menu item led to %s", path_for_log(after))
        await _reopen(page, source_url, nav_timeout)
    return result


async def _settled_url(page: Page, before: str) -> str:
    for _ in range(25):  # up to ~2.5 s for the click to change the URL
        if page.url != before:
            break
        await asyncio.sleep(0.1)
    with contextlib.suppress(PlaywrightTimeoutError, PlaywrightError):
        await page.wait_for_load_state("domcontentloaded", timeout=5000)
    return page.url


async def _reopen(page: Page, url: str, nav_timeout: float) -> None:
    with contextlib.suppress(PlaywrightError):
        await page.goto(url, wait_until="domcontentloaded", timeout=nav_timeout * 1000)
        with contextlib.suppress(PlaywrightTimeoutError):
            await page.wait_for_load_state("networkidle", timeout=2000)
