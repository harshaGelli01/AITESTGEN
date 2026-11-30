"""Discovery Strategy Manager — decides, per page, whether plain HTTP found
what the page offers. Deterministic: no AI, the same inputs always give the
same decision, and every decision carries a reason code and text.

Rules run in order; the first match wins (plan §3):

* FAILED — fetch error after retries, 4xx/5xx, a blocked address or redirect.
* BROWSER_REQUIRED — sign-in required (standard_login apps); an SPA shell
  (thin text AND an empty mount point or a "JavaScript required" notice);
  a meta-refresh redirect with no readable target.
* BROWSER_RECOMMENDED — readable text, but SPA markers AND navigation that
  only works with JavaScript AND low coverage (no sitemap, few pages yet).
* HTTP_SUFFICIENT — everything else.

Never on one signal alone: few links alone, or an SPA marker on a page that
has its content (a server-rendered Next.js page), stays HTTP_SUFFICIENT.
"""

from dataclasses import dataclass

from accessibility_worker.html_extract import PageSignals
from accessibility_worker.settings import Thresholds

HTTP_SUFFICIENT = "HTTP_SUFFICIENT"
BROWSER_REQUIRED = "BROWSER_REQUIRED"
BROWSER_RECOMMENDED = "BROWSER_RECOMMENDED"
FAILED = "FAILED"

_FAILED_TEXT = {
    "network_error": "The page didn't respond.",
    "blocked_address": "The address isn't allowed (private or internal network).",
    "blocked_redirect": "It redirects outside the application or to a domain that isn't approved.",
    "too_large": "The page is larger than the 5 MB limit.",
}


@dataclass(frozen=True)
class Decision:
    kind: str
    reason_code: str
    reason: str


@dataclass(frozen=True)
class SiteContext:
    sitemap_urls_found: int
    pages_visited: int
    auth_method: str
    # The run is signed in: a password field alone (a change-password form)
    # no longer means the page is behind sign-in; only being sent to the
    # login page (or a 401) does.
    signed_in: bool = False


def failed(code: str, status: int | None = None) -> Decision:
    if code in ("http_4xx", "http_5xx"):
        return Decision(FAILED, code, f"The page answered with HTTP {status}.")
    return Decision(FAILED, code, _FAILED_TEXT.get(code, "The page couldn't be loaded."))


def sign_in_required() -> Decision:
    return Decision(BROWSER_REQUIRED, "sign_in_required", "This page is behind sign-in.")


def decide(signals: PageSignals, site: SiteContext, t: Thresholds) -> Decision:
    status = signals.status or 0
    needs_sign_in = site.auth_method == "standard_login"
    login_form = signals.login_form and not site.signed_in
    if needs_sign_in and (signals.redirected_to_login or login_form or status == 401):
        return sign_in_required()
    if status >= 500:
        return failed("http_5xx", status)
    if status >= 400:
        return failed("http_4xx", status)

    thin = signals.visible_text_chars < t.text_min
    empty_mount = (
        signals.mount_text_chars is not None and signals.mount_text_chars <= t.mount_text_max
    )
    if thin and (empty_mount or signals.noscript_js_required):
        return Decision(
            BROWSER_REQUIRED,
            "spa_shell",
            "The page builds its content with JavaScript; plain HTTP sees an empty shell.",
        )
    if signals.meta_refresh_only and not signals.meta_refresh_target:
        return Decision(
            BROWSER_REQUIRED, "js_redirect", "The page redirects in a way only a browser follows."
        )

    spa_marker = (
        signals.mount_text_chars is not None
        or signals.noscript_js_required
        or signals.inline_script_chars >= t.bundle_chars_min
    )
    js_only_nav = (
        signals.nav_present
        and signals.nav_hrefless_items >= t.nav_hrefless_min
        and signals.nav_href_links == 0
    )
    low_coverage = site.sitemap_urls_found == 0 and site.pages_visited < t.coverage_low_pages
    if not thin and spa_marker and js_only_nav and low_coverage:
        return Decision(
            BROWSER_RECOMMENDED,
            "nav_needs_js",
            "The page's navigation only works with JavaScript, so its links can't be followed over HTTP.",
        )
    return Decision(HTTP_SUFFICIENT, "server_rendered", "Read over HTTP.")
