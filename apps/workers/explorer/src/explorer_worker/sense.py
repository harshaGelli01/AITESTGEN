"""Small, pure judgement helpers used by the understanding loop — no I/O, so
they're the unit-tested core (tests/test_sense.py)."""

import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

_ID_SEGMENT = re.compile(
    r"^(\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,}|[A-Z]{1,4}-?\d{3,}"
    # generated ids mixing letters and digits (FNOL-W84R-7NRY, nanoid
    # V1StGXR8_Z5jdHi6B): 6+ id characters with at least 3 digits, so words
    # like "settings-v2" stay words
    r"|(?=(?:[^\d]*\d){3})[A-Za-z0-9_-]{6,})$",
    re.IGNORECASE,
)
_LOGOUT = re.compile(r"\b(log ?out|sign ?out|logoff)\b", re.IGNORECASE)
_SKIP_SCHEMES = ("mailto:", "tel:", "javascript:", "data:", "blob:")
_FILE_EXT = re.compile(r"\.(pdf|zip|csv|xlsx?|docx?|png|jpe?g|gif|svg|mp4|exe|dmg)$", re.IGNORECASE)


_INDEX_FILE = re.compile(r"/(index|default)\.(html?|aspx?|php|jsp)$", re.IGNORECASE)
_DEFAULT_PORT = re.compile(r":(80|443)$")


def _collapse(route: str) -> str:
    return "/".join("{id}" if _ID_SEGMENT.match(seg) else seg for seg in route.split("/"))


# Query keys that switch between views of one page (`?view=owe`, `?tab=cards`):
# their word values name different places, unlike ids, search text or sorting.
_VIEW_KEYS = re.compile(r"^(view|tab|section|panel|mode|type|status|category)$", re.IGNORECASE)
_WORD = re.compile(r"^[A-Za-z][A-Za-z_-]{1,30}$")


def _query_keys(query: str) -> str:
    kept = set()
    for kv in query.split("&"):
        key, _, value = kv.partition("=")
        if key:
            view = _VIEW_KEYS.match(key) and _WORD.match(value)
            kept.add(f"{key}={value.lower()}" if view else key)
    return "&".join(sorted(kept))


def url_pattern(url: str) -> str:
    """One name per place in the app, whatever the framework routes on:

    - path routes (React Router, Next.js, Angular, server pages):
      `/customers/17` and `/customers/9031` are `/customers/{id}`;
    - query strings: values dropped, keys kept (sorted) — also inside a
      hash route (`#/claim?ref=A` = `#/claim?ref=B`);
    - hash routes (`#/claims`, hashbang `#!/claims`) are kept: single-page
      apps route on them. A plain in-page anchor (`#billing`, `#top`) is
      not a route and is dropped.
    - the same page written differently is one place: scheme, default
      port, trailing slashes, `index.html`, an empty `#/`."""
    parts = urlsplit(url)
    path = _collapse(_INDEX_FILE.sub("", parts.path)).rstrip("/") or "/"
    route, _, route_query = parts.fragment.lstrip("!").partition("?")
    # ponytail: a hash route must start with "/" (`#/x`, `#!/x`); a router
    # using bare words (`#customers`) reads as an anchor. Treat those as
    # routes too if such an app turns up.
    route = _collapse(route).rstrip("/") if route.startswith("/") else ""
    fragment = route + (f"?{_query_keys(route_query)}" if route and route_query else "")
    netloc = _DEFAULT_PORT.sub("", parts.netloc.lower())
    return urlunsplit(("", netloc, path, _query_keys(parts.query), fragment))


def same_place(landed: str, target: str) -> bool:
    """Did opening `target` arrive there? Landing on the same place, or
    somewhere inside it (`/orders/7` → `/orders/7/summary`, a common
    redirect), counts; being sent elsewhere (home, sign-in) doesn't."""
    here, there = url_pattern(landed), url_pattern(target)
    return here == there or here.startswith(there.rstrip("/") + "/")


def app_root(url: str) -> str:
    """The application's own part of its site: its address up to the last
    '/' (`https://host/crm/Denali/` stays that; `https://host/login` is the
    whole host). Other apps on the same host sit outside it."""
    parts = urlsplit(url)
    path = parts.path[: parts.path.rfind("/") + 1] or "/"
    return f"{parts.scheme}://{parts.netloc}{path}"


