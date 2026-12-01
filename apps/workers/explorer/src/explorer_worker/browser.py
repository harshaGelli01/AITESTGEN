"""Explorer's eyes and hands: a thin Playwright layer that opens the app,
signs in, reads what's on screen, and notices health problems (crashes,
server errors, background errors, slow loads) while it goes."""

import asyncio
import contextlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    ViewportSize,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from explorer_worker.screen_guard import clear_guard, guard_screen
from explorer_worker.sense import (
    CONTINUE_LIKE,
    RESUME_LABEL,
    START_FRESH,
    app_root,
    date_format_hint,
    date_variants,
    inside_app,
    looks_final,
    resolve_relative,
)

VIEWPORT = ViewportSize(width=1440, height=900)

# The app's own files that don't change between windows (scripts, styles,
# fonts, images), kept once per worker and served to every new window. Each
# window is still brand new — no cookies, storage or saved progress carried
# over, like an exported test's — it just doesn't download the same bundles
# again (measured: 12-15s per window cold, 1.5s warm). Pages and data calls
# always go to the app. ponytail: in-memory, capped; a deploy mid-run is
# picked up when an entry expires.
STATIC_KINDS = {"script", "stylesheet", "font", "image"}
STATIC_CACHE_SECONDS = 30 * 60
STATIC_CACHE_BYTES = 300 * 1024 * 1024
_STATIC: dict[str, tuple[float, int, dict[str, str], bytes]] = {}
# Describe the body as it was received; ours is already decoded.
_DROP_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}


def cacheable(method: str, kind: str, status: int, headers: dict[str, str]) -> bool:
    return (
        method == "GET"
        and kind in STATIC_KINDS
        and status == 200
        and "no-store" not in headers.get("cache-control", "").lower()
    )


async def _serve_static(route: Any) -> None:
    request = route.request
    if request.method != "GET" or request.resource_type not in STATIC_KINDS:
        await route.continue_()
        return
    hit = _STATIC.get(request.url)
    if hit is not None and time.monotonic() - hit[0] < STATIC_CACHE_SECONDS:
        await route.fulfill(status=hit[1], headers=hit[2], body=hit[3])
        return
    try:
        response = await route.fetch()
        body = await response.body()
    except PlaywrightError:
        await route.continue_()  # let the browser load it (and fail) as usual
        return
    headers = {k: v for k, v in response.headers.items() if k.lower() not in _DROP_HEADERS}
    if cacheable(request.method, request.resource_type, response.status, response.headers):
        if sum(len(entry[3]) for entry in _STATIC.values()) + len(body) <= STATIC_CACHE_BYTES:
            _STATIC[request.url] = (time.monotonic(), response.status, headers, body)
    await route.fulfill(status=response.status, headers=headers, body=body)
SLOW_LOAD_MS = 6000
# The accessibility snapshot kept per look (a long table is cut, not the form).
ARIA_CHARS = 8000

# Reads the screen in one round trip. Elements a user could navigate with
# that aren't plain <a href> links (menu items, tabs, JS-driven links) are
# collected separately as `nav_items` — single-page apps hide most of their
# navigation there.
# One step of picking a date in whatever calendar popup is open: "picked"
# (clicked the day), "moved" (stepped a month toward it) or "none" (no
# calendar on screen). Framework-agnostic: finds the popup by role/class
# words, reads the month name + year it shows, uses its arrow buttons (or its
# year grid for far dates) and day cells. ponytail: English month names only — add locales when a
# non-English app turns up.
_CALENDAR_JS = r"""
({year, month, day}) => {
  const MONTHS = ['january','february','march','april','may','june','july','august','september','october','november','december'];
  const visible = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const txt = (e) => (e.innerText || '').trim();
  const lower = (e) => txt(e).toLowerCase();
  const cellsOf = (root, test) => [...root.querySelectorAll('button, td, [role=gridcell], span, a')]
    .filter((e) => visible(e) && test(txt(e)));
  const isDay = (t) => /^[0-9]{1,2}$/.test(t);
  const isYear = (t) => /^(19|20)[0-9]{2}$/.test(t);
  const isMonth = (t) => MONTHS.some((m) => t.toLowerCase() === m || t.toLowerCase().replace('.', '') === m.slice(0, 3));
  const innermost = (cells) => cells.filter((e) => !cells.some((o) => o !== e && e.contains(o)));
  // Marked for a real mouse click by the caller: pickers listen on the
  // innermost element, and synthetic clicks are often ignored.
  const mark = (e, outcome) => {
    document.querySelectorAll('[data-explorer-pick]').forEach((x) => x.removeAttribute('data-explorer-pick'));
    e.setAttribute('data-explorer-pick', '1');
    return outcome;
  };
  // Month words matched with plain character classes, not backslash escapes
  // (escapes inside a JS string built from Python were silently mangled once).
  const monthAt = (t, m) => t.search(new RegExp('(^|[^a-z])(' + m + '|' + m.slice(0, 3) + ')([^a-z]|$)'));
  const yearIn = (t) => { const y = t.match(/(19|20)[0-9]{2}/); return y ? Number(y[0]) : null; };
  const view = (e) => {
    if (innermost(cellsOf(e, isDay)).length >= 28) return 'days';
    if (innermost(cellsOf(e, isMonth)).length >= 12) return 'months';
    if (innermost(cellsOf(e, isYear)).length >= 9) return 'years';
    return null;
  };
  const popups = [...document.querySelectorAll('[role=dialog], [role=grid], [role=application], [class*=picker], [class*=calendar], [class*=Picker], [class*=Calendar]')]
    .filter((e) => visible(e) && view(e) && yearIn(lower(e)) !== null);
  if (!popups.length) return 'none';
  const pop = popups.reduce((a, b) => (txt(b).length < txt(a).length ? b : a));
  const shown = view(pop);
  const text = lower(pop);
  const arrow = (forward) => {
    const want = forward ? /(next|forward|›|»|>|right)/i : /(prev|back|‹|«|<|left)/i;
    const buttons = [...pop.querySelectorAll('button, [role=button], a')].filter(visible);
    const named = buttons.find((b) => want.test([b.getAttribute('aria-label'), b.getAttribute('title'), b.innerText, String(b.className || '')].join(' ')));
    const bare = buttons.filter((b) => !txt(b));
    return named || (forward ? bare[bare.length - 1] : bare[0]);
  };
  // The header's year (or "Month Year") button zooms out to a year grid.
  const title = () => {
    const heads = [...pop.querySelectorAll('button, [role=button], a, th')].filter((e) => visible(e) && yearIn(lower(e)) !== null && txt(e).length < 30);
    return heads.find((e) => isYear(txt(e))) || heads[0];
  };
  if (shown === 'days') {
    let shownMonth = -1, idx = Infinity;
    MONTHS.forEach((m, i) => { const at = monthAt(text, m); if (at >= 0 && at < idx) { idx = at; shownMonth = i + 1; } });
    const shownYear = yearIn(text);
    if (shownMonth < 0 || shownYear === null) return 'none';
    const diff = (year - shownYear) * 12 + (month - shownMonth);
    if (diff === 0) {
      const off = /(other|outside|disabled|muted|adjacent|[^a-z]off[^a-z]|not-current|next-month|prev-month)/i;
      const cells = cellsOf(pop, (t) => t === String(day)).filter((e) => !off.test(' ' + String(e.className || '') + ' ')
        && e.getAttribute('aria-disabled') !== 'true' && !e.disabled);
      const name = MONTHS[month - 1];
      const labelled = cells.find((e) => {
        const l = (e.getAttribute('aria-label') || e.getAttribute('title') || '').toLowerCase();
        return l.includes(String(year)) && (l.includes(name) || l.includes(name.slice(0, 3)));
      });
      const inner = innermost(cells);
      const cell = (labelled && inner.find((e) => labelled.contains(e))) || labelled || inner[0];
      return cell ? mark(cell, 'pick') : 'none';
    }
    if (Math.abs(diff) > 12) { const t = title(); if (t) return mark(t, 'click'); }
    const a = arrow(diff > 0);
    return a ? mark(a, 'click') : 'none';
  }
  if (shown === 'months') {
    const shownYear = yearIn(text);
    if (shownYear === year) {
      const name = MONTHS[month - 1];
      const cell = innermost(cellsOf(pop, (t) => t.toLowerCase() === name || t.toLowerCase().replace('.', '') === name.slice(0, 3)))[0];
      return cell ? mark(cell, 'click') : 'none';
    }
    if (Math.abs(year - shownYear) > 1) { const t = title(); if (t) return mark(t, 'click'); }
    const a = arrow(year > shownYear);
    return a ? mark(a, 'click') : 'none';
  }
  const years = innermost(cellsOf(pop, isYear));
  const hit = years.find((e) => txt(e) === String(year));
  if (hit) return mark(hit, 'click');
  const a = arrow(year > Math.max(...years.map((e) => Number(txt(e)))));
  return a ? mark(a, 'click') : 'none';
}
"""

_DOM_QUIET_JS = """
() => new Promise((resolve) => {
  let timer = setTimeout(done, 700);
  const cap = setTimeout(done, 5000);
  const observer = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(done, 700); });
  observer.observe(document.documentElement, { childList: true, subtree: true, attributes: true, characterData: true });
  function done() { observer.disconnect(); clearTimeout(timer); clearTimeout(cap); resolve(true); }
})
"""

# A loading indicator on screen: a busy/progress element, a spinner/loader/
# skeleton by name, or a small element spinning forever (a CSS spinner never
# changes the page, so the quiet-page wait alone reads it as "loaded").
_LOADING_JS = r"""
() => {
  const shown = (e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0; };
  const named = document.querySelectorAll('[aria-busy=true], [role=progressbar], .spinner, .loader, '
    + '[class*=spinner], [class*=loading], [class*=loader], [class*=skeleton]');
  if ([...named].some(shown)) return true;
  return document.getAnimations().some((a) => {
    const e = a.effect && a.effect.target;
    if (!e || !(e instanceof Element) || a.effect.getComputedTiming().iterations !== Infinity) return false;
    const r = e.getBoundingClientRect();
    return r.width <= 150 && r.height <= 150 && shown(e)
      && JSON.stringify(a.effect.getKeyframes()).includes('rotate');
  });
}
"""

