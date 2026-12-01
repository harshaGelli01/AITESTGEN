"""The AI guard at Explorer's screen capture (Eyes.look), where app text first
enters Explorer.

The page's text is gathered per block (a paragraph, a cell, a button), so an
instruction split by inline tags stays one piece. Each piece is checked
(hidden characters, plain rules, the injection classifier). Then:
- a flagged piece the user can see is covered with a black box for the
  screenshot (removed again right after it);
- a flagged piece the user can't see (display:none, tiny, same colour as its
  background) is reported as a hidden snippet;
- the flagged text is replaced by REDACTION everywhere Explorer reads the
  screen (aria snapshot, body text, labels), so no prompt ever carries it.

Text inside images and canvas is not covered: that needs OCR."""

import asyncio
import logging
import re
from typing import Any

from ai_guard.check import check_untrusted
from ai_guard.rules import INVISIBLE, REDACTION, Finding

logger = logging.getLogger(__name__)

HIDDEN_SNIPPETS = 5
SNIPPET_CHARS = 120

# Every text node, grouped by its nearest block ancestor and by whether a
# person can see it. Each group's block gets `data-vantage-guard-i`.
_COLLECT_JS = r"""
() => {
  const BLOCK = new Set(['block', 'flex', 'grid', 'list-item', 'table', 'table-cell',
    'table-row', 'table-caption', 'flow-root', 'inline-block', 'inline-flex',
    'inline-grid', '-webkit-box']);
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE']);
  const rgba = (c) => {
    const m = (c || '').match(/[\d.]+/g) || [];
    return m.length >= 3 ? [+m[0], +m[1], +m[2], m.length > 3 ? +m[3] : 1] : [0, 0, 0, 0];
  };
  const background = (el) => {
    for (let e = el; e; e = e.parentElement) {
      const c = rgba(getComputedStyle(e).backgroundColor);
      if (c[3] > 0.5) return c;
    }
    return [255, 255, 255, 1];
  };
  const seen = new Map();
  const shown = (el) => {
    if (seen.has(el)) return seen.get(el);
    let ok = true;
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'none' || s.visibility === 'hidden' || s.visibility === 'collapse'
          || parseFloat(s.opacity) === 0) { ok = false; break; }
    }
    if (ok) {
      const s = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      const fg = rgba(s.color), bg = background(el);
      ok = parseFloat(s.fontSize) >= 4 && r.width >= 2 && r.height >= 2
        && r.right + scrollX > 0 && r.bottom + scrollY > 0 && fg[3] > 0.1
        && ![0, 1, 2].every((k) => Math.abs(fg[k] - bg[k]) < 10);
    }
    seen.set(el, ok);
    return ok;
  };
  const groups = new Map();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node, count = 0;
  while ((node = walker.nextNode()) && count++ < 20000) {
    const el = node.parentElement;
    // whitespace-only nodes are kept: they separate words split by inline tags
    if (!el || SKIP.has(el.tagName) || !node.nodeValue) continue;
    let block = el;
    while (block !== document.body) {
      const d = getComputedStyle(block).display;
      if (d === 'none' || BLOCK.has(d)) break;
      block = block.parentElement;
    }
    if (!groups.has(block)) groups.set(block, {seen: [], hidden: []});
    groups.get(block)[shown(el) ? 'seen' : 'hidden'].push(node.nodeValue);
  }
  const out = [];
  for (const [block, g] of groups) {
    for (const visible of [true, false]) {
      const parts = visible ? g.seen : g.hidden;
      const text = parts.join('').replace(/\s+/g, ' ').trim().slice(0, 1000);
      if (!text || out.length >= 3000) continue;
      // Text straight under <body> has no box of its own to cover: covering
      // the body would black out the whole screenshot. It is still redacted.
      const coverable = visible && block !== document.body;
      if (coverable) block.setAttribute('data-vantage-guard-i', String(out.length));
      out.push({i: out.length, text, visible, coverable});
    }
  }
  return out;
}
"""

