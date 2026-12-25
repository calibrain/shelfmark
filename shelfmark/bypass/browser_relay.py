"""Local proxy the bypass browser connects through, which refuses non-public addresses.

A protected page runs its own script in the browser, so checking the first URL says nothing
about where a redirect, a navigation or a subresource goes next. Every connection Chrome
makes passes through here instead, and each one is held to the rule the app's own requests
follow. The relay also picks the route: direct, or through the configured proxy.
"""

import asyncio
import base64
import ipaddress
import socket
from asyncio.staggered import staggered_race
from contextlib import suppress
from functools import partial
from typing import NamedTuple
from urllib.parse import SplitResult, unquote, urlparse, urlsplit

import requests
import socks

from shelfmark.core.logger import setup_logger
from shelfmark.download import network

logger = setup_logger(__name__)

_Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]

_HEAD_TIMEOUT_SECONDS = 30.0
_CONNECT_TIMEOUT_SECONDS = 15.0
_NEXT_ADDRESS_DELAY_SECONDS = 0.25
_MAX_HEAD_BYTES = 256 * 1024
_CHUNK_BYTES = 64 * 1024
# Headers meant for this hop. ``Connection: close`` replaces them, because a connection is
# opened for one checked destination and must not carry a request for another.
_HOP_HEADERS = frozenset(
    {b"connection", b"proxy-connection", b"proxy-authorization", b"keep-alive"}
)
_SOCKS_TYPES = {
    "socks5": socks.SOCKS5,
    "socks5h": socks.SOCKS5,
    "socks4": socks.SOCKS4,
    "socks4a": socks.SOCKS4,
}


class _BadRequestError(ValueError):
    """The browser sent something that is not a proxy request."""


class _ProxyUnusableError(ConnectionError):
    """The configured proxy does not answer or refuses the login, so nothing will load."""


