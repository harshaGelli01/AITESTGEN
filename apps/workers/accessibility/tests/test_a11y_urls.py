"""URL normalisation, grouping patterns and the destructive-link filter."""

import pytest
from accessibility_worker.urls import is_destructive, normalize, url_pattern


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("HTTPS://App.Example.com:443/a?b=2&a=1#top", "https://app.example.com/a?a=1&b=2"),
        ("http://app.example.com:80", "http://app.example.com/"),
        ("https://app.example.com/a/?utm_source=x&gclid=y&id=3", "https://app.example.com/a/?id=3"),
        ("https://app.example.com:8443/x", "https://app.example.com:8443/x"),
    ],
)
def test_normalize(raw: str, expected: str) -> None:
    assert normalize(raw) == expected


@pytest.mark.parametrize(
    "raw", ["mailto:a@b.c", "tel:123", "javascript:void(0)", "#section", "", "ftp://x/"]
)
def test_not_crawlable(raw: str) -> None:
    assert normalize(raw, "https://app.example.com/") is None


def test_relative_links_resolve_against_the_page() -> None:
    assert normalize("../b", "https://app.example.com/a/c") == "https://app.example.com/b"


@pytest.mark.parametrize(
    ("url", "pattern"),
    [
        ("https://a.com/orders/17", "/orders/{id}"),
        ("https://a.com/u/3f2b6c1e-1a2b-4c3d-9e8f-0a1b2c3d4e5f/edit", "/u/{id}/edit"),
        ("https://a.com/blog/2024-launch-notes", "/blog/{id}"),
        ("https://a.com/about-us", "/about-us"),
        ("https://a.com/search?q=x&page=2", "/search?page=&q="),
    ],
)
def test_url_pattern(url: str, pattern: str) -> None:
    assert url_pattern(url) == pattern


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("Sign out", "https://a.com/x"),
        ("Log out", "https://a.com/x"),
        ("Account", "https://a.com/logout"),
        ("Go", "https://a.com/account?action=delete"),
        ("Cancel subscription", "https://a.com/billing"),
        ("Remove item", "https://a.com/cart"),
        ("Transfer funds", "https://a.com/x"),  # the shared safety classifier
    ],
)
def test_destructive_links(text: str, url: str) -> None:
    assert is_destructive(text, url)


@pytest.mark.parametrize(
    ("text", "url"), [("Pricing", "https://a.com/pricing"), ("Contact us", "https://a.com/contact")]
)
def test_ordinary_links(text: str, url: str) -> None:
    assert not is_destructive(text, url)


def test_hash_routes_are_pages_but_anchors_are_not() -> None:
    base = "https://app.example.com/"
    assert normalize("#/Accounts", base) == "https://app.example.com/#/Accounts"
    assert normalize("#!/Accounts/", base) == "https://app.example.com/#/Accounts"
    assert normalize("https://app.example.com/#/", base) == "https://app.example.com/"
    assert normalize("#section", base) is None
    assert normalize("https://app.example.com/a#section") == "https://app.example.com/a"
    assert url_pattern("https://app.example.com/#/Orders/17") == "/#/Orders/{id}"


def test_a_hash_routed_login_page_is_not_the_start_page() -> None:
    from accessibility_worker.coordinator import LoginPage

    login = LoginPage(None, "https://app.example.com/")
    login.learn("https://app.example.com/#/Login")
    assert login("https://app.example.com/#/Login?redirect=x")
    assert not login("https://app.example.com/")
    assert not login("https://app.example.com/#/Dashboard")


def test_logs_show_the_route_but_never_a_query() -> None:
    from accessibility_worker.urls import path_for_log

    assert path_for_log("https://a.com/x?token=s3cret") == "/x"
    assert path_for_log("https://a.com/#/Jobs?token=s3cret") == "/#/Jobs"