def inside_app(url: str, *roots: str) -> bool:
    """Is `url` within one of the app roots (see `app_root`)? http/https and
    default ports don't matter; anything that isn't a web address
    (about:blank) never counts as leaving."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return True
    host = _DEFAULT_PORT.sub("", parts.netloc.lower())
    path = (parts.path or "/").lower().rstrip("/") + "/"
    for root in roots:
        r = urlsplit(root)
        if host == _DEFAULT_PORT.sub("", r.netloc.lower()) and path.startswith(
            (r.path or "/").lower().rstrip("/") + "/"
        ):
            return True
    return False


_WEB_ADDRESS = re.compile(r"https?://[^\s\"'<>)]+", re.I)


def named_addresses(*texts: str | None) -> tuple[str, ...]:
    """Web addresses the user wrote into a goal, request or notes: the only
    places outside the app Explorer may go."""
    found = (m.rstrip(".,;:!?") for t in texts if t for m in _WEB_ADDRESS.findall(t))
    return tuple(dict.fromkeys(found))


def is_explorable_link(href: str, roots: str | tuple[str, ...], text: str = "") -> bool:
    if not href or href.startswith(_SKIP_SCHEMES) or href == "#":
        return False
    if _LOGOUT.search(text) or _LOGOUT.search(href.replace("-", " ").replace("_", " ")):
        return False
    if _FILE_EXT.search(urlsplit(href).path):
        return False
    return inside_app(href, *((roots,) if isinstance(roots, str) else roots))


def is_sign_out(label: str) -> bool:
    return bool(_LOGOUT.search(label))


def is_risky_label(label: str) -> bool:
    """Words we never click during understanding — they change or destroy
    data, or end the session. A bin/trash icon counts as delete."""
    return "🗑" in label or bool(
        re.search(
            r"\b(delete|remove|destroy|cancel (policy|order|account)|deactivate|approve|reject|pay|"
            r"purchase|checkout|submit|save|confirm|send|transfer|archive|reset|log ?out|sign ?out|"
            r"close (\w+ ){0,2}account|grant (\w+ ){0,2}(admin|administrator|role|rights|access)|"
            r"trash|bin)\b",
            label,
            re.IGNORECASE,
        )
    )


def plain_label(text: str) -> str:
    """Words only, lower case: the model names "💳 CARDS ›" as "Cards"."""
    return " ".join(re.sub(r"[^\w&]+", " ", text).lower().split())


def page_link(inventory: dict[str, Any], label: str) -> str | None:
    """The address a visible link with this label opens, when it opens a
    real page (not `#`). Pressing such a link only navigates."""
    want = plain_label(label)
    for item in inventory.get("links", []):
        href = item.get("href") or ""
        if href and "#" not in href and plain_label(item.get("text") or "") == want:
            return href
    return None


def is_risky_link(label: str, href: str) -> bool:
    """A link only opens a page, so words that name a page ("Payment &
    Transfer", "Send money") are fine to follow — only links that end the
    session or destroy something are skipped."""
    words = f"{label} {urlsplit(href).path.replace('-', ' ').replace('_', ' ').replace('/', ' ')}"
    return bool(
        _LOGOUT.search(words)
        or re.search(r"\b(delete|remove|destroy|deactivate)\b", words, re.IGNORECASE)
    )


def looks_final(label: str) -> bool:
    """Would pressing this commit something for real? Postponing or moving on
    ("Skip - send photos later", "Continue") is not final even if it
    contains a risky word."""
    if re.search(r"\b(skip|later|continue|next|back|cancel)\b", label, re.IGNORECASE):
        return False
    return is_risky_label(label)


def screen_signature(entity: str | None, view_kind: str, mode: str | None, name: str) -> str:
    """Identity of a screen by *meaning*. Falls back to the screen name when
    the model couldn't name a business entity (dashboards, settings...)."""

    def norm(value: str | None) -> str:
        cleaned = re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()
        # crude singularisation so "Quotes" and "Quote" merge
        return " ".join(
            w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in cleaned.split()
        )

    subject = norm(entity) or norm(name)
    # Every step of a form/wizard is its own screen even though they all
    # work on the same business thing (FNOL: policy step, vehicle step...).
    if norm(view_kind) in ("wizard", "form") and entity:
        subject = f"{norm(entity)}/{norm(name)}"
    return f"{subject}|{norm(view_kind) or 'other'}|{norm(mode)}"


_SEVERITY_WEIGHT = {"high": 12, "medium": 5, "low": 2}


def health_score(issues: list[tuple[str, int]], pages_seen: int) -> int:
    """0-100. Each (severity, occurrences) costs points; repeated issues cost
    a little more but saturate so one noisy endpoint can't zero the score.
    Scaled by how much of the app was seen, so 3 problems on 40 screens hurts
    less than 3 problems on 4 screens."""
    if pages_seen <= 0:
        return 0
    penalty = 0.0
    for severity, occurrences in issues:
        weight = _SEVERITY_WEIGHT.get(severity, 2)
        penalty += weight * min(1 + (occurrences - 1) * 0.25, 2.0)
    scale = max(0.5, min(1.5, 10 / pages_seen))
    return max(0, min(100, round(100 - penalty * scale)))


REQUIREMENTS_FIRST_BELOW = 60


def health_label(score: int) -> str:
    if score >= 85:
        return "Healthy"
    if score >= REQUIREMENTS_FIRST_BELOW:
        return "Some problems"
    return "Unhealthy"


_NEEDS_HUMAN = re.compile(
    r"\b(delete|remove|destroy|deactivate|terminate|pay|buy|sell|redeem|purchase|checkout|check out|transfer|"
    r"withdraw|password|approve|reject|decline|archive|refund|place order|log ?out|sign ?out|"
    # A plain "Reset" only clears a form or its filters; resetting data does not.
    r"reset (?:\w+ ){0,2}(?:account|data|settings|everything|all)|"
    r"cancel (?:\w+ ){0,3}(policy|order|account|subscription|claim)|"
    r"close (?:\w+ ){0,2}account|grant (?:\w+ ){0,2}(?:admin|administrator|role|rights|access))\b",
    re.IGNORECASE,
)


def needs_human_ok(label: str, goal: str = "") -> bool:
    """Actions Explorer never takes on its own, in any environment: they
    destroy data, move money, make business decisions or end the session.
    A plain button that carries out the task's risky action counts too:
    "Cancel" while the task is cancelling a policy."""
    if _NEEDS_HUMAN.search(label):
        return True
    risky = _NEEDS_HUMAN.search(goal)
    return bool(risky) and risky.group(0).split()[0].lower() in plain_label(label).split()


def may_commit(label: str, non_production: bool) -> bool:
    """May a mission press a final Save/Submit/Create? Only on a test
    environment, and never for anything that needs a human's OK."""
    return non_production and not needs_human_ok(label)


_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"]  # fmt: skip


# A date format a field states (its placeholder, title, data-format…):
# "dd/mm/yyyy", "MM-DD-YYYY", "DD MMM YYYY", "yyyy.mm.dd", "MMM d, yyyy".
_FORMAT_TOKEN = re.compile(r"(yyyy|yy|mmmm|mmm|mm|m|dd|d)", re.I)
_FORMAT_HINT = re.compile(r"^\s*(?:(?:yyyy|yy|mmmm|mmm|mm|m|dd|d)[\s./,-]*){3}\s*$", re.I)


def date_format_hint(text: str) -> str | None:
    """The date format a field states, or None ("Enter a date" states
    none). Read from what the page shows — never assumed."""
    for part in re.split(r"[()\[\]]|\be\.g\.|\bformat:?", str(text or ""), flags=re.I):
        part = part.strip()
        if _FORMAT_HINT.match(part):
            tokens = {t.lower()[0] for t in _FORMAT_TOKEN.findall(part)}
            if tokens == {"y", "m", "d"}:
                return part
    return None


def format_date(year: int, month: int, day: int, fmt: str) -> str:
    """The date written the way `fmt` (a date_format_hint) shows it."""
    mon = _MONTHS[month - 1]
    parts = {
        "yyyy": f"{year:04d}",
        "yy": f"{year % 100:02d}",
        "mmmm": mon,
        "mmm": mon[:3],
        "mm": f"{month:02d}",
        "m": str(month),
        "dd": f"{day:02d}",
        "d": str(day),
    }
    return _FORMAT_TOKEN.sub(lambda m: parts[m.group(0).lower()], fmt)


def date_variants(value: str, hint: str | None = None, day_first: bool | None = None) -> list[str]:
    """Ways to type a date into a field that only accepts its own display
    format. A format the field states (`hint`) is the only one tried besides
    the raw value: guessing others can slip in a different date the box
    shows but the app never takes (mm/dd typed into a dd/mm field). With none
    stated, day-first and month-first are both tried, the page's locale
    (`day_first`) deciding which comes first."""
    match = re.match(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})", value)
    if not match:
        return [value]
    year, month, day = int(match[1]), int(match[2]), int(match[3])
    if not 1 <= month <= 12:
        return [value]
    if hint:
        return list(dict.fromkeys([format_date(year, month, day, hint), value]))
    mon = _MONTHS[month - 1]
    by_month = f"{month:02d}/{day:02d}/{year}"
    by_day = f"{day:02d}/{month:02d}/{year}"
    candidates = [
        value,
        f"{mon[:3]} {day}, {year}",
        *([by_day, by_month] if day_first else [by_month, by_day]),
        f"{year}-{month:02d}-{day:02d}",
        f"{day:02d}-{month:02d}-{year}",
        f"{mon} {day}, {year}",
        f"{day} {mon[:3]} {year}",
    ]
    return list(dict.fromkeys(candidates))