class _Request(NamedTuple):
    """What the browser asked for: a tunnel, or one plain HTTP request."""

    host: str
    port: int
    is_tunnel: bool
    method: str
    path: str
    version: str
    headers: list[bytes]

    @classmethod
    def parse(cls, head: bytes) -> _Request:
        request_line, *headers = head.removesuffix(b"\r\n\r\n").split(b"\r\n")
        try:
            method, target, version = request_line.decode("ascii").split(" ")
            is_tunnel = method == "CONNECT"
            parts = urlsplit(f"//{target}" if is_tunnel else target)
            host, port = parts.hostname, parts.port
        except ValueError as e:
            raise _BadRequestError from e
        if not host or not (is_tunnel or parts.scheme == "http"):
            raise _BadRequestError
        # Taken from the text: putting the parsed pieces back together alters some paths.
        path = target.partition("://")[2].removeprefix(parts.netloc)
        if not path.startswith("/"):
            path = f"/{path}"
        kept = [h for h in headers if h.split(b":", 1)[0].strip().lower() not in _HOP_HEADERS]
        return cls(host, port or (443 if is_tunnel else 80), is_tunnel, method, path, version, kept)

    @property
    def authority(self) -> str:
        """Host and port, with the brackets an IPv6 address needs."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"

    @property
    def url(self) -> str:
        """The URL whose route this takes."""
        return f"{'https' if self.is_tunnel else 'http'}://{self.authority}/"

    def for_origin(self) -> bytes:
        """What to send to the destination itself, which is nothing ahead of a tunnel."""
        return b"" if self.is_tunnel else self._head(self.path)

    def for_proxy(self, credentials: list[bytes]) -> bytes:
        """The plain request as an HTTP proxy takes it, with the whole URL."""
        host = self.authority.removesuffix(":80")
        return self._head(f"http://{host}{self.path}", *credentials)

    def _head(self, target: str, *extra: bytes) -> bytes:
        line = f"{self.method} {target} {self.version}".encode("ascii")
        return b"\r\n".join([line, *self.headers, *extra, b"Connection: close"]) + b"\r\n\r\n"


def _resolve(host: str, port: int) -> list[str]:
    """Addresses the browser may use for ``host``.

    The AA mirrors go through the app's own resolver, which may be the only one that knows
    them. Anything else a page names uses the system resolver: a failed lookup through the
    app's one switches the DNS provider, and a page must not cause that.
    """
    aa_hosts = {urlparse(url).hostname for url in network.get_available_aa_urls()}
    return network.resolve_destination(host, port, use_custom_dns=host in aa_hosts)


async def _connect(host: str, port: int) -> _Streams:
    """Connect to an address ``host`` was checked to have.

    The next address is tried while a slow one is still pending, as Chrome does itself, so
    a network with broken IPv6 does not hold up every connection.
    """

    async def dial(address: str) -> _Streams:
        async with asyncio.timeout(_CONNECT_TIMEOUT_SECONDS):
            return await asyncio.open_connection(address, port)

    addresses = await asyncio.to_thread(_resolve, host, port)
    streams, _index, failures = await staggered_race(
        [partial(dial, address) for address in addresses], _NEXT_ADDRESS_DELAY_SECONDS
    )
    if streams is None:
        raise next((e for e in failures if isinstance(e, OSError)), None) or ConnectionError(host)
    return streams


def _refuse_literal(host: str) -> None:
    """Refuse a non-public IP address the proxy would otherwise be asked for.

    Names are left to the proxy. Looking them up here would tell the local resolver which
    sites the proxy is used for, and wait on one that may not answer.
    """
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return
    if not network.hostname_resolves_publicly(host):
        msg = f"Refusing to connect to {host!r}: it is a non-public address"
        raise network.UnsafeDestinationError(msg)


def _connect_socks(proxy: SplitResult, host: str, port: int) -> socket.socket:
    """Connect through a SOCKS proxy, which looks the name up itself as Chrome has it do."""
    try:
        connection = socks.create_connection(
            (host, port),
            timeout=int(_CONNECT_TIMEOUT_SECONDS),
            proxy_type=_SOCKS_TYPES[proxy.scheme],
            proxy_addr=proxy.hostname,
            proxy_port=proxy.port or 1080,
            proxy_rdns=True,
            proxy_username=unquote(proxy.username) if proxy.username else None,
            proxy_password=unquote(proxy.password) if proxy.password else None,
        )
    except (socket.gaierror, socks.ProxyConnectionError, socks.SOCKS5AuthError) as e:
        raise _ProxyUnusableError(e) from e
    # A plain socket for asyncio: the handshake is all the wrapper was for.
    sock = socket.socket(fileno=connection.detach())
    sock.setblocking(False)
    return sock


async def _open_route(request: _Request) -> tuple[_Streams, bytes]:
    """Connect towards the destination; return the streams and what to send first."""
    proxy_url = network.proxy_for(request.url)
    if not proxy_url:
        streams = await _connect(request.host, request.port)
        return streams, request.for_origin()

    _refuse_literal(request.host)
    proxy = urlsplit(requests.utils.prepend_scheme_if_needed(proxy_url, "http"))
    if not proxy.hostname:
        msg = "its URL names no host"
        raise _ProxyUnusableError(msg)
    if proxy.scheme in _SOCKS_TYPES:
        sock = await asyncio.to_thread(_connect_socks, proxy, request.host, request.port)
        streams = await asyncio.open_connection(sock=sock)
        return streams, request.for_origin()

    is_tls = proxy.scheme == "https"
    try:
        async with asyncio.timeout(_CONNECT_TIMEOUT_SECONDS):
            streams = await asyncio.open_connection(
                proxy.hostname, proxy.port or (443 if is_tls else 80), ssl=is_tls or None
            )
    except (OSError, ValueError) as e:
        raise _ProxyUnusableError(e or "it did not answer in time") from e
    credentials = []
    if proxy.username:
        login = f"{unquote(proxy.username)}:{unquote(proxy.password or '')}".encode()
        credentials = [b"Proxy-Authorization: Basic " + base64.b64encode(login)]
    if not request.is_tunnel:
        return streams, request.for_proxy(credentials)
    try:
        await _open_tunnel(streams, request.authority, credentials)
    except BaseException:
        streams[1].close()
        raise
    return streams, b""


async def _open_tunnel(streams: _Streams, authority: str, credentials: list[bytes]) -> None:
    """Ask an HTTP proxy to connect to ``authority``."""
    reader, writer = streams
    lines = [f"CONNECT {authority} HTTP/1.1".encode("ascii"), f"Host: {authority}".encode("ascii")]
    writer.write(b"\r\n".join([*lines, *credentials]) + b"\r\n\r\n")
    async with asyncio.timeout(_HEAD_TIMEOUT_SECONDS):
        answer = await reader.readuntil(b"\r\n\r\n")
    status = answer.split(b"\r\n", 1)[0].decode("latin-1")
    code = status.split(" ")[1:2]
    if code == ["407"]:
        msg = "it refused the login"
        raise _ProxyUnusableError(msg)
    if code != ["200"]:
        msg = f"the proxy answered {status!r}"
        raise ConnectionError(msg)


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy one direction until it ends, then pass the end on."""
    while chunk := await reader.read(_CHUNK_BYTES):
        writer.write(chunk)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def _refuse(writer: asyncio.StreamWriter, status: str) -> None:
    """Answer the browser with an error instead of a connection."""
    writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
    with suppress(OSError):
        await writer.drain()