_INVENTORY_JS = r"""
() => {
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const text = (el) => (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || el.value || '')
    .replace(/\s+/g, ' ').trim().slice(0, 80);
  const labelFor = (el) => {
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return text(l); }
    const wrap = el.closest('label'); if (wrap) return text(wrap);
    return el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || '';
  };
  const links = [];
  // Inside a dialog: a bare "Yes"/"OK" there confirms whatever opened it.
  const inDialog = (el) => !!el.closest('[role=dialog], [role=alertdialog], dialog');
  for (const a of document.querySelectorAll('a[href]')) {
    if (!visible(a)) continue;
    links.push({ text: text(a), href: a.href, in_dialog: inDialog(a) });
    if (links.length >= 150) break;
  }
  const navSel = 'nav a, nav button, aside a, aside button, header a, header button, [role=menuitem], [role=tab], [role=link], [role=treeitem], .nav-item, .menu-item, li > a';
  const seen = new Set(); const nav_items = [];
  for (const el of document.querySelectorAll(navSel)) {
    const t = text(el); if (!t || seen.has(t) || !visible(el)) continue;
    seen.add(t);
    const href = el.tagName === 'A' ? el.href : null;
    nav_items.push({ text: t, role: el.getAttribute('role') || (el.tagName === 'A' ? 'link' : el.tagName === 'BUTTON' ? 'button' : 'generic'), href, in_dialog: inDialog(el) });
    if (nav_items.length >= 80) break;
  }
  const buttons = [];
  for (const b of document.querySelectorAll('button, [role=button], input[type=submit], input[type=button]')) {
    const t = text(b); if (!t || !visible(b)) continue;
    buttons.push(t); if (buttons.length >= 60) break;
  }
  // A required marker on the field's label: "*" or "(required)" in its
  // text, a required/asterisk element or class, or a "*" drawn by CSS.
  const requiredMark = (f) => {
    const label = (f.id && document.querySelector(`label[for="${CSS.escape(f.id)}"]`)) || f.closest('label');
    if (!label) return false;
    if (/\*|\(required\)/i.test(label.innerText || '') || /required/i.test(String(label.className))) return true;
    if (label.querySelector('[class*=required], [class*=asterisk], abbr[title*=required i]')) return true;
    return ['::after', '::before'].some((p) => (getComputedStyle(label, p).content || '').includes('*'));
  };
  const fields = [];
  for (const f of document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]), select, textarea')) {
    // Upload fields are usually hidden behind a styled button — read them
    // anyway: their `accept` is the app's own list of allowed file types.
    if (!visible(f) && f.type !== 'file') continue;
    const item = { label: labelFor(f).slice(0, 80), type: f.tagName === 'SELECT' ? 'select' : (f.type || f.tagName.toLowerCase()), required: f.required || f.getAttribute('aria-required') === 'true' || requiredMark(f) };
    if (f.getAttribute('aria-invalid') === 'true') item.invalid = true;
    if (f.tagName === 'SELECT') item.options = [...f.options].slice(0, 10).map(o => o.text.trim());
    for (const a of ['min', 'max', 'minlength', 'maxlength', 'pattern', 'accept']) if (f.getAttribute(a)) item[a] = f.getAttribute(a);
    if (f.type === 'file') item.multiple = f.hasAttribute('multiple');
    fields.push(item); if (fields.length >= 60) break;
  }
  // Controls the app draws itself (a custom dropdown, a switch, a styled
  // checkbox): fields too, named the way assistive tech names them.
  const ariaName = (el) => {
    const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
      .map((id) => document.getElementById(id)).filter(Boolean).map(text).join(' ');
    return el.getAttribute('aria-label') || by || labelFor(el) || text(el);
  };
  for (const f of document.querySelectorAll('[role=combobox]:not(input):not(select), [role=listbox]:not(select), '
      + '[role=switch], [role=checkbox]:not(input), [role=radio]:not(input), [role=spinbutton]:not(input)')) {
    if (fields.length >= 60) break;
    if (!visible(f) || (f.getAttribute('role') === 'listbox' && f.closest('[role=combobox]'))) continue;
    const label = ariaName(f).slice(0, 80);
    if (label) fields.push({ label, type: f.getAttribute('role'), required: f.getAttribute('aria-required') === 'true' });
  }
  const tables = [];
  for (const t of document.querySelectorAll('table, [role=grid]')) {
    if (!visible(t)) continue;
    const headers = [...t.querySelectorAll('th, [role=columnheader]')].map(text).filter(Boolean).slice(0, 15);
    const rows = t.querySelectorAll('tbody tr, [role=row]').length;
    tables.push({ headers, rows }); if (tables.length >= 5) break;
  }
  const alerts = [...document.querySelectorAll('[role=alert], [role=status], .alert, .toast, .error, .invalid-feedback')]
    .filter(visible).map(text).filter(Boolean).slice(0, 10);
  const headings = [...document.querySelectorAll('h1, h2, h3')].filter(visible).map(text).filter(Boolean).slice(0, 12);
  return { title: document.title, url: location.href, headings, links, nav_items, buttons, fields, tables, alerts,
           body_text: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').slice(0, 2500) };
}
"""


# Messages the app shows, recorded the moment they appear: a toast or
# snackbar is often gone a few seconds later, before the screen is read.
# Also the browser's own "Please fill out this field" prompt, which is never
# part of the page (an `invalid` event). Sent to Python via a binding.
_MESSAGES_JS = r"""
(() => {
  if (window.__explorerWatching) return;
  window.__explorerWatching = true;
  const SEL = '[role=alert], [role=alertdialog], [role=status], [aria-live=assertive], [aria-live=polite], '
    + '[class*=toast], [class*=snackbar], [class*=notification], [class*=error], [class*=invalid-feedback], '
    + '[class*=help-block], [class*=alert]';
  const recent = new Map();
  const say = (text) => {
    const t = (text || '').replace(/\s+/g, ' ').trim();
    if (t.length < 2 || t.length > 200 || Date.now() - (recent.get(t) || 0) < 2000) return;
    recent.set(t, Date.now());
    try { window.__explorerSaw(t); } catch (e) {}
  };
  // Only a message itself, never a whole form or field wrapper.
  const said = (el) => { if (!el.querySelector('input, select, textarea, button')) say(el.innerText); };
  const check = (node) => {
    const el = node instanceof Element ? node : node.parentElement;
    if (!el) return;
    const hit = el.closest(SEL);
    if (hit) said(hit.querySelector('input, select, textarea, button') ? el : hit);
    if (node instanceof Element) node.querySelectorAll(SEL).forEach(said);
  };
  const watch = () => new MutationObserver((changes) => changes.forEach((m) => {
    if (m.type === 'characterData') check(m.target); else m.addedNodes.forEach(check);
  })).observe(document.documentElement, { childList: true, subtree: true, characterData: true });
  document.addEventListener('invalid', (e) => {
    const f = e.target;
    const label = (f.labels && f.labels[0] && f.labels[0].innerText) || f.getAttribute('aria-label') || f.name || '';
    say(`${label}: ${f.validationMessage}`);
  }, true);
  if (document.documentElement) watch(); else document.addEventListener('DOMContentLoaded', watch);
})()
"""


@dataclass
class HealthSignal:
    kind: str  # crash | broken_link | server_error | api_error | background_error | slow
    severity: str
    title: str
    detail: str
    url: str


@dataclass
class Visit:
    url: str
    status: int | None
    load_ms: int
    inventory: dict[str, Any]
    shot: bytes
    signals: list[HealthSignal] = field(default_factory=list)


# A locator Explorer actually used, as data: recorded on each step and used
# as-is by the replay and the exported test (testkit.ts_locator), so a test
# never re-guesses how to find an element it already found once.
#   {"by": "role", "role": "checkbox", "name": "Rear", "exact": True}
#   {"by": "label" | "text", "text": ..., "exact": bool}
#   {"by": "placeholder", "text": ...}   {"by": "css", "selector": ...}
#   {"by": "select_label", "text": field} {"by": "select_with", "option": option}
def locate(page: Any, spec: dict[str, Any]) -> Any:
    by = spec.get("by")
    if by == "role":
        return page.get_by_role(spec["role"], name=spec["name"], exact=bool(spec.get("exact")))
    if by in ("label", "select_label"):
        return page.get_by_label(spec["text"], exact=bool(spec.get("exact")))
    if by == "placeholder":
        return page.get_by_placeholder(spec["text"])
    if by == "text":
        return page.get_by_text(spec["text"], exact=bool(spec.get("exact")))
    if by == "css":
        return page.locator(spec["selector"])
    if by == "select_with":
        return page.locator("select").filter(has=page.locator("option", has_text=spec["option"]))
    raise ValueError(f"unknown locator {spec!r}")


def _role(role: str, name: str, exact: bool = True) -> dict[str, Any]:
    return {"by": "role", "role": role, "name": name, "exact": exact}


_ELEMENT_LINE = re.compile(r'^\s*-?\s*([a-z]+)\s+"((?:[^"\\]|\\.)*)"')


def element_spec(line: str) -> dict[str, Any] | None:
    """A locator for an element line copied from the page's element structure
    (`textbox "Close Date"`, `option "Won"`, `text: Saved`), or None."""
    line = str(line or "").strip()
    m = _ELEMENT_LINE.match(line)
    if m:
        return _role(m[1], m[2].replace('\\"', '"'))
    text = re.match(r"^\s*-?\s*text:\s*(.+)$", line)
    if text:
        return {"by": "text", "text": text[1].strip(), "exact": True}
    return None