# Does the app keep progress per account (a saved draft, a cart)? Parallel
# agents on one account would overwrite each other's state there — and report
# the mess as app bugs. Decided from what a screen lets you DO, never from its
# prose: "Users review the draft terms" (a document) mentions a draft but
# offers nothing to resume, and once made a whole CRM run serial and skipped
# every page-quality check.
#   Buttons that act on the account's saved progress. Not "Save Draft" /
#   "Discard Draft" in a record editor: that drafts one record and never
#   brings up a "resume where you left off?" prompt. "resume" alone is often
#   a CV ("Upload resume"): only resuming work counts.
_STATE_ACTION = re.compile(
    r"^\s*resume\s*$|\b(pick up where|carry on (where|with)|where (you|i) left off|"
    r"continue (where|my|your|(the |a )?(saved|draft|unfinished))|"
    r"resume (your |my |the |a )?(saved |unfinished )?(report|progress|application|draft|"
    r"claim|order|form|checkout)|"
    r"save (and|&) (exit|finish later|continue later)|finish later|"
    r"add to (cart|basket|bag)|(view|go to|my) (cart|basket|bag)|checkout)\b",
    re.IGNORECASE,
)
#   A screen that IS the store of saved work (its own title), when it has
#   something to act on.
_STATE_SCREEN = re.compile(
    r"^\s*((my |saved |your )?(drafts?|shopping cart|cart|basket|bag)|"
    r"(resume|continue) (your |my |a |the )?(saved |unfinished )?\w+)\s*$",
    re.IGNORECASE,
)
# The "start fresh" answer to a "resume your saved progress?" prompt.
START_FRESH = re.compile(r"^\s*(start (over|again|fresh|afresh|a new)|discard|begin again)\b", re.I)
# FNOL words it "Pick up where you left off" — missing that left every
# replayed test stuck on the prompt (the handler only answers it when it
# recognises the resume button).
RESUME_LABEL = re.compile(
    r"\b(resume|pick up where|carry on (where|with)|continue (where|my|your|saved))\b",
    re.IGNORECASE,
)
# The way past an in-between screen a recorded path didn't have ("this is a
# separate event — continue", "not now", "skip"). Never the resume answer:
# that would load an old draft instead of the test's own steps.
CONTINUE_LIKE = re.compile(
    r"^\s*(continue|next|proceed|skip|not now|no,? thanks|"
    r"(this|it)( is|'s) (a )?(new|different|separate)|report (it )?(anyway|separately))\b",
    re.IGNORECASE,
)

