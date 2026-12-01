"""The browser's only way out: a local HTTP proxy that checks every
connection's address and connects to the checked IP itself.

Chromium is launched with this proxy (and `<-loopback>`, so not even
loopback URLs skip it), so *every* connection it makes — documents,
subresources, XHR/fetch, WebSockets, workers, preconnects, beacons, popups —
arrives here first. Chromium never resolves a name itself, which closes DNS
rebinding: the name is resolved once, here, by `NetGuard.resolve_and_check`
(every answer must be allowed) and the connection goes to that address.

Scope, deliberately small (this is security code):
* `CONNECT host:port` (HTTPS, WSS): tunnelled, not decrypted — Chromium still
  verifies the certificate against the hostname.
* Absolute-form plain HTTP (`GET http://host/path`): one request per
  connection (`Connection: close`), proxy headers dropped.
* Ports: only those passed in (80, 443 and the application's own port).
* Method and origin rules are NOT here — they're the request policy
  (`browser_policy.py`), applied by Playwright routing. This layer is the
  address/port backstop for everything, including what routing can't see.
"""

import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from accessibility_worker.net_guard import Blocked, NetGuard

logger = logging.getLogger(__name__)

Connector = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]

_HEAD_LIMIT = 16 * 1024
_HEAD_TIMEOUT = 10.0
_CONNECT_TIMEOUT = 10.0
_MAX_CONNECTIONS = 64
_DROP_HEADERS = frozenset({"proxy-connection", "proxy-authorization", "connection", "keep-alive"})


async def _open(ip: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(ip, port)


def split_host_port(authority: str, default_port: int) -> tuple[str, int]:
    """`host:port` / `[v6]:port` / `host` → (host, port). ValueError if bad."""
    if authority.startswith("["):
        end = authority.index("]")
        host, rest = authority[1:end], authority[end + 1 :]
        port = int(rest[1:]) if rest.startswith(":") else default_port
    elif authority.count(":") == 1:
        host, raw = authority.split(":")
        port = int(raw)
    else:
        host, port = authority, default_port
    if not host or not 0 < port < 65536:
        raise ValueError("bad authority")
    return host.lower().rstrip("."), port


class EgressProxy:
    def __init__(
        self,
        guard: NetGuard,
        allowed_ports: set[int],
        *,
        connector: Connector = _open,
    ) -> None:
        self._guard = guard
        self._ports = frozenset(allowed_ports)
        self._connector = connector
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._slots = asyncio.Semaphore(_MAX_CONNECTIONS)
        self.stats: Counter[str] = Counter()
        # (host, port, verdict) for every connection attempt — read by tests
        # and summarised in the run log; never holds paths or queries.
        self.seen: list[tuple[str, int, str]] = []

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(BaseException):
                await task
        if self._server is not None:
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    # --- connections ---------------------------------------------------------

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            async with self._slots:
                await self._handle(reader, writer)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # never let one connection take the proxy down
            logger.debug("proxy connection error (%s)", type(exc).__name__)
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(_HEAD_TIMEOUT):
                head = await reader.readuntil(b"\r\n\r\n")
        except TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError:
            return
        if len(head) > _HEAD_LIMIT:
            await self._refuse(writer, 431, "request_head_too_large", "-", 0)
            return
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ")
        except ValueError:
            await self._refuse(writer, 400, "bad_request", "-", 0)
            return

        if method.upper() == "CONNECT":
            try:
                host, port = split_host_port(target, 443)
            except ValueError:
                await self._refuse(writer, 400, "bad_request", "-", 0)
                return
            upstream = await self._open_checked(writer, host, port)
            if upstream is None:
                return
            up_reader, up_writer = upstream
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await self._pipe(reader, writer, up_reader, up_writer)
            return

        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.netloc:
            # https goes through CONNECT; anything else isn't allowed out.
            await self._refuse(writer, 400, "bad_request", "-", 0)
            return
        try:
            host, port = split_host_port(parts.netloc.rsplit("@", 1)[-1], 80)
        except ValueError:
            await self._refuse(writer, 400, "bad_request", "-", 0)
            return
        upstream = await self._open_checked(writer, host, port)
        if upstream is None:
            return
        up_reader, up_writer = upstream
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        out = [f"{method} {path} {version}"]
        for line in lines[1:]:
            if not line:
                continue
            name = line.split(":", 1)[0].strip().lower()
            if name not in _DROP_HEADERS:
                out.append(line)
        out.append("Connection: close")
        up_writer.write(("\r\n".join(out) + "\r\n\r\n").encode("latin-1"))
        await up_writer.drain()
        await self._pipe(reader, writer, up_reader, up_writer)

    async def _open_checked(
        self, writer: asyncio.StreamWriter, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        if port not in self._ports:
            await self._refuse(writer, 403, "port_not_allowed", host, port)
            return None
        try:
            address = await self._guard.resolve_and_check(host, port)
        except Blocked as blocked:
            await self._refuse(writer, 403, blocked.code, host, port)
            return None
        try:
            async with asyncio.timeout(_CONNECT_TIMEOUT):
                upstream = await self._connector(address, port)
        except TimeoutError, OSError:
            await self._refuse(writer, 502, "network_error", host, port)
            return None
        self.stats["allowed"] += 1
        self.seen.append((host, port, "allowed"))
        return upstream

    async def _refuse(
        self, writer: asyncio.StreamWriter, status: int, reason: str, host: str, port: int
    ) -> None:
        self.stats[f"denied:{reason}"] += 1
        self.seen.append((host, port, reason))
        if host != "-":
            logger.info("proxy refused %s:%s (%s)", host, port, reason)
        with contextlib.suppress(Exception):
            writer.write(
                f"HTTP/1.1 {status} Refused\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
            )
            await writer.drain()

    @staticmethod
    async def _pipe(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        up_reader: asyncio.StreamReader,
        up_writer: asyncio.StreamWriter,
    ) -> None:
        async def copy(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while chunk := await src.read(64 * 1024):
                    dst.write(chunk)
                    await dst.drain()
            except ConnectionError, OSError:
                pass
            finally:
                with contextlib.suppress(Exception):
                    if dst.can_write_eof():
                        dst.write_eof()

        try:
            await asyncio.gather(copy(reader, up_writer), copy(up_reader, writer))
        finally:
            with contextlib.suppress(Exception):
                up_writer.close()