# What a date field says about its format: placeholder, format attributes,
# title, aria-label, its label's text.
_DATE_SAID_JS = """e => [e.getAttribute('placeholder'), e.getAttribute('aria-placeholder'),
  e.getAttribute('data-date-format'), e.getAttribute('data-format'), e.getAttribute('title'),
  e.getAttribute('aria-label'), e.labels && e.labels[0] ? e.labels[0].innerText : null
].filter(Boolean)"""
_ISO_DATE = re.compile(r"^\s*\d{4}-\d{1,2}-\d{1,2}\s*$")

# A press waits this long for its target on a screen still drawing, looking
# every PRESS_POLL_MS (a fully drawn screen answers on the first look).
PRESS_WAIT_MS = 6000
PRESS_POLL_MS = 500
# The locator that pressed a name before, per app and name: a later press of
# that name (a scenario walking in, a replay whose locator changed) tries it
# first. ponytail: per worker process; persist with the run if workers scale out.
_PRESSED: dict[str, dict[str, Any]] = {}
_CLICKABLE = ("button", "link", "menuitem", "tab")
# Icons, arrows and symbols around a name, and a role word the model added.
_NAME_EDGES = re.compile(r"^[^\w(]+|[^\w)?!.]+$")
_ROLE_WORD = re.compile(r"\s+(button|link|tab|menu item|icon)$", re.I)


def plain_name(label: str) -> str:
    """A control's name as the page most likely writes it: "+ New Lead",
    "New Lead button", "“Save” ›" → "New Lead" / "Save"."""
    name = " ".join(re.sub(r"[“”\"]", "", str(label or "")).split())
    name = _ROLE_WORD.sub("", name)
    return _NAME_EDGES.sub("", name).strip() or str(label or "").strip()


def press_specs(
    label: str, role: str | None, spec: dict[str, Any] | None, learned: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Every way to find what to press, most precise first: the recorded
    locator, the one that pressed this name earlier, then by name — exact,
    plain, and loose — in each clickable role, as text, and by aria-label or
    tooltip. Each is a `locate` spec the exported test can use as is."""
    specs: list[dict[str, Any]] = [s for s in (spec, learned) if s]
    names = list(dict.fromkeys(n for n in (str(label or "").strip(), plain_name(label)) if n))
    roles = [role] if role in _CLICKABLE else []
    roles += [r for r in _CLICKABLE if r not in roles]
    for name in names:
        specs += [_role(r, name) for r in roles]
        specs.append({"by": "text", "text": name, "exact": True})
    for name in names:
        specs += [_role(r, name, exact=False) for r in roles]
    plain = names[-1] if names else ""
    if plain and '"' not in plain and "\\" not in plain:
        specs.append(
            {
                "by": "css",
                "selector": f'[aria-label*="{plain}" i], [title*="{plain}" i]',
            }
        )
    unique: list[dict[str, Any]] = []
    for s in specs:
        if s not in unique:
            unique.append(s)
    return unique


# A lookup box (Owner, Account, a city): it only takes a value picked from
# the suggestions it shows while typing.
LOOKUP_JS = """e => !!(e.getAttribute('aria-autocomplete') || e.getAttribute('list')
  || e.getAttribute('role') === 'combobox' || e.type === 'search'
  || /type|search|hint|start typing/i.test(e.getAttribute('placeholder') || ''))"""
# Suggestion rows, ARIA or the usual widget classes (WaveMaker's typeahead
# is a `.dropdown-menu` list with no roles).
SUGGESTIONS = (
    "[role=option], [role=listbox] li, .dropdown-menu li, .typeahead li, "
    ".autocomplete li, .suggestions li, [class*=search-result] li"
)
# Not a suggestion: the list saying it is still looking or found nothing.
SUGGESTIONS_BUSY = re.compile(r"^\s*(searching|loading)\b|no (results|matches)", re.IGNORECASE)


# Every control on screen, numbered (`data-explorer-mark`), with the text a
# person reads just before it (its caption): what tells apart fields that
# share a name — three lookups all named "Search field" under Territory,
# Primary Contact and Parent Account. Numbers are also drawn on a screenshot
# (MARKS_OVERLAY_JS) so the model can point at one it can only see.
FIELD_XPATH = (
    "self::input[not(@type='hidden') and not(@type='submit') and not(@type='button')]"
    " or self::select or self::textarea or @role='combobox' or @role='textbox'"
    " or @role='searchbox' or @contenteditable='true'"
)
_MARKS_JS = r"""
() => {
  document.querySelectorAll('[data-explorer-mark]').forEach((e) => e.removeAttribute('data-explorer-mark'));
  const visible = (el) => {
    const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const FIELD = 'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=checkbox]):not([type=radio]), '
    + 'select, textarea, [role=combobox], [role=textbox], [role=searchbox], [contenteditable=true]';
  const PRESS = 'button, a[href], [role=button], [role=link], [role=tab], [role=menuitem], input[type=submit], input[type=button]';
  const OTHER = 'input[type=checkbox], input[type=radio], [role=checkbox], [role=radio], [role=switch], [role=option]';
  const CONTROL = 'input, select, textarea, button, a, option, [role=option], [role=listbox], [role=button], [role=combobox]';
  const labelOf = (el) => {
    const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
      .map((id) => document.getElementById(id)).filter(Boolean).map((e) => e.innerText).join(' ');
    let own = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) own = l.innerText; }
    if (!own && el.closest('label')) own = el.closest('label').innerText;
    return clean(el.getAttribute('aria-label') || by || own);
  };
  // The nearest text before it in reading order that isn't part of another control.
  const captionOf = (el) => {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    walker.currentNode = el;
    for (let i = 0; i < 40 && walker.previousNode(); i++) {
      const node = walker.currentNode; const parent = node.parentElement;
      const t = clean(node.textContent);
      if (!t || !parent || el.contains(node) || parent.closest(CONTROL) || !visible(parent)) continue;
      if (t.length > 60) return '';
      return t;
    }
    return '';
  };
  const marks = []; let n = 0;
  for (const [kind, sel] of [['field', FIELD], ['press', PRESS], ['other', OTHER]]) {
    for (const el of document.querySelectorAll(sel)) {
      if (el.hasAttribute('data-explorer-mark') || !visible(el)) continue;
      // A widget wrapper whose real box is inside: the box is the field.
      if (kind === 'field' && !el.matches('input, select, textarea') && el.querySelector('input, textarea')) continue;
      if (marks.length >= 200) break;
      el.setAttribute('data-explorer-mark', String(++n));
      const r = el.getBoundingClientRect();
      const raw = captionOf(el);
      const text = kind === 'field' ? '' : clean(el.innerText || el.value || '').slice(0, 60);
      const names = [labelOf(el), el.getAttribute('placeholder') || '', text, clean(el.getAttribute('title') || '')]
        .map((t) => clean(t).slice(0, 60)).filter(Boolean);
      marks.push({ n, kind, role: el.getAttribute('role') || el.tagName.toLowerCase(), name: names[0] || '',
        names: [...new Set(names)], caption: raw.replace(/[\s*:]+$/, ''), caption_raw: raw,
        x: r.left, y: r.top, w: r.width, h: r.height,
        in_view: r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth });
    }
  }
  return marks;
}
"""
# Numbered tags drawn over the page for one screenshot, then removed.
MARKS_OVERLAY_JS = r"""
(marks) => {
  const layer = document.createElement('div');
  layer.id = '__explorer_marks';
  layer.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483647';
  for (const m of marks) {
    if (!m.in_view) continue;
    const box = document.createElement('div');
    box.style.cssText = `position:fixed;left:${m.x}px;top:${m.y}px;width:${m.w}px;height:${m.h}px;`
      + 'outline:2px solid #e3008c;box-sizing:border-box';
    const tag = document.createElement('div');
    tag.textContent = String(m.n);
    tag.style.cssText = `position:fixed;left:${Math.max(0, m.x - 2)}px;top:${Math.max(0, m.y - 16)}px;`
      + 'background:#e3008c;color:#fff;font:bold 12px/14px sans-serif;padding:0 3px;border-radius:3px';
    layer.append(box, tag);
  }
  document.body.append(layer);
}
"""
_QUALIFIED = re.compile(r"^(.*?\S)\s*\(([^()]+)\)\s*$")


def _norm_name(text: str) -> str:
    return " ".join(str(text or "").lower().replace("*", " ").split()).rstrip(":")


def same_named_fields(marks: list[dict[str, Any]]) -> list[str]:
    """Fields that share a name, each as "Name (caption)": how the model
    names the one it means (Eyes.pick_named reads it back)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for m in marks:
        if m.get("kind") == "field" and m.get("name"):
            groups.setdefault(_norm_name(m["name"]), []).append(m)
    out: list[str] = []
    for group in groups.values():
        captions = {_norm_name(m.get("caption") or "") for m in group}
        if len(group) > 1 and len(captions) > 1:
            out += [f"{m['name']} ({m.get('caption') or 'no caption'})" for m in group]
    return out


def drawn_placeholder(text: str) -> str:
    """A typeable element whose placeholder text is drawn by the page from an
    attribute (`data-placeholder` / `aria-placeholder`), which Playwright's
    placeholder lookup doesn't read. The exported test uses the same locator."""
    return ", ".join(
        f'[contenteditable="true"][{attr}="{text}"], [contenteditable=""][{attr}="{text}"]'
        for attr in ("data-placeholder", "aria-placeholder")
    )


def field_after_caption(caption: str) -> str:
    """The first field after text reading exactly `caption`: forms that put
    a caption above a field without linking them (no `<label for>`). The
    exported test uses the same locator (testkit)."""
    return (
        f'xpath=//*[normalize-space(text())="{caption}"]'
        "/following::*[self::input or self::select or self::textarea][1]"
    )