# The answers that wave away a warning an app shows only sometimes (a
# possible duplicate, an upsell). Whether it shows depends on what earlier
# runs left behind, so a test must not insist on pressing it.
DISMISS_LIKE = re.compile(
    r"^\s*(not now|no,? thanks|(this|it)( is|'s) (a )?(new|different|separate)|"
    r"report (it )?(anyway|separately))\b",
    re.IGNORECASE,
)


def keeps_state(screens: list[tuple[str, list[dict]]]) -> bool:
    """`screens` is (name, actions) per screen. True only when a screen
    offers to resume / save-and-exit progress or a cart, or is itself the
    drafts/cart page with something to act on. The model-written purpose is
    deliberately not read: it describes content (a "draft" policy) as
    readily as a feature.
    ponytail: label patterns over recorded buttons; a per-app 'keeps state'
    answer from the user would be the exact version."""
    for name, actions in screens:
        labels = [str(a.get("label") or "") for a in actions or []]
        if any(_STATE_ACTION.search(label) for label in labels):
            return True
        if labels and _STATE_SCREEN.match(name or ""):
            return True
    return False


def resumes_saved_progress(script: list[dict]) -> bool:
    """Does this recorded test deliberately pick 'resume' on a saved-progress
    prompt? Then that prompt is the point of the test, not an interruption."""
    return any(
        s.get("do") in ("click", "choose")
        and RESUME_LABEL.search(str(s.get("label") or s.get("option") or ""))
        for s in script
    )


_RELATIVE = re.compile(r"\{\{\s*(today|now)\s*(?:([+-])\s*(\d+)\s*([dhm]))?\s*\}\}", re.IGNORECASE)


_UNIQUE = re.compile(r"\{\{\s*unique\s*\}\}", re.IGNORECASE)


