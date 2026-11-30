"""The browser's egress proxy: every connection's address is checked, the
connection goes to the checked IP (pinned), and only allowed ports pass.
A local upstream stands in for the internet through the `connector` hook,
so nothing leaves the machine."""

import asyncio

import pytest
from a11y_fakesite import ORIGIN, PUBLIC_IP
from accessibility_worker.egress_proxy import EgressProxy, split_host_port
from accessibility_worker.net_guard import NetGuard

ANSWERS = {
    "app.example.com": [PUBLIC_IP],
    "cdn.example.net": [PUBLIC_IP],
    "rebind.example.com": [PUBLIC_IP, "10.0.0.5"],  # one bad answer refuses the host
    "metadata.example.com": ["169.254.169.254"],
    "private.example.com": ["192.168.1.10"],
    "localhost": ["127.0.0.1"],
}


async def resolver(host: str, port: int) -> list[str]:
    return ANSWERS.get(host, [])


class Upstream:
    """Echoes CONNECT tunnels and records plain-HTTP requests it receives."""

    def __init__(self) -> None:
        self.requests: list[bytes] = []
        self.connects: list[tuple[str, int]] = []
        self.server: asyncio.Server | None = None

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)

    @property
    def port(self) -> int:
        assert self.server is not None
        return self.server.sockets[0].getsockname()[1]

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        data = await reader.read(4096)
        if data.startswith((b"GET ", b"HEAD ", b"POST ")):
            self.requests.append(data)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        else:
            writer.write(b"echo:" + data)
        await writer.drain()
        writer.close()

    async def connector(self, ip: str, port: int):
        self.connects.append((ip, port))
        return await asyncio.open_connection("127.0.0.1", self.port)

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()


@pytest.fixture
async def proxy_and_upstream():
    upstream = Upstream()
    await upstream.start()
    guard = NetGuard(["example.com"], f"{ORIGIN}/", resolver=resolver)
    proxy = EgressProxy(guard, {80, 443}, connector=upstream.connector)
    url = await proxy.start()
    port = int(url.rsplit(":", 1)[1])
    yield proxy, upstream, port
    await proxy.close()
    await upstream.close()


async def send(port: int, data: bytes, then: bytes = b"") -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(data)
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    if then and head.startswith(b"HTTP/1.1 200"):
        writer.write(then)
        await writer.drain()
    rest = await reader.read(4096)
    writer.close()
    return head + rest


async def test_connect_is_tunnelled_to_the_checked_ip(proxy_and_upstream) -> None:
    proxy, upstream, port = proxy_and_upstream
    reply = await send(port, b"CONNECT app.example.com:443 HTTP/1.1\r\n\r\n", then=b"hello")
    assert reply.startswith(b"HTTP/1.1 200")
    assert reply.endswith(b"echo:hello")
    assert upstream.connects == [(PUBLIC_IP, 443)]  # pinned: the checked address
    assert ("app.example.com", 443, "allowed") in proxy.seen


async def test_any_public_host_is_allowed_by_address(proxy_and_upstream) -> None:
    # Layer A checks addresses only; which hosts a page may use is the
    # request policy's job.
    proxy, _, port = proxy_and_upstream
    reply = await send(port, b"CONNECT cdn.example.net:443 HTTP/1.1\r\n\r\n", then=b"x")
    assert reply.startswith(b"HTTP/1.1 200")


