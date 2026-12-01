"""NetGuard: SSRF, approved domains, origin and DNS-rebinding checks."""

import ipaddress

import pytest
from accessibility_worker.net_guard import Blocked, NetGuard, parse_ip_host

ORIGIN = "https://app.example.com/"


def guard(*cidrs: str, answers: list[str] | None = None) -> NetGuard:
    async def resolver(host: str, port: int) -> list[str]:
        return answers or ["93.184.216.34"]

    return NetGuard(
        ["example.com"], ORIGIN, [ipaddress.ip_network(c) for c in cidrs], resolver=resolver
    )


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "::1",
        "169.254.169.254",
        "fd00:ec2::254",
        "10.0.0.5",
        "172.16.3.4",
        "192.168.1.1",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
    ],
)
def test_internal_addresses_are_refused(address: str) -> None:
    assert guard().address_allowed(ipaddress.ip_address(address)) is False


def test_a_listed_private_range_is_allowed() -> None:
    g = guard("10.20.0.0/16")
    assert g.address_allowed(ipaddress.ip_address("10.20.1.2"))
    assert not g.address_allowed(ipaddress.ip_address("10.21.1.2"))


@pytest.mark.parametrize("cidr", ["127.0.0.0/8", "169.254.0.0/16", "0.0.0.0/0"])
def test_loopback_and_metadata_stay_blocked_even_when_listed(cidr: str) -> None:
    g = guard(cidr)
    assert not g.address_allowed(ipaddress.ip_address("127.0.0.1"))
    assert not g.address_allowed(ipaddress.ip_address("169.254.169.254"))


@pytest.mark.parametrize("host", ["2130706433", "0177.0.0.1", "0x7f.0.0.1", "127.1", "[::1]"])
def test_odd_spellings_of_loopback_are_recognised(host: str) -> None:
    ip = parse_ip_host(host)
    assert ip is not None and ip.is_loopback


@pytest.mark.parametrize(
    "url", ["http://2130706433/", "http://0177.0.0.1/", "http://[::1]/", "http://169.254.169.254/"]
)
def test_literal_internal_hosts_are_blocked_before_anything_is_sent(url: str) -> None:
    with pytest.raises(Blocked) as raised:
        guard().check_url(url, same_origin=False)
    assert raised.value.code == "blocked_address"


def test_unapproved_domain_and_other_origin_are_refused() -> None:
    g = guard()
    with pytest.raises(Blocked):
        g.check_url("https://evil.test/", same_origin=False)
    with pytest.raises(Blocked):
        g.check_url("https://other.example.com/")  # approved domain, other origin
    with pytest.raises(Blocked):
        g.check_url("ftp://app.example.com/")
    assert g.check_url("https://app.example.com/x") == ("app.example.com", 443)


async def test_a_hostname_resolving_to_an_internal_address_is_refused() -> None:
    with pytest.raises(Blocked) as raised:
        await guard(answers=["10.0.0.9"]).resolve_and_check("app.example.com", 443)
    assert raised.value.code == "blocked_address"


async def test_one_bad_answer_refuses_the_host() -> None:
    # A rebinding-style answer can't hide behind a good one.
    with pytest.raises(Blocked):
        await guard(answers=["93.184.216.34", "127.0.0.1"]).resolve_and_check(
            "app.example.com", 443
        )


async def test_the_checked_address_is_the_one_returned_to_connect_to() -> None:
    assert await guard().resolve_and_check("app.example.com", 443) == "93.184.216.34"