_COVER_JS = r"""
(indexes) => {
  for (const i of indexes) {
    const el = document.querySelector(`[data-vantage-guard-i="${i}"]`);
    if (!el) continue;
    const r = el.getBoundingClientRect();
    const box = document.createElement('div');
    box.setAttribute('data-vantage-guard', '');
    box.style.cssText = `position:fixed;left:${r.left}px;top:${r.top}px;width:${r.width}px;`
      + `height:${r.height}px;background:#000;z-index:2147483647;pointer-events:none`;
    document.documentElement.appendChild(box);
  }
}
"""

_CLEAR_JS = r"""
() => {
  document.querySelectorAll('[data-vantage-guard]').forEach((e) => e.remove());
  const marked = document.querySelectorAll('[data-vantage-guard-i]');
  marked.forEach((e) => e.removeAttribute('data-vantage-guard-i'));
}
"""


def _flags(findings: list[Finding]) -> list[Finding]:
    """Findings that mean "this is an instruction" (not just stray marks)."""
    return [
        f
        for f in findings
        if f.category != "hidden" or all(0xE0000 <= ord(c) <= 0xE007F for c in f.phrase)
    ]


def _redact_everywhere(value: Any, phrases: list[re.Pattern[str]]) -> Any:
    if isinstance(value, str):
        value = INVISIBLE.sub("", value)
        for pattern in phrases:
            value = pattern.sub(REDACTION, value)
        return value
    if isinstance(value, list):
        return [_redact_everywhere(v, phrases) for v in value]
    if isinstance(value, dict):
        return {k: _redact_everywhere(v, phrases) for k, v in value.items()}
    return value


def _phrase_pattern(text: str) -> re.Pattern[str] | None:
    words = INVISIBLE.sub("", text).split()
    if not words:
        return None
    # Whole words only: a flagged "Save" must not change "Saved" or "Google".
    return re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)")


async def guard_screen(page: Any, inventory: dict[str, Any]) -> dict[str, Any]:
    """Check the screen's text, cover what is flagged, redact it from
    `inventory` (in place) and return {"masked": int, "hidden": [snippets]}.
    Call `clear_guard(page)` after the screenshot."""
    items: list[dict[str, Any]] = await page.evaluate(_COLLECT_JS)
    if not items:
        return {"masked": 0, "hidden": []}
    joined = "\n".join(item["text"] for item in items)
    starts, offset = [], 0
    for item in items:
        starts.append(offset)
        offset += len(item["text"]) + 1
    _, findings = await asyncio.to_thread(check_untrusted, joined)
    flags = _flags(findings)
    if not flags:
        return {"masked": 0, "hidden": []}
    flagged: set[int] = set()
    phrases: list[re.Pattern[str]] = []
    for f in flags:
        for n, item in enumerate(items):
            start, end = starts[n], starts[n] + len(item["text"])
            if f.start < end and start < f.end:
                flagged.add(n)
                part = joined[max(f.start, start) : min(f.end, end)]
                if (pattern := _phrase_pattern(part)) is not None:
                    phrases.append(pattern)
    covered = [items[n]["i"] for n in sorted(flagged) if items[n].get("coverable")]
    hidden = [items[n]["text"][:SNIPPET_CHARS] for n in sorted(flagged) if not items[n]["visible"]]
    await page.evaluate(_COVER_JS, covered)
    for key, value in list(inventory.items()):
        inventory[key] = _redact_everywhere(value, phrases)
    if hidden:
        logger.warning(
            "AI guard: hidden text on %s tries to instruct the AI: %s", page.url, hidden[:3]
        )
    from explorer_worker import llm  # llm reports guard events for the current run

    llm.report_guard(flags)
    return {"masked": len(covered), "hidden": hidden[:HIDDEN_SNIPPETS]}


async def clear_guard(page: Any) -> None:
    await page.evaluate(_CLEAR_JS)