class BrowserRelay:
    """An HTTP proxy on loopback that lives as long as one browser."""

    def __init__(self) -> None:
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task[None]] = set()
        self._refused: set[str] = set()
        self._reported_proxy = False

    async def start(self) -> str:
        """Start listening and return the proxy URL for the browser."""
        self._server = await asyncio.start_server(
            self._handle, "127.0.0.1", 0, limit=_MAX_HEAD_BYTES
        )
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    async def close(self) -> None:
        """Stop listening and drop whatever is still open."""
        if self._server is not None:
            self._server.close()
            self._server = None
        connections = list(self._connections)
        for task in connections:
            task.cancel()
        await asyncio.gather(*connections, return_exceptions=True)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._connections.add(task)
        try:
            await self._serve(reader, writer)
        except OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError:
            pass  # one side went away, which is how most browser connections end
        except asyncio.CancelledError:
            pass  # close() is the only thing that cancels this task
        finally:
            if task is not None:
                self._connections.discard(task)
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with asyncio.timeout(_HEAD_TIMEOUT_SECONDS):
            head = await reader.readuntil(b"\r\n\r\n")
        try:
            request = _Request.parse(head)
        except _BadRequestError:
            await _refuse(writer, "400 Bad Request")
            return
        try:
            (upstream_reader, upstream_writer), opening = await _open_route(request)
        except network.UnsafeDestinationError as e:
            # Once per host: a page can ask for the same one as often as it likes.
            if request.host not in self._refused:
                self._refused.add(request.host)
                logger.warning("Blocked bypass browser request: %s", e)
            await _refuse(writer, "403 Forbidden")
            return
        except _ProxyUnusableError as e:
            # Chrome only says that a tunnel failed, whichever end was at fault.
            if not self._reported_proxy:
                self._reported_proxy = True
                logger.warning("The bypass browser cannot use the configured proxy: %s", e)
            await _refuse(writer, "502 Bad Gateway")
            return
        except (
            OSError,
            ValueError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ) as e:
            logger.debug("Bypass browser could not reach %s: %s", request.host, e)
            await _refuse(writer, "502 Bad Gateway")
            return

        try:
            if request.is_tunnel:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                upstream_writer.write(opening)
            async with asyncio.TaskGroup() as group:
                group.create_task(_pump(reader, upstream_writer))
                group.create_task(_pump(upstream_reader, writer))
        except* OSError:
            pass  # reset by either side
        finally:
            upstream_writer.close()
