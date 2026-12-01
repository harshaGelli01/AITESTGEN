"""The check every request goes through — sitemap files, pages and each
redirect hop alike. Release 2's browser routing reuses `check_url` and
`resolve_and_check` unchanged.

* scheme http/https, host on one of the organisation's approved domains
  (the same rule as `api.approved_domains.url_is_approved`), and — for
  crawling — the application's own origin;
* SSRF: the host is resolved and refused if **any** address is loopback,
  link-local (cloud metadata included), unspecified, multicast, reserved, or
  private (RFC1918, 100.64/10, fc00::/7) unless that private address is in
  `A11Y_ALLOWED_PRIVATE_CIDRS`. Loopback, link-local and metadata are never
  allowed, even when listed;
* literal IP hosts — including decimal / octal / hex forms — are parsed and
  checked the same way;
* DNS rebinding: the caller connects to the address returned here (pinned),
  so nothing is resolved again after the check.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urlsplit

from accessibility_worker.urls import origin

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
Resolver = Callable[[str, int], Awaitable[list[str]]]

# Always refused, whatever A11Y_ALLOWED_PRIVATE_CIDRS says.
_NEVER = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("169.254.0.0/16"),  # link-local, incl. 169.254.169.254 metadata
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS IMDS over IPv6
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("::/128"),
)
_PRIVATE = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fc00::/7"),
)


class Blocked(Exception):
    """The request may not be made. `code` is the strategy reason code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def parse_ip_host(host: str) -> IPAddress | None:
    """A host that is an IP address in any spelling `inet_aton` accepts
    (dotted, decimal `2130706433`, octal `0177.0.0.1`, hex `0x7f.1`), or an
    IPv6 literal. None for a real hostname."""
    bare = host.strip("[]")
    try:
        return ipaddress.ip_address(bare)
    except ValueError:
        pass
    if all(c in "0123456789abcdefxABCDEFX." for c in bare) and any(c.isdigit() for c in bare):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(bare))
        except OSError:
            return None
    return None


def _domain_ok(host: str, domains: Sequence[str]) -> bool:
    return any(host == d or host.endswith(f".{d}") for d in domains)


class NetGuard:
    def __init__(
        self,
        approved_domains: Sequence[str],
        app_origin: str,
        allowed_private: Sequence[IPNetwork] = (),
        resolver: Resolver = system_resolver,
    ) -> None:
        self._domains = [d.lower().rstrip(".") for d in approved_domains]
        self._origin = origin(app_origin)
        self._allowed_private = tuple(allowed_private)
        self._resolver = resolver

    def address_allowed(self, ip: IPAddress) -> bool:
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if any(ip in net for net in _NEVER):
            return False
        if (
            ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or ip.is_loopback
            or ip.is_link_local
        ):
            return False
        if any(ip in net for net in _PRIVATE) or ip.is_private:
            return any(ip in net for net in self._allowed_private)
        return True

    def check_url(self, url: str, *, same_origin: bool = True) -> tuple[str, int]:
        """(host, port) when the URL may be requested; `Blocked` otherwise."""
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            raise Blocked("blocked_address", "not a valid URL") from None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise Blocked("blocked_address", "only http and https are requested")
        host = parts.hostname.lower().rstrip(".")
        literal = parse_ip_host(host)
        if literal is not None and not self.address_allowed(literal):
            raise Blocked("blocked_address", "address not allowed")
        if not _domain_ok(host, self._domains):
            raise Blocked("blocked_redirect", "host is not on an approved domain")
        if same_origin and origin(url) != self._origin:
            raise Blocked("blocked_redirect", "outside the application's origin")
        return host, port or (443 if parts.scheme == "https" else 80)

    async def resolve_and_check(self, host: str, port: int) -> str:
        """The address to connect to. Every resolved address must be allowed —
        one bad answer refuses the host (a rebinding answer can't hide behind
        a good one)."""
        literal = parse_ip_host(host)
        if literal is not None:
            addresses = [str(literal)]
        else:
            try:
                addresses = await self._resolver(host, port)
            except OSError:
                raise Blocked("network_error", "host could not be resolved") from None
        if not addresses:
            raise Blocked("network_error", "host could not be resolved")
        for raw in addresses:
            ip = parse_ip_host(raw)
            if ip is None or not self.address_allowed(ip):
                raise Blocked("blocked_address", "address not allowed")
        return addresses[0]
