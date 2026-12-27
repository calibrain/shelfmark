"""The destination guard behind the direct-download fetchers."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import requests

from shelfmark.core import image_cache, mirrors
from shelfmark.download import http, network
from shelfmark.download.clients import torrent_utils
from shelfmark.release_sources.direct_download import annas_archive
from shelfmark.release_sources.libgen import scraper

# Kept from before anything wraps it.
socket_getaddrinfo = network.original_getaddrinfo


def _resolve_to(monkeypatch, table: dict[str, str]) -> None:
    def fake_getaddrinfo(host, *_args, **_kwargs):
        if host not in table:
            raise network.socket.gaierror(-2, "Name or service not known")
        return [(None, None, None, None, (table[host], 0))]

    monkeypatch.setattr(network, "_system_getaddrinfo", fake_getaddrinfo)


@pytest.fixture(autouse=True)
def no_mirrors(monkeypatch):
    monkeypatch.setattr(mirrors, "_get_config", lambda: {})


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.17.0.2",
        "192.168.1.5",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::10.0.0.1",
        "::ffff:0:10.0.0.1",
        "64:ff9b:1::10.0.0.1",
        "fe80::1%eth0",
        "ff0e::1",
        "::",
        "64:ff9b::7f00:1",
        "64:ff9b::10.0.0.1",
        "2002:7f00:1::",
        "fec0::1",
        "224.0.0.1",
        "ff02::1",
    ],
)
def test_non_public_addresses_are_refused(monkeypatch, address):
    _resolve_to(monkeypatch, {"evil.example": address})

    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination("https://evil.example/x")


@pytest.mark.parametrize("address", ["not-an-address", "", "1.2.3"])
def test_what_is_not_an_address_is_not_a_public_one(address):
    assert network.is_public_address(address) is False


@pytest.mark.parametrize(
    "address",
    ["93.184.216.34", "2606:4700:4700::1111", "::ffff:93.184.216.34", "64:ff9b::93.184.216.34"],
)
def test_public_addresses(address):
    assert network.is_public_address(address) is True


def test_literal_ip_hosts_are_refused(monkeypatch):
    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination("http://127.0.0.1:8080/")


def test_one_private_answer_among_public_ones_is_refused(monkeypatch):
    def fake_getaddrinfo(*_args, **_kwargs):
        return [
            (None, None, None, None, ("93.184.216.34", 0)),
            (None, None, None, None, ("10.0.0.5", 0)),
        ]

    monkeypatch.setattr(network, "_system_getaddrinfo", fake_getaddrinfo)

    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination("https://mixed.example/")


def test_public_and_unresolvable_hosts_pass(monkeypatch):
    _resolve_to(
        monkeypatch,
        {
            "ok.example": "93.184.216.34",
            "v6.example": "2606:2800:220:1::1",
            # A public IPv4 site as an IPv6-only network with NAT64 sees it.
            "nat64.example": "64:ff9b::ba02:a3ae",
        },
    )

    network.ensure_public_destination("https://ok.example/book")
    network.ensure_public_destination("https://nat64.example/book")
    network.ensure_public_destination("https://v6.example/book")
    network.ensure_public_destination("https://does-not-resolve.example/book")


def test_other_schemes_are_refused():
    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination("file:///etc/passwd")


def test_configured_mirror_on_a_private_address_is_allowed(monkeypatch):
    monkeypatch.setattr(
        mirrors, "_get_config", lambda: {"OCEANOFPDF_MIRROR_URLS": ["http://lan-mirror.home"]}
    )
    _resolve_to(monkeypatch, {"lan-mirror.home": "192.168.1.20"})

    network.ensure_public_destination("http://lan-mirror.home/book")


def test_pinned_aa_base_url_on_a_private_address_is_allowed(monkeypatch):
    # The Primary Mirror setting can pin a URL that is not in the mirror list, and
    # network uses it as the active AA base, so the guard must trust it too.
    monkeypatch.setattr(
        mirrors, "_get_config", lambda: {"AA_BASE_URL": "http://aa.lan:8080", "AA_MIRROR_URLS": []}
    )
    _resolve_to(monkeypatch, {"aa.lan": "192.168.1.30", "other.lan": "192.168.1.31"})

    network.ensure_public_destination("http://aa.lan:8080/search?q=moby")
    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination("http://other.lan/")


def test_auto_aa_base_url_is_not_a_trusted_host(monkeypatch):
    monkeypatch.setattr(mirrors, "_get_config", lambda: {"AA_BASE_URL": "auto"})
    _resolve_to(monkeypatch, {"auto": "192.168.1.30"})

    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination("http://auto/")


@pytest.fixture
def internal_service():
    """A service on loopback that must not be reached, and the paths it was asked for."""
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            if self.path.startswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{server.server_port}/secret")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"INTERNAL get.php"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(port=server.server_port, hits=hits)
    server.shutdown()
    server.server_close()


def _answer_names_with(monkeypatch, table: dict[str, str]) -> None:
    """Answer the lookup a connection makes, as opposed to the one made ahead of it."""

    def fake_getaddrinfo(host, port, *args, **kwargs):
        return socket_getaddrinfo(table.get(host, host), port, *args, **kwargs)

    monkeypatch.setattr(network.socket, "getaddrinfo", fake_getaddrinfo)
    # What the DNS setup puts under its own wrapper if a test is what triggers it.
    monkeypatch.setattr(network, "original_getaddrinfo", fake_getaddrinfo)


def _configure_mirror(monkeypatch, url: str) -> None:
    monkeypatch.setattr(mirrors, "_get_config", lambda: {"LIBGEN_MIRROR_URLS": [url]})


@pytest.mark.parametrize("early_answer", [{"evil.example": "93.184.216.34"}, {}])
def test_name_that_changes_its_answer_is_refused_on_connect(
    monkeypatch, internal_service, early_answer
):
    """DNS rebinding, and a name that did not resolve when it was first checked."""
    _resolve_to(monkeypatch, early_answer)
    _answer_names_with(monkeypatch, {"evil.example": "127.0.0.1"})
    url = f"http://evil.example:{internal_service.port}/secret"

    network.ensure_public_destination(url)
    with pytest.raises(network.UnsafeDestinationError):
        network.get_public_session().get(url, timeout=5)
    assert http.download_url(url) is None
    assert internal_service.hits == []


def test_cover_fetch_refuses_a_name_that_changes_its_answer(
    monkeypatch, internal_service, tmp_path
):
    _answer_names_with(monkeypatch, {"evil.example": "127.0.0.1"})
    monkeypatch.setattr(image_cache, "hostname_resolves_publicly", lambda *_a, **_k: True)
    cache = image_cache.ImageCacheService(tmp_path)

    assert cache.fetch_and_cache("id", f"http://evil.example:{internal_service.port}/x") is None
    assert internal_service.hits == []


def test_image_fetch_reaches_a_private_address_only_on_the_trusted_origin(
    monkeypatch, internal_service, tmp_path
):
    """The identity provider may be on the LAN; anything else there stays out of reach."""
    _answer_names_with(monkeypatch, {"idp.example": "127.0.0.1"})
    cache = image_cache.ImageCacheService(tmp_path)
    base = f"http://idp.example:{internal_service.port}"

    cache.fetch_and_cache("other-port", f"{base}/a", trusted_url="http://idp.example/discovery")
    cache.fetch_and_cache("no-trust", f"{base}/b")
    assert internal_service.hits == []

    cache.fetch_and_cache("trusted", f"{base}/c", trusted_url=f"{base}/discovery")
    assert len(internal_service.hits) == 1


def test_torrent_fetch_refuses_a_name_that_changes_its_answer(monkeypatch, internal_service):
    _answer_names_with(monkeypatch, {"evil.example": "127.0.0.1"})
    monkeypatch.setattr(torrent_utils, "_resolve_host_addresses", lambda _host: ["93.184.216.34"])

    info = torrent_utils._fetch_torrent_info(
        f"http://evil.example:{internal_service.port}/x.torrent"
    )

    assert "non-public address" in info.fetch_error
    assert internal_service.hits == []


def test_redirect_to_a_private_address_is_refused(monkeypatch, internal_service):
    """The first hop is a configured mirror, which may be local. Where it points may not."""
    _configure_mirror(monkeypatch, f"http://mirror.example:{internal_service.port}")
    _answer_names_with(monkeypatch, {"mirror.example": "127.0.0.1"})
    url = f"http://mirror.example:{internal_service.port}/redirect/ads.php?md5=x"

    with pytest.raises(network.UnsafeDestinationError):
        network.get_public_session().get(url, timeout=5)
    assert scraper.fetch_page(url) is None
    assert annas_archive._extract_libgen_download_url(url) == ""
    assert [path for path in internal_service.hits if path == "/secret"] == []
    assert len(internal_service.hits) == 3


def test_configured_mirror_on_a_private_address_is_reached(monkeypatch, internal_service):
    _configure_mirror(monkeypatch, f"http://mirror.example:{internal_service.port}")
    _answer_names_with(monkeypatch, {"mirror.example": "127.0.0.1"})

    response = network.get_public_session().get(
        f"http://mirror.example:{internal_service.port}/page", timeout=5
    )

    assert response.text == "INTERNAL get.php"


def test_public_mirror_cannot_turn_its_name_on_the_network(monkeypatch, internal_service):
    """Being configured lets a mirror be local, not become local after answering publicly."""
    _configure_mirror(monkeypatch, f"http://mirror.example:{internal_service.port}")
    _answer_names_with(monkeypatch, {"mirror.example": "8.8.8.8"})
    assert network.resolve_destination("mirror.example", internal_service.port) == ["8.8.8.8"]

    _answer_names_with(monkeypatch, {"mirror.example": "127.0.0.1"})
    with pytest.raises(network.UnsafeDestinationError):
        network.get_public_session().get(
            f"http://mirror.example:{internal_service.port}/secret", timeout=5
        )
    assert internal_service.hits == []


@pytest.mark.parametrize(
    ("mirror", "port", "allowed"),
    [
        ("http://nas.example:8080", 8080, True),
        ("http://nas.example:8080", 9091, False),
        ("http://nas.example:8080", 443, False),
        ("http://nas.example", 443, True),
        ("https://nas.example", 80, True),
        ("https://nas.example", 8080, False),
    ],
)
def test_only_the_configured_port_of_a_local_mirror_is_allowed(monkeypatch, mirror, port, allowed):
    """The host of a mirror on the LAN usually runs other services too."""
    _configure_mirror(monkeypatch, mirror)
    _resolve_to(monkeypatch, {"nas.example": "192.168.1.10"})
    _answer_names_with(monkeypatch, {"nas.example": "192.168.1.10"})

    if allowed:
        network.ensure_public_destination(f"http://nas.example:{port}/")
        assert network.resolve_destination("nas.example", port) == ["192.168.1.10"]
        return
    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination(f"http://nas.example:{port}/")
    with pytest.raises(network.UnsafeDestinationError):
        network.resolve_destination("nas.example", port)


def test_refusal_on_connect_rotates_like_a_connection_error(monkeypatch, internal_service):
    """A mirror a DNS filter points at a private address must not stop the fail-over."""
    _answer_names_with(monkeypatch, {"blocked.example": "127.0.0.1"})

    with pytest.raises(requests.exceptions.ConnectionError) as caught:
        network.get_public_session().get(
            f"http://blocked.example:{internal_service.port}/", timeout=5
        )
    assert http._is_retryable_error(caught.value)


@pytest.mark.parametrize("url", ["http://ok.example:99999/", "http:///x", "//ok.example/"])
def test_malformed_urls_are_refused(url):
    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination(url)


def test_services_still_reach_the_lan_through_the_plain_session(internal_service):
    response = network.get_session().get(f"http://127.0.0.1:{internal_service.port}/", timeout=5)

    assert response.status_code == 200


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_connection_dials_the_checked_address_under_the_original_name(monkeypatch, scheme):
    """The private answer is skipped, the next one is tried, and TLS still sees the name."""
    monkeypatch.setattr(
        network.socket,
        "getaddrinfo",
        lambda *_a, **_k: [
            (2, 1, 6, "", (address, 443)) for address in ("10.0.0.5", "8.8.8.8", "9.9.9.9")
        ],
    )
    dialled = []

    def fake_create_connection(address, *_args, **_kwargs):
        dialled.append(address[0])
        if address[0] == "8.8.8.8":
            raise OSError("unreachable")
        return "socket"

    monkeypatch.setattr("urllib3.util.connection.create_connection", fake_create_connection)
    adapter = network.get_public_session().get_adapter(f"{scheme}://book.example")
    pool = adapter.poolmanager.connection_from_host("book.example", 443, scheme)
    connection = pool.ConnectionCls("book.example", 443)

    assert connection._new_conn() == "socket"
    assert dialled == ["8.8.8.8", "9.9.9.9"]
    assert connection.host == "book.example"


def test_unresolvable_name_is_an_ordinary_connection_error(monkeypatch):
    def fail(*_args, **_kwargs):
        raise network.socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(network.socket, "getaddrinfo", fail)

    with pytest.raises(requests.exceptions.ConnectionError):
        network.get_public_session().get("http://gone.example/", timeout=5)


def test_name_the_custom_resolver_gives_up_on_is_a_dns_failure(monkeypatch):
    """The wrapper then answers with the name itself, which is not an address to connect to.

    It has to read as a DNS failure, which is what moves a search on to the next mirror.
    """

    def fail(*_args, **_kwargs):
        raise network.socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(network, "original_getaddrinfo", fail)
    monkeypatch.setattr(
        network.socket,
        "getaddrinfo",
        network.create_custom_getaddrinfo(lambda _host: [], lambda _host: []),
    )

    with pytest.raises(requests.exceptions.ConnectionError) as caught:
        network.get_public_session().get("http://gone.example/", timeout=5)
    assert http._fatal_mirror_reason(caught.value) == "DNS does not resolve"


def test_proxied_request_checks_the_name_and_may_use_a_local_proxy(monkeypatch, internal_service):
    """The proxy makes the connection, so it can be on the LAN and the target cannot."""
    proxies = {"http": f"http://127.0.0.1:{internal_service.port}"}
    _resolve_to(monkeypatch, {"ok.example": "93.184.216.34", "internal.example": "10.0.0.9"})
    session = network.get_public_session()

    assert session.get("http://ok.example/a", proxies=proxies, timeout=5).status_code == 200
    with pytest.raises(network.UnsafeDestinationError):
        session.get("http://internal.example/b", proxies=proxies, timeout=5)
    assert internal_service.hits == ["http://ok.example/a"]


def test_mirrors_are_no_exception_for_a_url_a_user_wrote(monkeypatch, internal_service):
    _configure_mirror(monkeypatch, f"http://mirror.example:{internal_service.port}")
    _answer_names_with(monkeypatch, {"mirror.example": "127.0.0.1"})
    _resolve_to(monkeypatch, {"mirror.example": "127.0.0.1"})
    url = f"http://mirror.example:{internal_service.port}/"

    network.ensure_public_destination(url)
    with pytest.raises(network.UnsafeDestinationError):
        network.ensure_public_destination(url, allow_mirrors=False)
    with pytest.raises(network.UnsafeDestinationError):
        network.PublicNetworkSession(allow_mirrors=False).get(url, timeout=5)
    assert internal_service.hits == []
    assert network.PublicNetworkSession().get(url, timeout=5).status_code == 200


@pytest.mark.parametrize(("allow_unresolved", "expected"), [(True, True), (False, False)])
def test_custom_dns_giving_a_name_back_counts_as_unresolved(
    monkeypatch, allow_unresolved, expected
):
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda host, port, *_a: [(2, 1, 6, "", (host, port))]
    )

    assert (
        network.hostname_resolves_publicly(
            "gone.example", allow_unresolved=allow_unresolved, use_custom_dns=True
        )
        is expected
    )


def test_public_shared_session_keeps_no_cookies():
    session = network.get_public_session()

    assert session is network.get_public_session()
    assert session is not network.get_session()
    assert session.cookies.get_policy().set_ok(None, None) is False