class Eyes:
    def __init__(
        self, base_url: str, page: Page | None = None, also_inside: tuple[str, ...] = ()
    ) -> None:
        parts = urlsplit(base_url)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        # The app's own part of the site, plus the sign-in page and places
        # the user named in the goal: a click landing anywhere else is undone.
        self.roots: tuple[str, ...] = (app_root(base_url), *map(app_root, also_inside))
        self.left_app: str | None = None  # where the last refused click led
        self._never_loads: set[str] = set()  # pages whose spinner never stops
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        # An existing page can be borrowed (e.g. a second tab with a
        # different clock); it then has no listeners or recording of its own.
        self.page: Page | None = page
        # Where a test's route may begin: the app's start address and where
        # sign-in landed (see sense.route_starts_at_entry).
        self.entry_urls: set[str] = {base_url}
        self._pending: list[HealthSignal] = []
        # The page's data calls (method, address, status), for API proofs.
        self.calls: list[tuple[str, str, int]] = []
        self._calls_from = 0
        # Messages the app showed (see _MESSAGES_JS), oldest first.
        self.messages: list[str] = []
        self._messages_from = 0
        # Files the page downloaded (their names), for an export's proof.
        self.downloads: list[str] = []
        self._downloads_from = 0
        # This test run's `{{unique}}` (see sense.resolve_relative): new at
        # every mark_calls, i.e. every try and replay of a test.
        self.unique = format(int(time.time() * 1000), "x")[-7:]
        self._starts_fresh = False
        self._login: tuple[str, str, str] | None = None
        self._typed_name = ""  # last non-password value typed (lockout guard)
        self.last_suggestion: str | None = None  # picked by the last fill_field
        # The locator the last fill/choose/click actually used (see `locate`).
        self.last_locator: dict[str, Any] | None = None
        # Why the last click_text pressed nothing (shown in the live feed).
        self.last_press_problem: str | None = None
        # The date format the last fill_field typed a date in (the field's
        # own, read from the page), or None.
        self.last_date_format: str | None = None
        # Why the last fill/choose named no single field: several share its name.
        self.last_ambiguity: str | None = None
        # A choose done by typing into a lookup: (its locator, the suggestion
        # picked). Recorded as a fill, so replays and the exported test type too.
        self.last_lookup: tuple[dict[str, Any], str] | None = None
        # The dropdown a choose opened before picking (recorded as a click).
        self.last_opener: dict[str, Any] | None = None

    async def open(
        self, storage_state: dict[str, Any] | None = None, record_dir: str | None = None
    ) -> None:
        """`record_dir` turns on screen recording (one .webm for the whole
        session, available from `close()`)."""
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=True)
        self._context = await self._browser.new_context(
            viewport=VIEWPORT,
            storage_state=storage_state,  # pyright: ignore[reportArgumentType]
            # ponytail: certificate errors ignored for every app — test
            # environments often use self-signed certificates. A per-app
            # "trust this certificate" setting is the stricter version.
            ignore_https_errors=True,
            record_video_dir=record_dir,
            record_video_size=VIEWPORT if record_dir else None,
        )
        await self._context.route("**/*", _serve_static)
        await self._context.expose_binding("__explorerSaw", self._on_message)
        await self._context.add_init_script(_MESSAGES_JS)
        self.page = await self._context.new_page()
        self._context.on("page", self._on_new_tab)
        self.page.on("dialog", self._on_dialog)
        self.page.on("console", self._on_console)
        self.page.on("pageerror", self._on_page_error)
        self.page.on("response", self._on_response)
        self.page.on("download", self._on_download)

    def _on_download(self, download: Any) -> None:
        name = str(download.suggested_filename)
        self.downloads.append(name)
        self._on_message(None, f"Downloaded a file: {name}")

    def downloads_since_mark(self) -> list[str]:
        return self.downloads[self._downloads_from :]

    async def close(self) -> str | None:
        """Returns the recording's file path when recording was on."""
        video = self.page.video if self.page is not None else None
        for closer in (self._context, self._browser):
            try:
                if closer is not None:
                    await closer.close()
            except PlaywrightError:
                pass
        path = None
        if video is not None:
            try:
                path = str(await video.path())
            except PlaywrightError:
                path = None
        if self._pw is not None:
            await self._pw.stop()
        return path

    # -- messages -----------------------------------------------------------
    def _on_message(self, _source: Any, text: str) -> None:
        self.messages.append(str(text)[:200])
        if len(self.messages) > 300:  # ponytail: in memory; trim the oldest
            del self.messages[:100]
            self._messages_from = max(0, self._messages_from - 100)

    async def _on_dialog(self, dialog: Any) -> None:
        """A browser pop-up (alert/confirm): noted, then dismissed as
        Playwright does when nothing listens."""
        self._on_message(None, f"Browser pop-up: {dialog.message}")
        try:
            await dialog.dismiss()
        except PlaywrightError:
            pass

    def messages_since_mark(self) -> list[str]:
        return list(dict.fromkeys(self.messages[self._messages_from :]))

    # -- health listeners ---------------------------------------------------
    def _here(self) -> str:
        return self.page.url if self.page else ""

    def _on_console(self, message: Any) -> None:
        if message.type == "error":
            self._pending.append(
                HealthSignal(
                    "background_error",
                    "low",
                    "Error in the page's background code",
                    message.text[:400],
                    self._here(),
                )
            )

    def _on_page_error(self, error: Any) -> None:
        self._pending.append(
            HealthSignal(
                "background_error",
                "medium",
                "The page's code crashed while running",
                str(error)[:400],
                self._here(),
            )
        )

    def _on_response(self, response: Any) -> None:
        status = response.status
        if response.request.resource_type in ("xhr", "fetch"):
            self.calls.append((response.request.method, response.url, status))
            # ponytail: kept in memory per browser; trim the oldest past 500.
            if len(self.calls) > 500:
                del self.calls[:100]
                self._calls_from = max(0, self._calls_from - 100)
        if status >= 500:
            self._pending.append(
                HealthSignal(
                    "server_error",
                    "high",
                    f"Server error {status}",
                    f"{response.request.method} {response.url[:300]}",
                    self._here(),
                )
            )
        elif status >= 400 and response.request.resource_type in ("xhr", "fetch"):
            # A data call the app's server refused (400 bad input, 401/403 no
            # access, 404 missing, 422 rejected): the screen may show nothing.
            self._pending.append(
                HealthSignal(
                    "api_error",
                    "medium",
                    f"Data call refused ({status})",
                    f"{response.request.method} {response.url[:300]}",
                    self._here(),
                )
            )

    # -- actions ------------------------------------------------------------
    def mark_calls(self) -> None:
        """From here on, `calls_since_mark` only has the calls a test makes."""
        self._calls_from = len(self.calls)
        self._messages_from = len(self.messages)
        self._downloads_from = len(self.downloads)
        self.unique = format(int(time.time() * 1000), "x")[-7:]

    def calls_since_mark(self) -> list[tuple[str, str, int]]:
        return self.calls[self._calls_from :]

    async def settle(self, budget_ms: int = 7000) -> None:
        assert self.page is not None
        try:
            await self.page.wait_for_load_state("networkidle", timeout=budget_ms)
        except PlaywrightTimeout:
            pass
        # Single-page apps keep drawing after the network goes quiet: wait
        # until the page stops changing for a moment (capped).
        try:
            await self.page.evaluate(_DOM_QUIET_JS)
        except PlaywrightError:
            await self.page.wait_for_timeout(600)

    async def loading_now(self) -> bool:
        """A loading indicator is showing right now (a busy or progress
        element, a spinner). A spinner that never stopped on this page is
        decoration (wait_until_loaded), not loading."""
        if self.page is None or self.page.url in self._never_loads:
            return False
        try:
            return bool(await self.page.evaluate(_LOADING_JS))
        except PlaywrightError:
            return False

    async def wait_until_loaded(self, budget_ms: int = 20000) -> None:
        """Never read a screen mid-load: wait while a loading indicator shows
        (capped, so a spinner that never stops costs one wait, not the run)."""
        assert self.page is not None
        url = self.page.url
        if url in self._never_loads:
            return
        waited = False
        for _ in range(budget_ms // 400):
            try:
                if not await self.page.evaluate(_LOADING_JS):
                    break
            except PlaywrightError:
                break
            waited = True
            await self.page.wait_for_timeout(400)
        else:
            self._never_loads.add(url)  # a decorative spinner: don't wait here again
        if waited:
            await self.settle(3000)

    async def wait_for_change(self, before: str, timeout_ms: int = 10000) -> bool:
        """After pressing something: wait until the screen actually changes
        (slow lookups can take seconds), then let it settle."""
        assert self.page is not None
        for _ in range(timeout_ms // 500):
            if await self.fingerprint() != before:
                await self.settle()
                return True
            await self.page.wait_for_timeout(500)
        return False

    async def goto(self, url: str) -> tuple[int | None, int]:
        assert self.page is not None
        started = time.monotonic()
        status: int | None = None
        try:
            response = await self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
            status = response.status if response else None
        except PlaywrightTimeout:
            self._pending.append(
                HealthSignal(
                    "crash",
                    "high",
                    "Screen never finished loading",
                    "Gave up after 30 seconds",
                    url,
                )
            )
        except PlaywrightError as exc:
            self._pending.append(
                HealthSignal("crash", "high", "Screen could not be opened", str(exc)[:300], url)
            )
        await self.settle()
        return status, int((time.monotonic() - started) * 1000)

    async def browser(self, action: str) -> bool:
        """The browser's own Back ("back") or Refresh ("reload") button — or
        "fail_next_save": the app's next save (a POST/PUT/PATCH data call)
        gets a server error, once, so a test can check how a failed save is
        handled (testkit exports the same `page.route`)."""
        assert self.page is not None
        if action == "fail_next_save":
            used = False

            async def fail_once(route: Any) -> None:
                nonlocal used
                request = route.request
                if (
                    not used
                    and request.method in ("POST", "PUT", "PATCH")
                    and request.resource_type in ("xhr", "fetch")
                ):
                    # ponytail: the first save-like call; an app that also posts
                    # analytics first would fail that one instead.
                    used = True
                    await route.fulfill(
                        status=500,
                        content_type="application/json",
                        # An API on another address still lets the app read it.
                        headers={"Access-Control-Allow-Origin": request.headers.get("origin", "*")},
                        body='{"error": "Simulated server error"}',
                    )
                else:
                    await route.fallback()

            await self.page.route("**/*", fail_once)
            return True
        try:
            if action == "back":
                await self.page.go_back(wait_until="domcontentloaded", timeout=30000)
            else:
                await self.page.reload(wait_until="domcontentloaded", timeout=30000)
        except PlaywrightError:
            return False
        await self.settle()
        return True

    async def click_text(
        self,
        label: str,
        role: str | None = None,
        spec: dict[str, Any] | None = None,
        wait_ms: int = 0,
    ) -> bool:
        """Press something by what a person reads on it — or, replaying, by
        the locator that worked before (`spec`). Generic for any app: waits
        for a screen still drawing (PRESS_WAIT_MS) before saying it isn't
        there; tries the name as written and plainly ("+ New Lead",
        "New Lead button" → "New Lead"), every clickable role, then
        aria-label / tooltip text; reuses the locator that pressed this name
        earlier in this run; and gets past a covered or moving element.
        False when nothing could be pressed — `last_press_problem` says why.
        `wait_ms`: how long to wait for the target — PRESS_WAIT_MS for a
        press that should happen (a walk's step, a recorded replay); 0 (one
        look) for probing whether something optional is there."""
        assert self.page is not None
        self.last_locator = None
        self.left_app = None
        self.last_press_problem = None
        specs = press_specs(label, role, spec, _PRESSED.get(self._press_key(label)))
        tried_problem = ""
        deadline = time.monotonic() + wait_ms / 1000
        waited = False
        while True:
            for candidate in specs:
                try:
                    target = locate(self.page, candidate).filter(visible=True).first
                    if not await target.count():
                        continue
                except PlaywrightError:
                    continue
                was = self.page.url
                pressed, problem = await self._press(target)
                if not pressed:
                    tried_problem = problem
                    continue
                await self.settle()
                if await self._left_app(was):
                    return False
                self.last_locator = candidate
                if label:
                    _PRESSED[self._press_key(label)] = candidate
                return True
            if time.monotonic() >= deadline:
                break
            if not waited:  # a screen still loading: wait for it once, then poll
                waited = True
                await self.wait_until_loaded()
            await self.page.wait_for_timeout(PRESS_POLL_MS)
        self.last_press_problem = (
            f"“{label}” was on screen but couldn't be pressed: {tried_problem}"
            if tried_problem
            else f"nothing named “{label}” to press on this screen"
        )[:300]
        return False

    async def marks(self) -> list[dict[str, Any]]:
        """Every control on screen, numbered, with its name(s) and caption."""
        assert self.page is not None
        try:
            return list(await self.page.evaluate(_MARKS_JS))
        except PlaywrightError:
            return []

    async def marked_shot(self) -> tuple[bytes, list[dict[str, Any]]]:
        """A screenshot with every control's number drawn on it, and the
        controls: lets the model point at the one it means (#7) when names
        don't tell them apart."""
        assert self.page is not None
        marks = await self.marks()
        try:
            await self.page.evaluate(MARKS_OVERLAY_JS, marks)
            shot = await self.page.screenshot(type="jpeg", quality=70)
        finally:
            await self.page.evaluate(
                "() => document.getElementById('__explorer_marks')?.remove()"
            )
        return shot, marks

    async def stable_spec(self, mark: dict[str, Any]) -> dict[str, Any] | None:
        """A locator for a numbered control that finds that very control
        again (on a replay, in the exported test) without the number: its
        own name if no other control has it, else the control after its
        caption, else its position among controls of its kind."""
        assert self.page is not None
        n = str(mark.get("n"))
        field = mark.get("kind") == "field"
        tag = str(mark.get("role") or "")
        role = "textbox" if field else ("link" if tag in ("a", "link") else "button")
        candidates: list[dict[str, Any]] = []
        for name in mark.get("names") or []:
            candidates.append(_role(role, name))
            if field:
                candidates.append({"by": "label", "text": name, "exact": True})
                candidates.append({"by": "placeholder", "text": name})
            else:
                candidates.append({"by": "text", "text": name, "exact": True})
        kinds = FIELD_XPATH if field else (
            "self::button or self::a or @role='button' or @role='link' or @role='tab' or @role='menuitem'"
        )
        caption = str(mark.get("caption_raw") or "")
        if caption and '"' not in caption:
            candidates.append(
                {
                    "by": "css",
                    "selector": f'xpath=//*[normalize-space(text())="{caption}"]/following::*[{kinds}][1]',
                }
            )
        for spec in candidates:
            try:
                target = locate(self.page, spec).filter(visible=True).first
                if await target.count() and await target.get_attribute("data-explorer-mark") == n:
                    return spec
            except PlaywrightError:
                continue
        # ponytail: its position among controls of its kind breaks when the
        # page adds one above it; only used when neither name nor caption is unique.
        tags = "self::input or self::select or self::textarea" if field else "self::button or self::a"
        try:
            position = await self.page.evaluate(
                """([n, xpath]) => {
                  const found = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                  for (let i = 0; i < found.snapshotLength; i++)
                    if (found.snapshotItem(i).getAttribute('data-explorer-mark') === n) return i + 1;
                  return 0;
                }""",
                [n, f"//*[{tags}]"],
            )
        except PlaywrightError:
            return None
        return {"by": "css", "selector": f"xpath=(//*[{tags}])[{position}]"} if position else None

    async def pick_named(self, label: str, kind: str) -> tuple[dict[str, Any] | None, str | None]:
        """(a locator for the one control `label` means, why `label` is
        ambiguous). "Search field (Territory)" is the "Search field" after
        the caption Territory. A bare name several fields share, under
        different captions, is ambiguous (never silently the first one).
        (None, None): nothing special, find it the usual way."""
        marks = [m for m in await self.marks() if m.get("kind") == kind]
        qualified = _QUALIFIED.match(str(label or ""))
        if qualified:
            base, caption = _norm_name(qualified[1]), _norm_name(qualified[2])
            hits = [
                m
                for m in marks
                if base in {_norm_name(x) for x in m.get("names") or []}
                and caption == _norm_name(m.get("caption") or "")
            ]
            if len(hits) == 1:
                return await self.stable_spec(hits[0]), None
        if kind != "field":
            return None, None
        want = _norm_name(label)
        same = [m for m in marks if want in {_norm_name(x) for x in m.get("names") or []}]
        if len(same) > 1 and len({_norm_name(m.get("caption") or "") for m in same}) > 1:
            which = ", ".join(f"{m['name']} ({m.get('caption') or 'no caption'})" for m in same)
            return None, f"{len(same)} fields are called “{label}”: {which}. Name the one you mean."[:400]
        return None, None

    async def _press(self, target: Any) -> tuple[bool, str]:
        """Click; when something covers it or it is still moving, scroll it
        into view and click again, then press Enter on it (what a keyboard
        user does). (pressed, the browser's reason when it couldn't)."""
        problem = ""
        for attempt in range(3):
            try:
                if attempt == 0:
                    await target.click(timeout=5000)
                elif attempt == 1:
                    await target.scroll_into_view_if_needed(timeout=3000)
                    await target.page.wait_for_timeout(400)
                    await target.click(timeout=5000)
                else:
                    await target.focus(timeout=3000)
                    await target.press("Enter", timeout=3000)
                return True, ""
            except PlaywrightError as exc:
                problem = (str(exc).splitlines() or ["?"])[0][:200]
        return False, problem

    async def snapshot(self) -> tuple[str, str]:
        """(the page's text, its element structure) as they are now."""
        assert self.page is not None
        try:
            text = await self.page.evaluate("() => document.body ? document.body.innerText : ''")
            aria = await self.page.locator("body").aria_snapshot(timeout=5000)
        except PlaywrightError:
            return "", ""
        return str(text or ""), str(aria or "")

    async def field_state(self, spec: dict[str, Any] | None) -> tuple[str, bool] | None:
        """(the value the field holds, flagged by the app) — read back from
        the page after typing — or None when the field can't be found."""
        if not spec or self.page is None:
            return None
        from explorer_worker.testkit import FIELD_FLAGGED_JS  # testkit imports this module

        try:
            target = locate(self.page, spec).filter(visible=True).first
            if not await target.count():
                return None
            # Its value as the app holds it (or text, for an editable <div>)
            # and whether the app flagged it — one plain function, so a
            # strict Content-Security-Policy can't block it.
            state = await target.evaluate(
                "e => ({ value: (e.value !== undefined ? e.value : e.innerText) || '', "
                f"flagged: ({FIELD_FLAGGED_JS})(e) }})"
            )
        except PlaywrightError:
            return None
        return str(state.get("value") or ""), bool(state.get("flagged"))

    async def do_repair(
        self, action: dict[str, Any], spec: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Carry out one repair action (brain.repair_step) on what the page
        really has. Returns the step to record (replayed and exported like
        any other), {} for one that needs no recording, or None when it
        couldn't be done. `spec`: a recorded locator (a replay) instead of
        the element line."""
        assert self.page is not None
        do = str(action.get("do") or "")
        spec = spec or element_spec(str(action.get("target") or ""))
        target = locate(self.page, spec).filter(visible=True).first if spec else None
        name = str(
            (spec or {}).get("name") or (spec or {}).get("text") or action.get("label") or ""
        )
        try:
            if target is not None and not await target.count():
                return None
            if do == "wait":
                ms = max(0, min(int(action.get("ms") or 1000), 5000))
                await self.page.wait_for_timeout(ms)
                return {"do": "wait", "ms": ms}
            if do == "key":
                key = str(action.get("key") or "")
                if not re.fullmatch(r"Enter|Tab|Escape|ArrowDown|ArrowUp|Space|Backspace", key):
                    return None
                if target is not None:
                    await target.focus(timeout=3000)
                await self.page.keyboard.press(key)
                await self.settle()
                step: dict[str, Any] = {"do": "key", "key": key}
                if spec:
                    step["locator"] = spec
                return step
            if target is None or spec is None:
                return None
            if do == "click":
                pressed, _ = await self._press(target)
                if not pressed:
                    return None
                await self.settle()
                return {"do": "click", "label": name, "locator": spec}
            if do in ("type", "keys", "clear"):
                text = "" if do == "clear" else str(action.get("text") or "")
                await target.fill("", timeout=5000)
                if do == "keys":
                    await target.press_sequentially(text, delay=60, timeout=15000)
                elif text:
                    await target.fill(text, timeout=5000)
                await self.page.wait_for_timeout(300)
                step = {"do": "fill", "field": name, "value": text, "locator": spec}
                if do == "keys":
                    step["keys"] = True
                if text:
                    # A lookup: pick the suggestion that matches, as fill_field does.
                    picked = await self._pick_suggestion(target, text)
                    if picked:
                        step["suggest"] = picked
                return step
        except (PlaywrightError, ValueError):
            return None
        return None

    def _press_key(self, label: str) -> str:
        return f"{self.origin}|{plain_name(label).lower()}"

    async def _on_new_tab(self, tab: Page) -> None:
        """A tab the app opened (`target=_blank`) onto another app or site is
        closed: Explorer never follows it, and it would only hold memory."""
        try:
            await tab.wait_for_load_state("domcontentloaded", timeout=15000)
            if not inside_app(tab.url, *self.roots):
                await tab.close()
        except PlaywrightError:
            pass  # closed already, or never loaded

    async def _left_app(self, was: str) -> bool:
        """A click that took the browser out of the app (another app on the
        same host, another site) is undone: back to `was`. A sign-in page is
        never "outside" (an expired session or single sign-on)."""
        assert self.page is not None
        if inside_app(self.page.url, *self.roots) or await self.on_sign_in_screen():
            return False
        self.left_app = self.page.url
        await self.goto(was)
        return True

    async def nav_items(self) -> list[dict[str, Any]]:
        """The menu items and links on screen now (no screenshot, no model)."""
        assert self.page is not None
        try:
            inventory: dict[str, Any] = await self.page.evaluate(_INVENTORY_JS)
        except PlaywrightError:
            return []
        return list(inventory.get("nav_items") or []) + list(inventory.get("links") or [])

    async def look(self, url_hint: str, status: int | None, load_ms: int) -> Visit:
        """Read the current screen + collect health signals since last look."""
        assert self.page is not None
        await self.wait_until_loaded()
        try:
            inventory: dict[str, Any] = await self.page.evaluate(_INVENTORY_JS)
        except PlaywrightError:
            inventory = {
                "title": "",
                "url": self.page.url,
                "headings": [],
                "links": [],
                "nav_items": [],
                "buttons": [],
                "fields": [],
                "tables": [],
                "alerts": [],
                "body_text": "",
            }
        # Every element's role, name and state (value, checked, selected,
        # options of a dropdown the browser draws outside the screenshot):
        # what a proof of state is grounded in (testkit.ground_state).
        try:
            inventory["aria"] = (await self.page.locator("body").aria_snapshot(timeout=5000))[
                :ARIA_CHARS
            ]
        except PlaywrightError:
            inventory["aria"] = ""
        # Is anything loading right now? Measured, so a repair never blames a
        # "Loading" text that is only part of the page.
        inventory["loading"] = await self.loading_now()
        # Fields that share a name, told apart by their caption.
        inventory["same_named_fields"] = same_named_fields(await self.marks())
        # AI guard: text that tries to instruct the AI is covered for the
        # screenshot and removed from everything Explorer reads.
        try:
            try:
                inventory["guard"] = await guard_screen(self.page, inventory)
            except Exception:  # noqa: BLE001 — the guard must never stop a look
                logging.getLogger(__name__).warning("screen guard failed", exc_info=True)
                inventory["guard"] = {"masked": 0, "hidden": []}
                with contextlib.suppress(PlaywrightError):
                    await clear_guard(self.page)
            shot = await self.page.screenshot(type="jpeg", quality=70)
        finally:
            with contextlib.suppress(PlaywrightError):
                await clear_guard(self.page)
        signals, self._pending = self._pending, []
        if status is not None and status >= 400:
            kind, severity = (
                ("server_error", "high") if status >= 500 else ("broken_link", "medium")
            )
            signals.append(
                HealthSignal(kind, severity, f"Screen returned {status}", url_hint, url_hint)
            )
        if load_ms > SLOW_LOAD_MS:
            signals.append(
                HealthSignal(
                    "slow",
                    "low",
                    "Slow screen",
                    f"Took {load_ms / 1000:.1f}s to settle",
                    self.page.url,
                )
            )
        return Visit(self.page.url, status, load_ms, inventory, shot, signals)

    async def sign_in(self, login_url: str, username: str, password: str) -> bool:
        """Sign in, retrying when the server fails the attempt (5xx) — apps
        often do when several browsers sign in as one user at once. The
        login is kept so a mission that gets signed out can sign back in."""
        self.remember_login(login_url, username, password)
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(2 * attempt)
            signed_in = await self._sign_in_once(login_url, username, password)
            if signed_in is not None:
                return signed_in
        return False

    def remember_login(self, login_url: str, username: str, password: str) -> None:
        """Know the saved login without signing in (sign-in tests type it)."""
        self._login = (login_url, username, password)
        self.trust(login_url)

    def trust(self, url: str) -> None:
        """Count `url`'s part of the site as the app too (sign-in pages,
        where a real sign-in landed)."""
        if not inside_app(url, *self.roots):
            self.roots = (*self.roots, app_root(url))

    def _login_value(self, value: str) -> str:
        """`{{username}}` / `{{password}}` -> the saved login. The recorded
        step and the exported test keep the placeholder, never the secret."""
        token = value.strip().lower()
        if self._login and token in ("{{username}}", "{{password}}"):
            return self._login[1] if token == "{{username}}" else self._login[2]
        return value

    async def forget_session(self) -> None:
        """Back to signed out: no cookies, nothing stored by the app."""
        assert self.page is not None
        await self.page.context.clear_cookies()
        try:
            await self.page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
        except PlaywrightError:
            pass  # about:blank or a page that forbids storage

    async def sign_in_again(self) -> bool:
        return self._login is not None and await self.sign_in(*self._login)

    async def on_sign_in_screen(self) -> bool:
        """Exactly one visible password box is a sign-in form; change-password
        and sign-up forms have two or more."""
        assert self.page is not None
        try:
            return await self.page.locator("input[type=password]:visible").count() == 1
        except PlaywrightError:
            return False

    async def _sign_in_once(self, login_url: str, username: str, password: str) -> bool | None:
        """Find the password box, the identity box before it, fill both,
        submit. True when the password box is gone afterwards (we got past
        the login screen); None when the server failed the attempt."""
        assert self.page is not None
        await self.goto(login_url)
        password_box = self.page.locator("input[type=password]:visible").first
        if not await self._appears(password_box):
            # Maybe a "Sign in" link/button leads to the form.
            for label in ("Sign in", "Log in", "Login", "Sign In", "Log In"):
                if await self.click_text(label):
                    break
            if not await self._appears(password_box):
                return True  # nothing to sign in to — app is open
        # The identity box is the last visible text-like input before the
        # password box (many apps leave `type` off entirely).
        marked = await self.page.evaluate(
            """() => {
              const pw = [...document.querySelectorAll('input[type=password]')].find(e => e.offsetParent);
              const textLike = [...document.querySelectorAll('input')].filter(e =>
                e.offsetParent && ['', 'text', 'email', 'tel'].includes((e.getAttribute('type') || '').toLowerCase()));
              const before = textLike.filter(e => pw && (e.compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING));
              const pick = before[before.length - 1] || textLike[0];
              if (!pick) return false;
              pick.setAttribute('data-explorer-identity', '1');
              return true;
            }"""
        )
        if not marked:
            return False
        await self.page.locator("[data-explorer-identity]").first.fill(username)
        await password_box.fill(password)
        failed: list[int] = []

        def on_response(response: Any) -> None:
            if response.request.is_navigation_request() and response.status >= 500:
                failed.append(response.status)

        self.page.on("response", on_response)
        try:
            submitted = await self._press_sign_in()
            if not submitted:
                await password_box.press("Enter")
            await self.settle(10000)
        finally:
            self.page.remove_listener("response", on_response)
        if failed:
            return None
        try:
            # Some sign-ins answer slowly: give the login screen time to go.
            await self.page.locator("input[type=password]").first.wait_for(
                state="hidden", timeout=15000
            )
        except PlaywrightError:
            pass
        try:
            return not await self.page.locator("input[type=password]").first.is_visible()
        except PlaywrightError:
            return True

    async def _press_sign_in(self) -> bool:
        assert self.page is not None
        for label in ("Sign in", "Log in", "Login", "Sign In", "Log In", "Continue", "Submit"):
            button = self.page.get_by_role("button", name=label, exact=False).first
            if await button.count() and await button.is_visible():
                await button.click()
                return True
        return False

    async def fingerprint(self) -> str:
        """Cheap "did anything change?" check: address + all of the text + open
        dialogs. Not just the start of the text: a long side menu fills it,
        and dialogs and wizard steps are drawn after it (seen on Catalog BO,
        where "Create" and "Use a template" looked like they did nothing)."""
        assert self.page is not None
        try:
            text = await self.page.evaluate(
                "() => (document.body?.innerText || '') + '|' + "
                "document.querySelectorAll('[role=dialog], dialog[open], .modal.show').length"
            )
        except PlaywrightError:
            text = ""
        # A dead `href="#"` link only appends "#" — that isn't a change.
        return f"{self.page.url.rstrip('#')}::{hash(text)}"

    async def start_fresh_on_resume_prompts(self) -> None:
        """Whether an app asks "resume your saved progress?" depends on what
        earlier runs left behind, so a replay can't rely on seeing it or
        not: whenever it shows, answer 'start over' (Playwright checks before
        every action). Only a screen offering both answers counts — a lone
        'Start over' link on some other screen is left alone."""
        assert self.page is not None
        if self._starts_fresh:
            return
        self._starts_fresh = True
        page = self.page
        fresh = page.get_by_role("button", name=START_FRESH).or_(
            page.get_by_role("link", name=START_FRESH)
        )

        async def answer(button: Any) -> None:
            try:
                if await page.get_by_role("button", name=RESUME_LABEL).count():
                    await button.click(timeout=3000)
                    # Starting over re-renders the screen; let it settle first.
                    await button.wait_for(state="hidden", timeout=10000)
                    await page.evaluate(_DOM_QUIET_JS)
            except PlaywrightError:
                pass  # the prompt went away on its own; nothing to answer

        self._fresh_locator = fresh.first
        await page.add_locator_handler(self._fresh_locator, answer, no_wait_after=True)

    def remember_entry(self) -> None:
        """The page the browser is on now is an entry point (sign-in landed here)."""
        if self.page is not None:
            self.entry_urls.add(self.page.url)
            self.trust(self.page.url)

    @property
    def starts_fresh(self) -> bool:
        return self._starts_fresh

    async def start_fresh_if_asked(self) -> bool:
        """Answer a showing "resume your saved progress?" prompt with 'start
        over' now. The locator handler above only fires before Playwright's
        click/fill actions; choosing an option first just looks for it, so on
        a resume prompt left by the previous attempt (FNOL: "Welcome back,
        James") it failed without the handler ever running. The exported
        test does the same check before every step (`startFreshIfAsked`)."""
        assert self.page is not None
        page = self.page
        fresh = (
            page.get_by_role("button", name=START_FRESH)
            .or_(page.get_by_role("link", name=START_FRESH))
            .filter(visible=True)
            .first
        )
        try:
            if not await fresh.count() or not await page.get_by_role(
                "button", name=RESUME_LABEL
            ).count():
                return False
            await fresh.click(timeout=3000)
            await fresh.wait_for(state="hidden", timeout=10000)
            await page.evaluate(_DOM_QUIET_JS)
            return True
        except PlaywrightError:
            return False  # the handler pressed it already, or the prompt went away

    async def stop_starting_fresh(self) -> None:
        """Hand resume prompts back to whoever drives the browser next (a
        mission about resuming a saved report must see the prompt)."""
        if self.page is not None and self._starts_fresh and getattr(self, "_fresh_locator", None):
            try:
                await self.page.remove_locator_handler(self._fresh_locator)
            except PlaywrightError:
                pass
        self._starts_fresh = False

    async def fill_field(self, label: str, value: str, spec: dict[str, Any] | None = None) -> bool:
        """Type into a field found by what a person reads next to it — or,
        replaying, exactly by the locator that worked before (`spec`)."""
        assert self.page is not None
        value = resolve_relative(self._login_value(value), unique=self.unique)
        self.last_locator = None
        self.last_date_format = None
        self.last_ambiguity = None
        picked_spec = None
        if not spec:
            picked_spec, self.last_ambiguity = await self.pick_named(label, "field")
            if self.last_ambiguity:
                return False  # never type into whichever comes first
        specs = [spec] if spec else [
            # "Search field (Territory)": that very field, found once, first.
            *([picked_spec] if picked_spec else []),
            _role("textbox", label),
            _role("spinbutton", label),
            _role("combobox", label),
            _role("textbox", label, exact=False),
            {"by": "placeholder", "text": label},
            # Some widgets (WaveMaker's search) copy the placeholder onto their
            # wrapper <div>, which the one above finds first: the box inside.
            *([{"by": "css", "selector": f'input[placeholder="{label}"], textarea[placeholder="{label}"]'}] if '"' not in label else []),
            {"by": "label", "text": label, "exact": True},
            *([{"by": "css", "selector": field_after_caption(label)}] if '"' not in label else []),
            # Last: a typeable <div> (chat and rich-text boxes) whose placeholder
            # is drawn from an attribute, not a real placeholder — e.g. an AI
            # chat box named "Chat input" showing "Ask a question...".
            *([{"by": "css", "selector": drawn_placeholder(label)}] if '"' not in label else []),
        ]
        for candidate in specs:
            try:
                target = locate(self.page, candidate).filter(visible=True).first
                if not await target.count() or not await target.evaluate(
                    "e => e.matches('input, textarea, select') || e.isContentEditable"
                ):
                    continue  # a wrapper that only carries the name: not typeable
                self.last_locator = candidate
                if not value.strip():
                    # Clearing only counts if the box really ends up empty —
                    # a picker that keeps its default ("Just now") must not
                    # read as "left blank", or the test reports a false bug.
                    if await target.evaluate("e => e.readOnly === true"):
                        await target.click(timeout=3000)
                        await self.page.keyboard.press("ControlOrMeta+A")
                        await self.page.keyboard.press("Delete")
                        await self.page.keyboard.press("Escape")
                    else:
                        await target.fill("", timeout=5000)
                    return not (await target.input_value()).strip()
                if await target.evaluate("e => e.readOnly === true"):
                    return await self._type_into_picker(target, value)
                if await target.get_attribute("type") == "password":
                    if self._login and self._typed_name == self._login[1] != "":
                        if value != self._login[2]:
                            # A wrong password for the real account locks it
                            # after a few tries: wrong-login tests must use a
                            # made-up name instead.
                            return False
                else:
                    self._typed_name = value
                rows = await self.page.locator(SUGGESTIONS).filter(visible=True).count()
                typed = value
                if _ISO_DATE.match(value) and await target.evaluate(
                    "e => !['date', 'datetime-local', 'month', 'week'].includes(e.type)"
                ):
                    # A date typed into a text box: in the format the field
                    # states ("dd/mm/yyyy"), never one the app can't read.
                    hint, _ = await self._date_hint(target)
                    if hint:
                        typed = date_variants(value, hint)[0]
                        self.last_date_format = hint
                await target.fill(typed, timeout=5000)
                self.last_suggestion = await self._pick_suggestion(target, value, rows)
                return True
            except PlaywrightError:
                continue
        return False

    async def _pick_suggestion(self, box: Any, typed: str, rows_before: int = 0) -> str | None:
        """A type-ahead field ("Employee Name", a city) only takes a value
        picked from its suggestions: pick the one that contains what was
        typed, else (a lookup: "SR" for an Owner shown as "Sam Reed") the
        first one. None when the field offers no suggestions."""
        assert self.page is not None
        lookup = await box.evaluate(LOOKUP_JS)
        busy = self.page.get_by_text(SUGGESTIONS_BUSY).filter(visible=True)
        shown = self.page.locator(SUGGESTIONS).filter(visible=True)
        shown = shown.filter(has_not_text=SUGGESTIONS_BUSY)
        matching = shown.filter(has_text=re.compile(re.escape(typed.strip()[:40]), re.IGNORECASE))
        # Suggestions often say "Searching..." first: wait a little for them.
        for _ in range(10):
            await self.page.wait_for_timeout(300)
            # Unmarked lookups give themselves away: "Searching..." or a
            # list of rows that appeared with the typing.
            lookup = lookup or bool(await busy.count()) or await shown.count() > rows_before
            # Any row only for a lookup: on a plain box a stray open menu
            # must not overwrite what was typed.
            for options in (matching, shown) if lookup else (matching,):
                if await options.count():
                    text = (await options.first.inner_text()).strip()
                    await options.first.click(timeout=3000)
                    return text[:200] or None
            if not lookup:
                return None
        return None

    async def present(self, step: dict[str, Any]) -> bool:
        """Is what this recorded step acts on on screen right now? (Used by
        replays to tell "the app skipped this screen this time" apart from
        "this step is broken".)"""
        assert self.page is not None
        page, do = self.page, step.get("do")
        if step.get("locator") and do in ("click", "fill", "choose"):
            # The very control it used (e.g. "Search field (Territory)", which
            # no name lookup below would find).
            try:
                if await locate(page, step["locator"]).filter(visible=True).count():
                    return True
            except (PlaywrightError, ValueError):
                pass
        if do == "click":
            label = str(step.get("label") or "")
            locators = [
                page.get_by_role("button", name=label, exact=True),
                page.get_by_role("link", name=label, exact=True),
                page.get_by_text(label, exact=True),
            ]
        elif do == "fill":
            field = str(step.get("field") or "")
            locators = [
                page.get_by_role("textbox", name=field, exact=True),
                page.get_by_placeholder(field),
                page.get_by_label(field, exact=True),
                page.get_by_role("textbox", name=field),
            ]
        elif do == "choose":
            option = str(step.get("option") or "")
            locators = [
                page.get_by_role("radio", name=option, exact=True),
                page.get_by_label(option, exact=True),
                page.get_by_role("checkbox", name=option, exact=True),
                page.get_by_role("button", name=option, exact=True),
                page.get_by_text(option, exact=True),
            ]
        elif do == "upload":
            locators = [page.locator("input[type=file]")]
        else:
            return False
        for locator in locators:
            try:
                if await locator.filter(visible=True).count():
                    return True
            except PlaywrightError:
                continue
        return False

    async def press_continue_like(self) -> str | None:
        """Get past a screen the recorded path didn't have (a "you already
        reported something similar" or "welcome back" stop): press its
        continue-style button. Returns the label pressed, or None."""
        assert self.page is not None
        for role in ("button", "link"):
            buttons = self.page.get_by_role(role).filter(visible=True)
            try:
                count = min(await buttons.count(), 40)
                for i in range(count):
                    label = " ".join((await buttons.nth(i).inner_text(timeout=1000)).split())
                    if (
                        label
                        and CONTINUE_LIKE.search(label)
                        and not RESUME_LABEL.search(label)
                        and not looks_final(label)
                    ):
                        before = await self.fingerprint()
                        await buttons.nth(i).click(timeout=5000)
                        if await self.wait_for_change(before, 8000):
                            return label
            except PlaywrightError:
                continue
        return None

    async def _choose_by(self, candidate: dict[str, Any], option: str) -> bool:
        """Select `option` through one locator. Choosing means "make sure
        it's selected": a box a saved draft already ticked is left ticked."""
        assert self.page is not None
        try:
            target = locate(self.page, candidate).filter(visible=True).first
            if not await target.count():
                return False
            if candidate.get("by") in ("select_label", "select_with"):
                await target.select_option(label=option, timeout=5000)
            else:
                checkable = await target.evaluate(
                    "e => e.matches('input[type=checkbox],input[type=radio],[role=checkbox],"
                    "[role=radio]')"
                )
                if not (checkable and await target.is_checked(timeout=2000)):
                    await target.click(timeout=5000)
            self.last_locator = candidate
            return True
        except PlaywrightError:
            return False

    async def upload_file(self, label: str, path: str | list[str]) -> bool:
        """Attach a file the way the page expects it. Upload areas usually
        hide the real <input type=file> behind a drop zone, so set it
        directly; with several, prefer the one labelled `label`. Without any
        such input, press the labelled control and answer the file picker."""
        assert self.page is not None
        inputs = self.page.locator("input[type=file]")
        try:
            count = await inputs.count()
            if count:
                target = inputs.first
                if count > 1 and label:
                    labelled = self.page.get_by_label(label).and_(inputs)
                    if await labelled.count():
                        target = labelled.first
                await target.set_input_files(path, timeout=5000)
                await self.settle()
                return True
            if label:
                async with self.page.expect_file_chooser(timeout=5000) as chooser:
                    await self.page.get_by_text(label).first.click(timeout=3000)
                await (await chooser.value).set_files(path)
                await self.settle()
                return True
        except PlaywrightError:
            pass
        return False

    async def _type_into_picker(self, target: Any, value: str) -> bool:
        """Read-only boxes are usually date/time pickers. Typing into them
        only changes the box's text, not the app's own value (the app then
        rejects the step), so first use the picker like a person: open it,
        move to the month, click the day. Only if no calendar opens, type
        the value in common display formats until one sticks."""
        assert self.page is not None
        if await self._pick_from_calendar(target, value):
            return True
        hint, day_first = await self._date_hint(target)
        self.last_date_format = hint
        for candidate in date_variants(value, hint, day_first):
            await target.evaluate("e => e.removeAttribute('readonly')")
            await target.click(timeout=3000)
            await self.page.keyboard.press("ControlOrMeta+A")
            await self.page.keyboard.type(candidate)
            await self.page.keyboard.press("Tab")
            await self.page.wait_for_timeout(300)
            # Showing the text isn't enough: the app must accept it.
            if (await target.input_value()).strip() and await target.get_attribute(
                "aria-invalid"
            ) != "true":
                return True
        return False

    async def _date_hint(self, target: Any) -> tuple[str | None, bool | None]:
        """(the date format the field states, does the page write the day
        first) — from what the page shows: the field's placeholder, its
        format attributes, title, label; then the page's language (en-US
        writes the month first, most others the day). Never assumed."""
        try:
            said = await target.evaluate(_DATE_SAID_JS)
            lang = str(await target.evaluate("e => document.documentElement.lang || navigator.language || ''"))
        except PlaywrightError:
            return None, None
        hint = next((h for h in map(date_format_hint, said or []) if h), None)
        lang = lang.lower()
        day_first = None if not lang else not (lang in ("en", "en-us") or lang.startswith("en-us"))
        return hint, day_first

    async def _pick_from_calendar(self, target: Any, value: str) -> bool:
        """Open the field's calendar and click the date, whatever the
        framework: it relies only on what is on screen (a popup showing a
        month name and year, arrow buttons, day cells)."""
        assert self.page is not None
        match = re.match(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})", value)
        if not match:
            return False
        wanted = {"year": int(match[1]), "month": int(match[2]), "day": int(match[3])}
        try:
            await target.click(timeout=3000)
            await self.page.wait_for_timeout(500)
            reopened = False
            for _ in range(40):  # arrows for nearby months, the year grid for far ones
                outcome = await self.page.evaluate(_CALENDAR_JS, wanted)
                if outcome == "none" and not reopened:
                    # The calendar was already open and the click toggled it shut.
                    reopened = True
                    await target.click(timeout=3000)
                    await self.page.wait_for_timeout(500)
                    outcome = await self.page.evaluate(_CALENDAR_JS, wanted)
                if outcome == "none":
                    return False
                if outcome == "click":  # an arrow, the header, a year or a month
                    await self.page.locator("[data-explorer-pick]").first.click(timeout=3000)
                    await self.page.wait_for_timeout(300)
                    continue
                await self.page.wait_for_timeout(300)
                if outcome == "pick":
                    await self.page.locator("[data-explorer-pick]").first.click(timeout=3000)
                    await self.page.wait_for_timeout(500)
                    if not (await target.input_value()).strip():
                        # Date-and-time pickers often confirm with a button.
                        for word in ("OK", "Done", "Apply", "Set", "Select"):
                            ok = self.page.get_by_role("button", name=word, exact=True).filter(
                                visible=True
                            )
                            if await ok.count():
                                await ok.first.click(timeout=3000)
                                await self.page.wait_for_timeout(400)
                                break
                    await self.page.keyboard.press("Tab")  # close without cancelling
                    await self.page.wait_for_timeout(300)
                    return bool((await target.input_value()).strip())
        except PlaywrightError:
            return False
        return False

    async def choose(
        self, field_label: str, option: str, spec: dict[str, Any] | None = None
    ) -> bool:
        """Pick an option: a radio/checkbox/button-like option by its text,
        or an option inside a dropdown labelled `field_label` — or,
        replaying, exactly by the locator that worked before (`spec`)."""
        assert self.page is not None
        self.last_locator = None
        self.last_ambiguity = None
        self.last_lookup = None
        self.last_opener = None
        if spec:
            return await self._choose_by(spec, option)
        selects: list[dict[str, Any]] = []
        if field_label:
            selects.append({"by": "select_label", "text": field_label})
        # A dropdown with no linked label: the one that offers this option.
        selects.append({"by": "select_with", "option": option})
        for candidate in selects:
            try:
                select = locate(self.page, candidate).filter(visible=True).first
                if await select.count() and await select.evaluate("e => e.tagName") == "SELECT":
                    await select.select_option(label=option, timeout=5000)
                    # Only if it took: a framework dropdown drawn over a
                    # hidden <select> needs the click path below instead.
                    picked = await select.evaluate(
                        "e => e.selectedIndex < 0 ? '' : e.options[e.selectedIndex].text"
                    )
                    if option.strip().lower() in str(picked).lower():
                        self.last_locator = candidate
                        return True
            except PlaywrightError:
                pass
        # Already selected (a saved draft)? Leave it: clicking its text would
        # untick it. Recorded as that very box, so a replay checks the same.
        for role in ("checkbox", "radio"):
            already = _role(role, option, exact=False)
            try:
                box = locate(self.page, already).filter(visible=True).first
                if await box.count() and await box.is_checked(timeout=2000):
                    self.last_locator = already
                    return True
            except PlaywrightError:
                pass
        for candidate in (
            _role("radio", option),
            {"by": "label", "text": option, "exact": True},
            _role("checkbox", option),
            _role("option", option),
            _role("button", option),
            {"by": "text", "text": option, "exact": True},
            # Last resort: the model's wording is often a shortened label
            # ("Fence" for "Fence or gate").
            _role("checkbox", option, exact=False),
            _role("radio", option, exact=False),
            {"by": "label", "text": option, "exact": False},
        ):
            if await self._choose_by(candidate, option):
                return True
        # Custom dropdowns: open the field, then click the option text. The
        # field is found by its label, or as the first dropdown-like box
        # after its caption (many apps put the caption beside it unlinked);
        # "Search field (Territory)" is the one after that caption.
        if not field_label:
            return False
        picked, self.last_ambiguity = await self.pick_named(field_label, "field")
        if self.last_ambiguity:
            return False  # never open whichever comes first
        openers: list[dict[str, Any]] = [picked] if picked else []
        openers.append({"by": "label", "text": field_label, "exact": False})
        if '"' not in field_label:
            openers.append(
                {
                    "by": "css",
                    "selector": f'xpath=//*[normalize-space(text())="{field_label}"]/following::*['
                    "@role='combobox' or @aria-haspopup or contains(@class,'select')][1]",
                }
            )
        option_shown = self.page.get_by_role("option", name=option, exact=True).or_(
            self.page.get_by_text(option, exact=True)
        ).filter(visible=True)
        for opener_spec in openers:
            try:
                opener = locate(self.page, opener_spec).filter(visible=True).first
                if not await opener.count():
                    continue
                await opener.click(timeout=3000)
                if await self._appears(option_shown.first, 3000):
                    await option_shown.first.click(timeout=3000)
                    self.last_opener = opener_spec
                    return True
                # A lookup shows nothing (or "Loading") until you type: type
                # the option into it and pick the matching suggestion.
                if await opener.evaluate("e => e.matches('input, textarea')"):
                    await opener.fill(option, timeout=5000)
                    suggestion = await self._pick_suggestion(opener, option)
                    if suggestion:
                        self.last_lookup = (opener_spec, suggestion)
                        return True
                await self.page.keyboard.press("Escape")
            except PlaywrightError:
                continue
        return False

    async def _appears(self, locator: Any, timeout_ms: int = 10000) -> bool:
        try:
            await locator.wait_for(state="visible", timeout=timeout_ms)
            return True
        except PlaywrightError:
            return False


def storage_state_from(secret: bytes) -> dict[str, Any] | None:
    try:
        parsed = json.loads(secret)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) and "cookies" in parsed else None