@pytest.mark.parametrize(
    ("target", "reason"),
    [
        ("rebind.example.com:443", "blocked_address"),
        ("metadata.example.com:443", "blocked_address"),
        ("private.example.com:443", "blocked_address"),
        ("localhost:443", "blocked_address"),
        ("127.0.0.1:443", "blocked_address"),
        ("[::1]:443", "blocked_address"),
        ("[::ffff:169.254.169.254]:443", "blocked_address"),
        ("169.254.169.254:80", "blocked_address"),
        ("2130706433:443", "blocked_address"),  # 127.0.0.1 as a decimal
        ("app.example.com:22", "port_not_allowed"),
        ("app.example.com:8443", "port_not_allowed"),
        ("unknown.example.com:443", "network_error"),
    ],
)
async def test_blocked_targets_are_refused_before_any_connection(
    proxy_and_upstream, target: str, reason: str
) -> None:
    proxy, upstream, port = proxy_and_upstream
    reply = await send(port, f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
    assert reply.startswith(b"HTTP/1.1 403") or reply.startswith(b"HTTP/1.1 502")
    assert upstream.connects == []
    assert proxy.stats[f"denied:{reason}"] == 1


async def test_plain_http_is_forwarded_in_origin_form_without_proxy_headers(
    proxy_and_upstream,
) -> None:
    proxy, upstream, port = proxy_and_upstream
    reply = await send(
        port,
        b"GET http://app.example.com/page?x=1 HTTP/1.1\r\nHost: app.example.com\r\n"
        b"Proxy-Connection: keep-alive\r\nProxy-Authorization: Basic abc\r\n"
        b"Connection: keep-alive\r\nAccept: text/html\r\n\r\n",
    )
    assert reply.startswith(b"HTTP/1.1 200")
    sent = upstream.requests[0].decode()
    assert sent.startswith("GET /page?x=1 HTTP/1.1\r\n")
    assert "Host: app.example.com" in sent and "Accept: text/html" in sent
    assert "Proxy-" not in sent and "keep-alive" not in sent
    assert "Connection: close" in sent
    assert upstream.connects == [(PUBLIC_IP, 80)]


async def test_plain_http_to_a_blocked_address_is_refused(proxy_and_upstream) -> None:
    _, upstream, port = proxy_and_upstream
    reply = await send(port, b"GET http://169.254.169.254/latest/meta-data/ HTTP/1.1\r\n\r\n")
    assert reply.startswith(b"HTTP/1.1 403")
    assert upstream.connects == []


async def test_only_http_and_connect_are_proxied(proxy_and_upstream) -> None:
    _, upstream, port = proxy_and_upstream
    for request in (
        b"GET https://app.example.com/ HTTP/1.1\r\n\r\n",  # https must use CONNECT
        b"GET ftp://app.example.com/ HTTP/1.1\r\n\r\n",
        b"GET /relative HTTP/1.1\r\n\r\n",
        b"NONSENSE\r\n\r\n",
    ):
        reply = await send(port, request)
        assert reply.startswith(b"HTTP/1.1 400"), request
    assert upstream.connects == []


async def test_close_ends_open_tunnels() -> None:
    hold = asyncio.Event()

    async def hanging_upstream(reader, writer) -> None:
        await hold.wait()

    server = await asyncio.start_server(hanging_upstream, "127.0.0.1", 0)
    upstream_port = server.sockets[0].getsockname()[1]

    async def connector(ip: str, port: int):
        return await asyncio.open_connection("127.0.0.1", upstream_port)

    guard = NetGuard(["example.com"], f"{ORIGIN}/", resolver=resolver)
    proxy = EgressProxy(guard, {443}, connector=connector)
    port = int((await proxy.start()).rsplit(":", 1)[1])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"CONNECT app.example.com:443 HTTP/1.1\r\n\r\n")
    await writer.drain()
    await reader.readuntil(b"\r\n\r\n")

    async with asyncio.timeout(5):
        await proxy.close()
    assert await reader.read() == b""  # the tunnel was closed
    hold.set()
    server.close()


def test_split_host_port() -> None:
    assert split_host_port("app.example.com:8443", 443) == ("app.example.com", 8443)
    assert split_host_port("App.Example.com.", 80) == ("app.example.com", 80)
    assert split_host_port("[::1]:443", 80) == ("::1", 443)
    assert split_host_port("[::1]", 80) == ("::1", 80)
    for bad in ("", ":443", "host:0", "host:70000", "host:x"):
        with pytest.raises(ValueError):
            split_host_port(bad, 443)
