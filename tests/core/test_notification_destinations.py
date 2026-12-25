"""A user's own notification routes cannot make Shelfmark connect to a non-public address.

Real Apprise plugins send to real servers on loopback. ``PUBLIC_IP`` stands for a server on
the internet: a connection to it is delivered to loopback, and ``net.dialled`` keeps the
address that was asked for. Anything else that reaches loopback got there because Shelfmark
connected to 127.0.0.1 itself.
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import socket
import ssl
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import apprise
import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from shelfmark.config.notifications_settings import build_notification_test_result
from shelfmark.core import mirrors, notification_guard, notifications
from shelfmark.core.notifications import NotificationContext, NotificationEvent
from shelfmark.download import network

PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_2 = "93.184.216.35"
NAME = "push.example.com"

# The path each service posts to when the route is ``<scheme>://host/target``.
SERVICES = {"ntfy": "/", "gotify": "/message"}


class _Net:
    """Scripted DNS, plus a record of every address a socket was pointed at."""

    def __init__(self) -> None:
        self.answers: dict[str, list[list[str] | None]] = {}
        self.dialled: list[str] = []

    def resolve(self, name: str, *answers: list[str] | None) -> None:
        """Answer lookups of ``name`` in turn, repeating the last. ``None`` does not resolve."""
        self.answers[name] = list(answers)


@pytest.fixture
def net(monkeypatch):
    """Replace DNS and route the public addresses to loopback. No proxy is configured."""
    fake = _Net()
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect

    def _getaddrinfo(host, port, family=0, socket_type=0, proto=0, flags=0):
        name = host.decode() if isinstance(host, bytes) else str(host)
        if name not in fake.answers:
            # Literals resolve to themselves. Real names are never looked up.
            return real_getaddrinfo(
                host, port, family, socket_type, proto, flags | socket.AI_NUMERICHOST
            )
        script = fake.answers[name]
        answer = script.pop(0) if len(script) > 1 else script[0]
        if answer is None:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [
            info
            for address in answer
            for info in real_getaddrinfo(address, port, 0, socket_type, proto, flags)
        ]

    def _connect(self, address):
        fake.dialled.append(address[0])
        if address[0] in (PUBLIC_IP, PUBLIC_IP_2):
            address = ("127.0.0.1", *address[1:])
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
    # What a name is looked up with before it is handed to a proxy.
    monkeypatch.setattr(network, "_system_getaddrinfo", _getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", _connect)
    for variable in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(variable, raising=False)
        monkeypatch.delenv(variable.lower(), raising=False)
    return fake


class _Server:
    """A loopback HTTP server that records requests and answers 200, or a redirect."""

    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        self.requests: list[dict] = []
        self.redirect: tuple[int, str] | None = None
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                outer.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "host": self.headers.get("Host"),
                        "authorization": self.headers.get("Authorization"),
                        "body": self.rfile.read(length),
                    }
                )
                status, location = outer.redirect or (200, "")
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def do_GET(self) -> None:
                self.do_POST()

            def log_message(self, format, *args):  # noqa: A002
                return

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        if tls is not None:
            self._http.socket = tls.wrap_socket(self._http.socket, server_side=True)
        self.port = self._http.server_address[1]
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def public_server():
    """The server the user runs on the internet."""
    server = _Server()
    yield server
    server.close()


@pytest.fixture
def internal():
    """A service on Shelfmark's own loopback that no user route may reach."""
    server = _Server()
    yield server
    server.close()


CONTEXT = NotificationContext(
    event=NotificationEvent.REQUEST_CREATED, title="Dune", author="Frank Herbert", username="amy"
)


