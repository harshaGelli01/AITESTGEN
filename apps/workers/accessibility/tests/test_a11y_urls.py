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