def resolve_relative(value: str, now: datetime | None = None, unique: str = "") -> str:
    """`{{today+1d}}` -> tomorrow as YYYY-MM-DD, `{{now-2h}}` -> YYYY-MM-DD
    HH:MM. Worked out each time the step runs, so a 'future date is
    rejected' test is still about the future when it is replayed later.
    `{{unique}}` -> this run's own stamp: a name saved by one run is never a
    duplicate in the next (the same stamp all through one run, so the test
    finds the record it just created)."""
    now = now or datetime.now()
    value = _UNIQUE.sub(unique or format(int(now.timestamp() * 1000), "x")[-7:], value)

    def one(m: re.Match[str]) -> str:
        amount = int(m[3] or 0) * (-1 if m[2] == "-" else 1)
        unit = (m[4] or "d").lower()
        moment = now + timedelta(**{{"d": "days", "h": "hours", "m": "minutes"}[unit]: amount})
        return moment.strftime("%Y-%m-%d" if m[1].lower() == "today" else "%Y-%m-%d %H:%M")

    return _RELATIVE.sub(one, value)


# A walk that keeps landing on the same screens is going in circles (seen on
# FNOL: Add claim photos <-> Claim status for 30 minutes). A real task moves
# forward; these thresholds leave room for an honest back-and-forth or two.
CYCLE_REPEATS = 3
MAX_VISITS_PER_SCREEN = 4


def refused_calls(calls: list[tuple[str, str, int]]) -> str:
    """The data calls the server refused (4xx/5xx), e.g. 'POST //app/api/leads -> 422'."""
    return "; ".join(f"{m} {url_pattern(u)} -> {s}" for m, u, s in calls if s >= 400)[:400]


def entered_something_new(entered: list[str], seen: set[str]) -> bool:
    """Did this partial fill put new values on the form? Filling a long form
    in parts (7 fields, then an Account lookup, then a contact) is progress,
    not going in circles: counting each part as landing on the form again
    stopped most CRM missions and scenario walks after 3 actions. Values it
    already entered are what a stuck walk repeats, and those still count."""
    new = [e for e in entered if e not in seen]
    seen.update(new)
    return bool(new)


def going_in_circles(
    screens: list[str],
    repeats: int = CYCLE_REPEATS,
    max_visits: int = MAX_VISITS_PER_SCREEN,
) -> str | None:
    """The screens a walk has landed on, in order. Returns a plain sentence
    when the tail is the same 1-3 screens repeating `repeats` times, or one
    screen has been landed on more than `max_visits` times (Settings →
    Explorer limits)."""
    for period in (1, 2, 3):
        span = period * repeats
        if len(screens) >= span:
            tail = screens[-span:]
            loop = tail[:period]
            if all(tail[i] == loop[i % period] for i in range(span)):
                if period == 1:
                    return f"stayed on {loop[0]} {repeats} times without moving on"
                return "kept going round " + " → ".join(loop) + f" ({repeats} times)"
    counts: dict[str, int] = {}
    for name in screens:
        counts[name] = counts.get(name, 0) + 1
        if counts[name] > max_visits:
            return f"came back to {name} {counts[name]} times without finishing"
    return None


def _route_url(url: str) -> str:
    # "/app/", "/app/#" and "/app/#/" are the same entry; "#/Inner" is not.
    return url.rstrip("/").removesuffix("#/").removesuffix("#").rstrip("/")


def route_starts_at_entry(script: list[dict[str, str]], entry_urls: set[str]) -> bool:
    """A test's route is replayable in any clean browser, for any app, only if
    it begins by opening an entry point (the app's start address or where
    sign-in lands) and then gets everywhere else by the user's own actions.
    Opening an inner page by its address worked live only because that
    browser still held the earlier steps' state (a wizard's answers, a
    selected record); a fresh browser lands somewhere else."""
    if not script or script[0].get("do") != "goto":
        return False
    entries = {_route_url(u) for u in entry_urls}
    if _route_url(str(script[0].get("url") or "")) not in entries:
        return False
    return not any(step.get("do") == "goto" for step in script[1:])


# Scenarios that are themselves about resuming saved progress; every other
# scenario starts fresh, so a draft left by an earlier run never steers it.
_ABOUT_RESUMING = re.compile(
    r"\b(resum\w*|pick(s|ed|ing)? up where|unfinished|saved (claim|draft|report|"
    r"progress|application|form|order|cart)|continue later|save and (exit|return)|draft)\b",
    re.I,
)


def about_resuming(text: str) -> bool:
    return bool(_ABOUT_RESUMING.search(text or ""))
