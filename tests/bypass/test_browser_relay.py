"""The proxy that keeps the bypass browser off non-public addresses."""

import asyncio
import socket
from urllib.parse import urlsplit

import pytest

from shelfmark.bypass import browser_relay
from shelfmark.bypass.browser_relay import BrowserRelay
from shelfmark.download import network


@pytest.fixture
def names(monkeypatch):
    """Names the relay can look up, and the hosts trusted as configured mirrors."""
    table: dict[str, str] = {}

    def fake_getaddrinfo(host, port, *_args, **_kwargs):
        return [(2, 1, 6, "", (table.get(host, host), port))]

    monkeypatch.setattr(network, "original_getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(
        network, "_is_configured_mirror", lambda name, _port: name == "mirror.example"
    )
    monkeypatch.setattr(network, "get_available_aa_urls", list)
    monkeypatch.setattr(network, "proxy_for", lambda _url: None)
    return table


def _exchange(request: str) -> tuple[bytes, list[bytes]]:
    """Send ``request`` through a relay next to a local server; return reply and what it got.

    ``{port}`` in the request stands for the local server's port.
    """
    received: list[bytes] = []

    async def serve(reader, writer):
        received.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello")
        await writer.drain()
        writer.close()

    async def run() -> bytes:
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        relay = BrowserRelay()
        proxy = urlsplit(await relay.start())
        reader, writer = await asyncio.open_connection(proxy.hostname, proxy.port)
        try:
            writer.write(request.replace("{port}", str(port)).encode())
            async with asyncio.timeout(5):
                return await reader.read()
        finally:
            writer.close()
            await relay.close()
            server.close()

    return asyncio.run(run()), received


@pytest.mark.parametrize(
    "target", ["127.0.0.1", "localhost", "rebound.example", "[::1]", "0.0.0.0", "2130706433"]
)
@pytest.mark.parametrize("method", ["CONNECT", "GET", "POST"])
def test_private_destinations_are_refused(names, target, method):
    names.update(
        {"localhost": "127.0.0.1", "rebound.example": "127.0.0.1", "2130706433": "127.0.0.1"}
    )
    address = f"{target}:{{port}}" if method == "CONNECT" else f"http://{target}:{{port}}/x"

    reply, received = _exchange(f"{method} {address} HTTP/1.1\r\nHost: {target}\r\n\r\n")

    assert reply.startswith(b"HTTP/1.1 403 ")
    assert received == []


def test_tunnel_carries_the_connection(names):
    names["mirror.example"] = "127.0.0.1"

    reply, received = _exchange(
        "CONNECT mirror.example:{port} HTTP/1.1\r\nHost: mirror.example\r\n\r\n"
        "GET /book HTTP/1.1\r\nHost: mirror.example\r\n\r\n"
    )

    assert reply.startswith(b"HTTP/1.1 200 Connection established\r\n\r\nHTTP/1.1 200 OK")
    assert reply.endswith(b"hello")
    assert received == [b"GET /book HTTP/1.1\r\nHost: mirror.example\r\n\r\n"]


def test_plain_request_is_rewritten_for_the_origin(names):
    names["mirror.example"] = "127.0.0.1"

    reply, received = _exchange(
        "GET http://mirror.example:{port}/a?b=c HTTP/1.1\r\nHost: mirror.example\r\n"
        "Proxy-Connection: keep-alive\r\nCookie: k=v\r\n\r\n"
    )

    assert reply.endswith(b"hello")
    assert received == [
        b"GET /a?b=c HTTP/1.1\r\nHost: mirror.example\r\nCookie: k=v\r\nConnection: close\r\n\r\n"
    ]


@pytest.mark.parametrize(
    ("target", "path"),
    [
        ("", "/"),
        ("//a//b", "//a//b"),
        ("?q=1", "/?q=1"),
        ("/a;b?c=d&e", "/a;b?c=d&e"),
        ("/a?", "/a?"),
    ],
)
def test_path_reaches_the_origin_unaltered(names, target, path):
    names["mirror.example"] = "127.0.0.1"

    _reply, received = _exchange(f"GET http://mirror.example:{{port}}{target} HTTP/1.1\r\n\r\n")

    assert received[0].split(b" ")[1] == path.encode()