def _send_as_user(url: str) -> dict:
    """Deliver one of the user's own routes the way the notification worker does."""
    results: list[dict] = []
    real_send = notifications._send_admin_event

    def _recording_send(*args, **kwargs):
        results.append(real_send(*args, **kwargs))
        return results[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(notifications, "_send_admin_event", _recording_send)
        notifications._dispatch_user_async(5, CONTEXT.event, CONTEXT, [url])
    return results[0] if results else {"success": False, "message": "refused before sending"}


def _press_test_button(url: str) -> dict:
    """Run the Test button for one of the user's own routes."""
    return build_notification_test_result(
        [{"event": "all", "url": url}], scope_label="personal", user_scope=True
    )


@pytest.fixture(params=[_send_as_user, _press_test_button], ids=["send", "test-button"])
def deliver(request):
    """Both ways a user's own route gets sent."""
    return request.param


@pytest.fixture(params=sorted(SERVICES))
def service(request):
    """Both schemes whose host the user chooses."""
    return request.param


class TestRedirects:
    @pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
    @pytest.mark.parametrize("query", ["", "?redirect=yes"])
    def test_a_redirect_is_not_followed(
        self, net, public_server, internal, service, deliver, status, query
    ):
        """``redirect=yes`` in the URL is Apprise's own override, and the user writes the URL."""
        net.resolve(NAME, [PUBLIC_IP])
        public_server.redirect = (status, f"http://127.0.0.1:{internal.port}/admin")

        result = deliver(f"{service}://{NAME}:{public_server.port}/target{query}")

        assert [r["path"] for r in public_server.requests] == [SERVICES[service]]
        assert internal.requests == []
        assert net.dialled == [PUBLIC_IP]
        assert result["success"] is False

    def test_the_failure_says_why(self, net, public_server, service, deliver):
        """A server that moved http to https is the likely honest cause."""
        net.resolve(NAME, [PUBLIC_IP])
        public_server.redirect = (308, f"https://{NAME}/")

        result = deliver(f"{service}://{NAME}:{public_server.port}/target")

        assert "redirect" in result["details"][0]

    @pytest.mark.parametrize("query", ["", "?redirect=yes"])
    def test_a_hosted_service_is_not_followed_either(
        self, net, public_server, internal, monkeypatch, deliver, query
    ):
        net.resolve("discord.example.com", [PUBLIC_IP])
        plugin_class = type(apprise.Apprise.instantiate("discord://1234567890/abcdefghijk"))
        monkeypatch.setattr(
            plugin_class, "notify_url", f"http://discord.example.com:{public_server.port}/api"
        )
        public_server.redirect = (307, f"http://127.0.0.1:{internal.port}/admin")

        deliver(f"discord://1234567890/abcdefghijk{query}")

        assert len(public_server.requests) == 1
        assert internal.requests == []


class TestResolution:
    # How many lookups come before the connection's own is Apprise's and the checks' business,
    # so the name turns private after one, two or three public answers.
    @pytest.mark.parametrize("public_answers", [1, 2, 3])
    def test_a_name_that_rebinds_never_reaches_loopback(
        self, net, internal, service, deliver, public_answers
    ):
        net.resolve(NAME, *[[PUBLIC_IP]] * public_answers, ["127.0.0.1"])

        deliver(f"{service}://{NAME}:{internal.port}/target")

        assert "127.0.0.1" not in net.dialled

    def test_a_name_that_rebinds_after_the_check_is_refused(self, net, internal, service, deliver):
        net.resolve(NAME, [PUBLIC_IP], ["127.0.0.1"])

        result = deliver(f"{service}://{NAME}:{internal.port}/target")

        assert internal.requests == []
        assert net.dialled == []
        assert "non-public address" in result["details"][0]

    def test_a_name_that_first_does_not_resolve_never_reaches_loopback(
        self, net, internal, service, deliver
    ):
        net.resolve(NAME, None, ["127.0.0.1"])

        result = deliver(f"{service}://{NAME}:{internal.port}/target")

        assert internal.requests == []
        assert net.dialled == []
        assert result["success"] is False

    def test_one_private_answer_among_public_ones_is_refused(self, net, internal, service, deliver):
        net.resolve(NAME, [PUBLIC_IP, "127.0.0.1"])

        result = deliver(f"{service}://{NAME}:{internal.port}/target")

        assert net.dialled == []
        assert result["success"] is False

    def test_a_private_answer_that_joins_a_public_one_later_is_not_dialled(
        self, net, service, deliver
    ):
        net.resolve(NAME, [PUBLIC_IP], ["127.0.0.1", PUBLIC_IP])

        deliver(f"{service}://{NAME}:9/target")

        assert set(net.dialled) == {PUBLIC_IP}

    def test_a_mirror_on_the_lan_is_no_exception(
        self, net, internal, service, deliver, monkeypatch
    ):
        """A book fetch may go there. A route is the user's, and it would be a POST."""
        mirror = f"http://mirror.lan:{internal.port}"
        monkeypatch.setattr(mirrors, "_get_config", lambda: {"LIBGEN_MIRROR_URLS": [mirror]})
        net.resolve("mirror.lan", [PUBLIC_IP], ["127.0.0.1"])

        result = deliver(f"{service}://mirror.lan:{internal.port}/target")

        assert internal.requests == []
        assert result["success"] is False

    def test_a_name_that_custom_dns_gives_back_unresolved_is_not_dialled(
        self, net, internal, service, deliver, monkeypatch
    ):
        """Custom DNS answers with the name itself when nothing resolved it.

        Given to a socket, that name would be looked up once more, unchecked.
        """
        net.resolve(NAME, None)
        scripted = socket.getaddrinfo

        def _custom(host, port, family=0, socket_type=0, proto=0, flags=0):
            if host == NAME:
                return [(socket.AF_INET, socket_type, proto, "", (host, port))]
            return scripted(host, port, family, socket_type, proto, flags)

        monkeypatch.setattr(socket, "getaddrinfo", _custom)

        result = deliver(f"{service}://{NAME}:{internal.port}/target")

        assert net.dialled == []
        assert result["success"] is False

    @pytest.mark.parametrize("host", ["\u00e9127.0.0.1", "127.0.0\u00e9.1", "127.0.0.1\u200b"])
    def test_a_character_dropped_before_sending_does_not_hide_the_host(
        self, net, internal, service, deliver, host
    ):
        """Non-ASCII characters are stripped from a URL that is sent, so from the check too."""
        for name in (host, host.encode("idna").decode()):
            if name != "127.0.0.1":
                net.resolve(name, None)

        result = deliver(f"{service}://{host}:{internal.port}/target")

        assert internal.requests == []
        assert result["success"] is False


class TestDelivery:
    def test_a_public_server_gets_the_notification(self, net, public_server, service, deliver):
        net.resolve(NAME, [PUBLIC_IP])

        result = deliver(f"{service}://{NAME}:{public_server.port}/target?priority=high")

        assert result["success"] is True
        (request,) = public_server.requests
        assert request["method"] == "POST"
        assert request["path"] == SERVICES[service]
        # Dialled by address, still asked for by name.
        assert request["host"] == f"{NAME}:{public_server.port}"
        assert json.loads(request["body"])["title"] == "New Request"

    def test_a_topic_alone_still_goes_to_ntfy_sh(self, net, deliver):
        """``ntfy://topic`` has no host; the topic is not one to look up and refuse."""
        net.resolve("my-topic", None)
        net.resolve("ntfy.sh", [PUBLIC_IP])

        deliver("ntfy://my-topic")

        assert net.dialled == [PUBLIC_IP]

    def test_an_access_token_is_still_sent(self, net, public_server, deliver):
        net.resolve(NAME, [PUBLIC_IP])

        deliver(f"ntfy://{NAME}:{public_server.port}/target?token=tk_AgQdq7mVBoFD37zQVN29RhuMzNIz2")

        (request,) = public_server.requests
        assert request["authorization"] == "Bearer tk_AgQdq7mVBoFD37zQVN29RhuMzNIz2"

    def test_the_next_address_is_tried_when_one_does_not_answer(
        self, net, public_server, service, deliver, monkeypatch
    ):
        net.resolve(NAME, [PUBLIC_IP_2, PUBLIC_IP])
        routed_connect = socket.socket.connect

        def _connect(self, address):
            if address[0] == PUBLIC_IP_2:
                net.dialled.append(address[0])
                raise ConnectionRefusedError
            return routed_connect(self, address)

        monkeypatch.setattr(socket.socket, "connect", _connect)

        result = deliver(f"{service}://{NAME}:{public_server.port}/target")

        assert result["success"] is True
        assert net.dialled == [PUBLIC_IP_2, PUBLIC_IP]

    def test_https_still_checks_the_certificate_against_the_name(
        self, net, service, deliver, tls_server
    ):
        net.resolve(NAME, [PUBLIC_IP])
        net.resolve("other.example.com", [PUBLIC_IP])

        good = deliver(f"{service}s://{NAME}:{tls_server.port}/target")
        wrong_name = deliver(f"{service}s://other.example.com:{tls_server.port}/target")

        assert good["success"] is True
        assert wrong_name["success"] is False
        assert len(tls_server.requests) == 1


@pytest.fixture
def tls_server(tmp_path, monkeypatch):
    """An https server whose certificate is for ``NAME`` and is trusted by requests."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAME)])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(NAME)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    chain = tmp_path / "server.pem"
    chain.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(chain))
    server = _Server(tls=context)
    yield server
    server.close()


class TestOperatorRoutes:
    """Routes the operator set are trusted: LAN targets and redirects keep working."""

    @staticmethod
    def _global_route(url: str) -> None:
        notifications._dispatch_admin_async(CONTEXT.event, CONTEXT, [url])

    @staticmethod
    def _inherited_default(url: str) -> None:
        notifications._dispatch_user_async(5, CONTEXT.event, CONTEXT, [url], admin_default=True)

    @staticmethod
    def _test_button(url: str) -> None:
        build_notification_test_result([{"event": "all", "url": url}], scope_label="global")

    @pytest.fixture(
        params=["_global_route", "_inherited_default", "_test_button"],
        ids=["global", "inherited-default", "test-button"],
    )
    def deliver_trusted(self, request):
        return getattr(self, request.param)

    def test_a_lan_server_gets_the_notification(self, net, internal, service, deliver_trusted):
        deliver_trusted(f"{service}://127.0.0.1:{internal.port}/target")

        assert [r["path"] for r in internal.requests] == [SERVICES[service]]

    def test_a_redirect_inside_the_lan_is_followed(
        self, net, public_server, internal, service, deliver_trusted
    ):
        public_server.redirect = (307, f"http://127.0.0.1:{internal.port}/moved")

        deliver_trusted(f"{service}://127.0.0.1:{public_server.port}/target")

        assert [(r["method"], r["path"]) for r in internal.requests] == [("POST", "/moved")]

    def test_a_personal_send_changes_nothing_for_them(
        self, net, public_server, internal, service, deliver_trusted
    ):
        """The restriction belongs to the one send, not to the Apprise plugin."""
        net.resolve(NAME, [PUBLIC_IP])
        assert _send_as_user(f"{service}://{NAME}:{public_server.port}/target")["success"]

        deliver_trusted(f"{service}://127.0.0.1:{internal.port}/target")

        assert len(internal.requests) == 1


class TestBehindAProxy:
    """The proxy does the connecting, so the name is checked before it is handed over."""

    @pytest.fixture
    def proxy(self, net, internal, monkeypatch):
        """A proxy on the LAN, set the way Settings → Network sets it for Apprise."""
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{internal.port}")
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{internal.port}")
        return internal

    def test_a_public_name_goes_through_it(self, net, proxy, service, deliver):
        net.resolve(NAME, [PUBLIC_IP])

        result = deliver(f"{service}://{NAME}/target")

        assert result["success"] is True
        assert [r["path"] for r in proxy.requests] == [f"http://{NAME}{SERVICES[service]}"]
        assert net.dialled == ["127.0.0.1"]

    def test_a_name_only_the_proxy_can_resolve_goes_through_it(self, net, proxy, service, deliver):
        net.resolve(NAME, None)

        result = deliver(f"{service}://{NAME}/target")

        assert result["success"] is True
        assert len(proxy.requests) == 1

    def test_a_name_that_turns_private_is_not_handed_over(self, net, proxy, service, deliver):
        net.resolve(NAME, [PUBLIC_IP], ["10.0.0.5"])

        result = deliver(f"{service}://{NAME}/target")

        assert proxy.requests == []
        assert "non-public address" in result["details"][0]

    def test_a_redirect_is_not_followed(self, net, proxy, service, deliver):
        net.resolve(NAME, [PUBLIC_IP])
        proxy.redirect = (307, "http://10.0.0.5/admin")

        result = deliver(f"{service}://{NAME}/target")

        assert len(proxy.requests) == 1
        assert result["success"] is False


class TestPublicAddress:
    @pytest.mark.parametrize("address", ["64:ff9b::7f00:1", "::10.0.0.1", "fec0::1"])
    def test_a_route_to_one_is_refused(self, net, service, address):
        assert ipaddress.ip_address(address).is_global  # why is_global alone is not enough

        assert notifications.user_route_url_problem(f"{service}://[{address}]/target") is not None


class TestGuardedPlugin:
    def test_a_plugin_that_cannot_be_guarded_is_not_sent(
        self, net, public_server, deliver, monkeypatch
    ):
        """If Apprise stops calling ``requests`` from the plugin, the route fails."""
        net.resolve(NAME, [PUBLIC_IP])
        notification_guard._guarded_class.cache_clear()
        monkeypatch.setattr(notification_guard, "requests", object())

        result = deliver(f"ntfy://{NAME}:{public_server.port}/target")

        notification_guard._guarded_class.cache_clear()
        assert result["success"] is False
        assert public_server.requests == []

    def test_apprise_keeps_its_own_plugin(self, net, public_server):
        net.resolve(NAME, [PUBLIC_IP])
        _send_as_user(f"ntfy://{NAME}:{public_server.port}/target")

        assert sys.modules["apprise.plugins.ntfy"].requests is requests
