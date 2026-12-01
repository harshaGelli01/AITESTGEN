"""Discovery Strategy Manager: every rule and guard rail, and thresholds
overridden through settings."""

import pytest
from accessibility_worker.html_extract import PageSignals, extract
from accessibility_worker.settings import Thresholds
from accessibility_worker.strategy import SiteContext, decide

T = Thresholds()
NO_SITEMAP = SiteContext(sitemap_urls_found=0, pages_visited=0, auth_method="none")


def signals(**kw: object) -> PageSignals:
    base = {"status": 200, "content_type": "text/html", "visible_text_chars": 1000}
    base.update(kw)
    return PageSignals(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("page", "site", "kind", "code"),
    [
        (signals(status=500), NO_SITEMAP, "FAILED", "http_5xx"),
        (signals(status=404), NO_SITEMAP, "FAILED", "http_4xx"),
        (
            signals(login_form=True),
            SiteContext(0, 0, "standard_login"),
            "BROWSER_REQUIRED",
            "sign_in_required",
        ),
        (
            signals(redirected_to_login=True),
            SiteContext(0, 0, "standard_login"),
            "BROWSER_REQUIRED",
            "sign_in_required",
        ),
        (
            signals(status=401),
            SiteContext(0, 0, "standard_login"),
            "BROWSER_REQUIRED",
            "sign_in_required",
        ),
        # A public login page on an app without sign-in is just a page.
        (signals(login_form=True), NO_SITEMAP, "HTTP_SUFFICIENT", "server_rendered"),
        (
            signals(visible_text_chars=20, mount_text_chars=0),
            NO_SITEMAP,
            "BROWSER_REQUIRED",
            "spa_shell",
        ),
        (
            signals(visible_text_chars=20, noscript_js_required=True),
            NO_SITEMAP,
            "BROWSER_REQUIRED",
            "spa_shell",
        ),
        (
            signals(meta_refresh_only=True, meta_refresh_target=None, visible_text_chars=0),
            NO_SITEMAP,
            "BROWSER_REQUIRED",
            "js_redirect",
        ),
        (
            signals(mount_text_chars=900, nav_present=True, nav_hrefless_items=5, nav_href_links=0),
            NO_SITEMAP,
            "BROWSER_RECOMMENDED",
            "nav_needs_js",
        ),
    ],
)
def test_rules(page: PageSignals, site: SiteContext, kind: str, code: str) -> None:
    decision = decide(page, site, T)
    assert (decision.kind, decision.reason_code) == (kind, code)
    assert decision.reason


def test_few_links_alone_stay_http_sufficient() -> None:
    assert decide(signals(internal_links=0), NO_SITEMAP, T).kind == "HTTP_SUFFICIENT"


def test_an_spa_marker_on_a_page_with_content_stays_http_sufficient() -> None:
    # A server-rendered Next.js page: #__next holds the content.
    assert decide(signals(mount_text_chars=900), NO_SITEMAP, T).kind == "HTTP_SUFFICIENT"


def test_thin_text_alone_is_not_a_shell() -> None:
    assert decide(signals(visible_text_chars=20), NO_SITEMAP, T).kind == "HTTP_SUFFICIENT"


def test_a_sitemap_that_covers_the_site_stops_recommended() -> None:
    page = signals(mount_text_chars=900, nav_present=True, nav_hrefless_items=5, nav_href_links=0)
    assert decide(page, SiteContext(40, 0, "none"), T).kind == "HTTP_SUFFICIENT"
    assert decide(page, SiteContext(0, 25, "none"), T).kind == "HTTP_SUFFICIENT"


def test_thresholds_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("A11Y_TEXT_MIN", "10")
    tuned = Thresholds.from_env()
    assert tuned.text_min == 10
    page = signals(visible_text_chars=20, mount_text_chars=0)
    assert decide(page, NO_SITEMAP, T).reason_code == "spa_shell"
    assert decide(page, NO_SITEMAP, tuned).kind == "HTTP_SUFFICIENT"


def test_extract_reads_the_signals_from_real_markup() -> None:
    shell, _ = extract(
        '<html><head><title>App</title></head><body><div id="root"></div>'
        "<noscript>You need to enable JavaScript to run this app.</noscript><script>var a=1</script></body></html>",
        base_url="https://app.example.com/",
    )
    assert (shell.title, shell.mount_text_chars, shell.noscript_js_required) == ("App", 0, True)
    assert shell.visible_text_chars == 0

    nav, base = extract(
        '<html><head><base href="/sub/"></head><body><nav><a href="/a">A</a><button>Menu</button>'
        '<a href="#">x</a></nav><form><input type="password"></form><a href="b">B</a></body></html>',
        base_url="https://app.example.com/page",
    )
    assert (nav.nav_present, nav.nav_href_links, nav.nav_hrefless_items, nav.login_form) == (
        True,
        1,
        2,
        True,
    )
    assert [link.href for link in nav.links] == ["/a", "#", "b"]
    assert base == "https://app.example.com/sub/"
