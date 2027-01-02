"""get_browser_session() offers a browser's ciphers and still checks certificates."""

import contextlib
import socket
import ssl
import threading
from datetime import UTC, datetime, timedelta

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from shelfmark.download import network


def _serve(handle):
    """Run ``handle`` for each connection to a local port, and return the listener."""
    listener = socket.create_server(("127.0.0.1", 0))

    def accept():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(connection,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return listener


@pytest.fixture
def server(tmp_path):
    """An HTTPS server for ``localhost``: its port, its certificate and the ciphers offered."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    context.set_ciphers("ALL")  # so that every cipher the client offers counts as shared
    offered: list[set[str]] = []

    def handle(connection):
        with contextlib.suppress(OSError), context.wrap_socket(connection, server_side=True) as tls:
            offered.append({cipher[0] for cipher in tls.shared_ciphers() or ()})
            tls.recv(65536)
            tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    listener = _serve(handle)
    yield listener.getsockname()[1], str(cert_file), offered
    listener.close()


@pytest.fixture
def connect_proxy():
    """An HTTP proxy that tunnels CONNECT, and the targets it was asked for."""
    targets: list[str] = []

    def pump(source, target):
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                target.sendall(data)
            target.shutdown(socket.SHUT_WR)

    def handle(connection):
        target = connection.recv(65536).split()[1].decode()
        targets.append(target)
        host, port = target.rsplit(":", 1)
        with connection, socket.create_connection((host, int(port))) as upstream:
            connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            back = threading.Thread(target=pump, args=(upstream, connection), daemon=True)
            back.start()
            pump(connection, upstream)
            back.join(5)

    listener = _serve(handle)
    yield f"http://127.0.0.1:{listener.getsockname()[1]}", targets
    listener.close()


@pytest.fixture
def settings(monkeypatch):
    values = {"CERTIFICATE_VALIDATION": "enabled"}
    monkeypatch.setattr(network.app_config, "get", lambda key, default="": values.get(key, default))
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)
    return values


@pytest.mark.parametrize("proxied", [False, True], ids=["direct", "through a proxy"])
def test_only_browser_ciphers_are_offered(server, connect_proxy, settings, monkeypatch, proxied):
    port, cert_file, offered = server
    proxy, targets = connect_proxy
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert_file)

    response = network.get_browser_session().get(
        f"https://localhost:{port}/", timeout=5, proxies={"https": proxy} if proxied else None
    )

    assert response.text == "ok"
    assert targets == ([f"localhost:{port}"] if proxied else [])
    (ciphers,) = offered
    assert {name for name in ciphers if not name.startswith("TLS_")} == {
        f"ECDHE-{key}-{cipher}"
        for key in ("ECDSA", "RSA")
        for cipher in ("AES128-GCM-SHA256", "AES256-GCM-SHA384", "CHACHA20-POLY1305")
    }


def test_an_untrusted_certificate_is_refused_after_a_request_that_did_not_check(server, settings):
    """The two requests must not share a TLS context, whose verify mode urllib3 changes."""
    port, _, _ = server
    url = f"https://localhost:{port}/"
    session = network.get_browser_session()

    settings["CERTIFICATE_VALIDATION"] = "disabled"
    assert session.get(url, timeout=5).text == "ok"

    settings["CERTIFICATE_VALIDATION"] = "enabled"
    with pytest.raises(requests.exceptions.SSLError):
        session.get(url, timeout=5)


def test_a_certificate_for_another_host_is_refused(server, settings, monkeypatch):
    port, cert_file, _ = server
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert_file)

    with pytest.raises(requests.exceptions.SSLError):
        network.get_browser_session().get(f"https://127.0.0.1:{port}/", timeout=5)