@pytest.mark.parametrize("line", ["nonsense", "GET /relative HTTP/1.1", "GET ftp://a/b HTTP/1.1"])
def test_anything_but_a_proxy_request_is_rejected(names, line):
    reply, received = _exchange(f"{line}\r\n\r\n")

    assert reply.startswith(b"HTTP/1.1 400 ")
    assert received == []


def test_unreachable_destination_is_a_gateway_error(names, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError

    monkeypatch.setattr(browser_relay, "_resolve", fail)

    reply, _received = _exchange("CONNECT gone.example:443 HTTP/1.1\r\n\r\n")

    assert reply.startswith(b"HTTP/1.1 502 ")


def test_close_ends_open_connections(names):
    async def run() -> bytes:
        relay = BrowserRelay()
        proxy = urlsplit(await relay.start())
        reader, _writer = await asyncio.open_connection(proxy.hostname, proxy.port)
        await asyncio.sleep(0.05)
        await relay.close()
        async with asyncio.timeout(5):
            return await reader.read()

    assert asyncio.run(run()) == b""


class _Proxy:
    """A proxy on loopback that records what it is asked and answers for the destination."""

    def __init__(self) -> None:
        self.asked: list[bytes] = []

    async def http(self, reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        self.asked.append(head)
        if head.startswith(b"CONNECT"):
            writer.write(b"HTTP/1.1 200 OK\r\nVia: proxy\r\n\r\n")
            self.asked.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\n\r\nhello")
        await writer.drain()
        writer.close()

    async def socks5(self, reader, writer):
        _version, methods = await reader.readexactly(2)
        await reader.readexactly(methods)
        writer.write(b"\x05\x02")
        _version, size = await reader.readexactly(2)
        user = await reader.readexactly(size)
        password = await reader.readexactly((await reader.readexactly(1))[0])
        writer.write(b"\x01\x00")
        _v, _command, _r, kind, size = await reader.readexactly(5)
        name = await reader.readexactly(size)
        port = int.from_bytes(await reader.readexactly(2))
        self.asked.append(b"%d %s:%d %s:%s" % (kind, name, port, user, password))
        writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        self.asked.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\n\r\nhello")
        await writer.drain()
        writer.close()


def _exchange_behind_proxy(monkeypatch, kind: str, proxy_url: str, request: str):
    proxy = _Proxy()

    async def run() -> bytes:
        server = await asyncio.start_server(getattr(proxy, kind), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(network, "proxy_for", lambda _url: proxy_url.format(port=port))
        relay = BrowserRelay()
        address = urlsplit(await relay.start())
        reader, writer = await asyncio.open_connection(address.hostname, address.port)
        try:
            writer.write(request.encode())
            async with asyncio.timeout(5):
                return await reader.read()
        finally:
            writer.close()
            await relay.close()
            server.close()

    return asyncio.run(run()), proxy.asked


def _no_lookups(monkeypatch):
    """The proxy looks names up. Doing it here too would show the sites to the local DNS."""

    lookup = network.original_getaddrinfo

    def only_the_proxy(host, *args, **kwargs):
        assert host == "127.0.0.1", f"looked up {host}"
        return lookup(host, *args, **kwargs)

    monkeypatch.setattr(network, "original_getaddrinfo", only_the_proxy)
    monkeypatch.setattr(network, "_system_getaddrinfo", only_the_proxy)


_TUNNEL = "CONNECT site.example:443 HTTP/1.1\r\n\r\nGET / HTTP/1.1\r\n\r\n"


def test_tunnel_goes_through_an_http_proxy(names, monkeypatch):
    _no_lookups(monkeypatch)

    reply, asked = _exchange_behind_proxy(
        monkeypatch, "http", "http://us%40er:p%3Aw@127.0.0.1:{port}", _TUNNEL
    )

    assert reply.startswith(b"HTTP/1.1 200 Connection established\r\n\r\nHTTP/1.1 200 OK")
    assert asked == [
        b"CONNECT site.example:443 HTTP/1.1\r\nHost: site.example:443\r\n"
        b"Proxy-Authorization: Basic dXNAZXI6cDp3\r\n\r\n",
        b"GET / HTTP/1.1\r\n\r\n",
    ]


def test_plain_request_goes_through_an_http_proxy_whole(names, monkeypatch):
    _no_lookups(monkeypatch)

    reply, asked = _exchange_behind_proxy(
        monkeypatch,
        "http",
        "http://u:p@127.0.0.1:{port}",
        "GET http://site.example/a?b HTTP/1.1\r\nHost: site.example\r\n"
        "Proxy-Authorization: Basic c21hbGw=\r\n\r\n",
    )

    assert reply.endswith(b"hello")
    assert asked == [
        b"GET http://site.example/a?b HTTP/1.1\r\nHost: site.example\r\n"
        b"Proxy-Authorization: Basic dTpw\r\nConnection: close\r\n\r\n"
    ]


@pytest.mark.parametrize("scheme", ["socks5", "socks5h"])
def test_tunnel_goes_through_a_socks_proxy(names, monkeypatch, scheme):
    _no_lookups(monkeypatch)

    reply, asked = _exchange_behind_proxy(
        monkeypatch, "socks5", scheme + "://user:p%40ss@127.0.0.1:{port}", _TUNNEL
    )

    assert reply.endswith(b"hello")
    assert asked == [b"3 site.example:443 user:p@ss", b"GET / HTTP/1.1\r\n\r\n"]


@pytest.mark.parametrize("host", ["127.0.0.1", "192.168.1.1", "100.64.0.1", "[::1]", "[fd00::1]"])
def test_private_literal_is_not_sent_to_a_proxy(names, monkeypatch, host):
    reply, asked = _exchange_behind_proxy(
        monkeypatch, "http", "http://127.0.0.1:{port}", f"CONNECT {host}:80 HTTP/1.1\r\n\r\n"
    )

    assert reply.startswith(b"HTTP/1.1 403 ")
    assert asked == []


@pytest.mark.parametrize(
    "proxy", ["http://127.0.0.1:1", "http://", "socks5://127.0.0.1:1", "http://h:x"]
)
def test_broken_proxy_never_falls_back_to_a_direct_connection(names, monkeypatch, proxy):
    names["mirror.example"] = "127.0.0.1"
    monkeypatch.setattr(network, "proxy_for", lambda _url: proxy)

    reply, received = _exchange("CONNECT mirror.example:{port} HTTP/1.1\r\n\r\n")

    assert reply.startswith(b"HTTP/1.1 502 ")
    assert received == []


def test_blocked_host_is_logged_once(names, monkeypatch):
    warnings = []
    monkeypatch.setattr(browser_relay.logger, "warning", lambda *args: warnings.append(args))

    async def run() -> None:
        relay = BrowserRelay()
        address = urlsplit(await relay.start())
        for _ in range(3):
            reader, writer = await asyncio.open_connection(address.hostname, address.port)
            writer.write(b"CONNECT 127.0.0.1:80 HTTP/1.1\r\n\r\n")
            assert (await reader.read()).startswith(b"HTTP/1.1 403 ")
            writer.close()
        await relay.close()

    asyncio.run(run())
    assert len(warnings) == 1


@pytest.mark.parametrize("wrapper", ["system_failover", "custom"])
def test_mirror_is_looked_up_through_the_custom_dns_wrappers(monkeypatch, wrapper):
    """The wrappers name their parameters differently from the stdlib's ``getaddrinfo``."""
    answer = [(2, 1, 6, "", ("186.2.163.174", 443))]
    monkeypatch.setattr(network, "original_getaddrinfo", lambda *_args: answer)
    if wrapper == "system_failover":
        resolver = network.create_system_failover_getaddrinfo()
    else:
        resolver = network.create_custom_getaddrinfo(
            lambda _host: [], lambda _host: [], lambda _host: True
        )
    monkeypatch.setattr(network, "get_available_aa_urls", lambda: ["https://aa.example"])
    monkeypatch.setattr(network.socket, "getaddrinfo", resolver)

    assert browser_relay._resolve("aa.example", 443) == ["186.2.163.174"]


def test_other_names_do_not_touch_the_custom_resolver(names, monkeypatch):
    """A lookup that fails there switches the DNS provider for the whole app."""
    names["tracker.example"] = "8.8.8.8"
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *_a, **_k: pytest.fail("custom resolver used")
    )

    assert browser_relay._resolve("tracker.example", 443) == ["8.8.8.8"]


def test_unresponsive_address_does_not_hold_up_the_next(names, monkeypatch):
    """Broken IPv6 is the usual case: the first address accepts nothing and says nothing."""
    monkeypatch.setattr(
        browser_relay, "_resolve", lambda _host, _port: ["2001:db8::1", "127.0.0.1"]
    )
    open_connection = asyncio.open_connection

    async def fake_open(host=None, port=None, **kwargs):
        if host == "2001:db8::1":
            await asyncio.Event().wait()
        return await open_connection(host, port, **kwargs)

    monkeypatch.setattr(browser_relay.asyncio, "open_connection", fake_open)

    reply, _received = _exchange(
        "CONNECT mirror.example:{port} HTTP/1.1\r\n\r\nGET / HTTP/1.1\r\n\r\n"
    )

    assert reply.endswith(b"hello")


@pytest.mark.parametrize("suffix", ["", "/"])
@pytest.mark.parametrize("host", ["gluetun", "my_proxy"])
def test_proxy_is_found_by_its_container_name(names, monkeypatch, host, suffix):
    """Docker service names have no dot and may have an underscore."""
    lookup = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda name, *args, **kwargs: lookup(
            "127.0.0.1" if name == host else name, *args, **kwargs
        ),
    )

    reply, asked = _exchange_behind_proxy(
        monkeypatch, "http", f"http://{host}:{{port}}{suffix}", _TUNNEL
    )

    assert reply.endswith(b"hello")
    assert asked[0].startswith(b"CONNECT site.example:443 ")


@pytest.mark.parametrize(
    ("proxy", "answer", "reason"),
    [
        ("http://user:secret@127.0.0.1:{port}", b"407 Proxy Authentication Required", "login"),
        ("http://user:secret@127.0.0.1:1", b"", "Connect call failed"),
        ("socks5://user:secret@127.0.0.1:1", b"", "Error connecting to SOCKS5 proxy"),
        ("http://user:secret@gone.invalid:1", b"", "Name or service not known"),
    ],
)
def test_unusable_proxy_is_reported_once_without_the_password(
    names, monkeypatch, proxy, answer, reason
):
    """Chrome's own error names neither the proxy nor what is wrong with it."""
    lookup = socket.getaddrinfo

    def fake_getaddrinfo(host, *args, **kwargs):
        # Not left to the app's wrapper, which answers a failure by switching DNS provider.
        if host == "gone.invalid":
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    warnings = []
    monkeypatch.setattr(
        browser_relay.logger, "warning", lambda text, *args: warnings.append(text % args)
    )

    async def refuse(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 " + answer + b"\r\n\r\n")
        await writer.drain()
        writer.close()

    async def run() -> None:
        server = await asyncio.start_server(refuse, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(network, "proxy_for", lambda _url: proxy.format(port=port))
        relay = BrowserRelay()
        address = urlsplit(await relay.start())
        for _ in range(2):
            reader, writer = await asyncio.open_connection(address.hostname, address.port)
            writer.write(b"CONNECT site.example:443 HTTP/1.1\r\n\r\n")
            assert (await reader.read()).startswith(b"HTTP/1.1 502 ")
            writer.close()
        await relay.close()
        server.close()

    asyncio.run(run())
    assert len(warnings) == 1
    assert "cannot use the configured proxy" in warnings[0]
    assert reason in warnings[0]
    assert "secret" not in warnings[0]
