"""Signed-in cookies go with HTTP requests by RFC 6265 rules, and only to
the application's own origin — never to another host, even on a redirect."""

from a11y_fakesite import ORIGIN, FakeSite, build, html, text
from accessibility_worker.cookies import cookie_header, matcher

NOW = 1_000_000.0


def c(name: str, value: str = "v", **kw: object) -> dict[str, object]:
    return {"name": name, "value": value, "domain": "app.example.com", "path": "/", **kw}


def test_domain_rules() -> None:
    cookies = [
        c("host_only"),
        c("domain", domain=".example.com"),
        c("other", domain="other.example.com"),
    ]
    assert cookie_header(cookies, "https://app.example.com/", NOW) == "host_only=v; domain=v"
    assert cookie_header(cookies, "https://sub.app.example.com/", NOW) == "domain=v"
    assert cookie_header(cookies, "https://evil-example.com/", NOW) is None


def test_path_secure_and_expiry_rules() -> None:
    cookies = [
        c("root"),
        c("admin", path="/admin"),
        c("secure", secure=True),
        c("gone", expires=NOW - 1),
        c("session", expires=-1),
        c("later", expires=NOW + 60),
    ]
    assert cookie_header(cookies, "https://app.example.com/admin/users", NOW) == (
        "admin=v; root=v; secure=v; session=v; later=v"
    )
    assert "admin" not in (
        cookie_header(cookies, "https://app.example.com/administrator", NOW) or ""
    )
    assert "secure" not in (cookie_header(cookies, "http://app.example.com/", NOW) or "")


async def test_the_fetcher_sends_the_session_only_to_the_app_origin() -> None:
    site = FakeSite()
    site.page("/", html(text()))
    site.redirect("/away", "https://cdn.example.com/file")
    site.page("cdn.example.com/file", html(text()))
    _, _, fetcher = build(site)
    fetcher.cookie_header = matcher([c("sid", "good", domain=".example.com")])

    await fetcher.fetch(f"{ORIGIN}/")
    await fetcher.fetch(f"{ORIGIN}/away", same_origin=False)

    seen = dict(site.cookies_seen)
    assert seen["app.example.com/"] == "sid=good"
    assert seen["cdn.example.com/file"] is None  # a domain cookie, but not our origin
    await fetcher.close()


async def test_no_cookies_before_sign_in() -> None:
    site = FakeSite()
    site.page("/", html(text()))
    _, _, fetcher = build(site)
    await fetcher.fetch(f"{ORIGIN}/")
    assert site.cookies_seen == [("app.example.com/", None)]
    await fetcher.close()
