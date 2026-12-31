"""The Chrome client against a real local server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock

import pytest
import requests

from shelfmark.release_sources.zlibrary import chrome_client


@pytest.fixture
def server():
    """A server that records each request; /big and /moved answer specially."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            seen.append((self.command, self.path, dict(self.headers), body))
            status = 307 if self.path == "/moved" else 200
            payload = b"x" * 200_000 if self.path == "/big" else json.dumps({"success": 1}).encode()
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = _answer  # noqa: N815

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen
    httpd.shutdown()


def _send(url, method="GET", data=None, headers=None, max_bytes=100_000):
    return chrome_client.send_as_chrome(
        method, url, data=data, headers=headers or {}, timeout=(3, 5), max_bytes=max_bytes
    )


def test_sends_one_coherent_browser(server):
    base, seen = server
    response = _send(
        base + "/eapi/book/search",
        "POST",
        data=[("message", "é & b"), ("extensions[]", "epub"), ("extensions[]", "pdf")],
        headers={
            "User-Agent": "Old",
            "Accept": "application/json",
            "source": "android",
            "Cookie": "a=1",
        },
    )
    assert isinstance(response, requests.Response)
    assert response.json() == {"success": 1} and not response.is_redirect
    ((method, _path, headers, body),) = seen
    headers = {name.lower(): value for name, value in headers.items()}
    assert method == "POST"
    assert body == "message=%C3%A9+%26+b&extensions%5B%5D=epub&extensions%5B%5D=pdf"
    assert "Chrome/" in headers["user-agent"] and headers["accept"] == "*/*"
    assert headers["source"] == "android" and headers["cookie"] == "a=1"
    assert headers["sec-fetch-mode"] == "cors" and "sec-fetch-user" not in headers


def test_redirect_is_not_followed(server):
    base, seen = server
    response = _send(base + "/moved", headers={"Cookie": "remix_userkey=K"})
    assert response.status_code == 307 and response.is_redirect
    assert len(seen) == 1


def test_oversized_answer_is_refused(server):
    with pytest.raises(chrome_client.ResponseTooLargeError):
        _send(server[0] + "/big")


def test_failure_becomes_a_requests_error_without_details():
    with pytest.raises(requests.exceptions.ConnectionError) as error:
        _send("http://127.0.0.1:9/", headers={"Cookie": "remix_userkey=SECRETKEY"})
    assert "SECRETKEY" not in str(error.value) and "127.0.0.1" not in str(error.value)


@pytest.mark.parametrize("verify", [True, False])
def test_network_settings_are_applied(monkeypatch, verify):
    used = {}

    class _Session:
        def __init__(self, **kwargs):
            used.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def request(self, method, url, **kwargs):
            used.update(kwargs)
            return MagicMock(status_code=200, headers={})

    monkeypatch.setattr(chrome_client.curl_requests, "Session", _Session)
    monkeypatch.setattr(chrome_client.network, "get_ssl_verify", lambda url: verify)
    monkeypatch.setattr(chrome_client.network, "proxy_for", lambda url: "socks5://proxy:1080")
    _send("https://z-lib.example/")
    assert used["verify"] is verify and used["proxy"] == "socks5://proxy:1080"
    assert used["allow_redirects"] is False and used["thread"] == "gevent"


def test_proxy_choice_ignores_the_environment_of_libcurl(server, monkeypatch):
    """libcurl matches NO_PROXY on parent domains too, and reads http_proxy by itself."""
    base, seen = server
    monkeypatch.setenv("NO_PROXY", "z-lib.invalid")
    monkeypatch.setenv("no_proxy", "z-lib.invalid")
    monkeypatch.setattr(chrome_client.network, "proxy_for", lambda url: base)
    assert _send("http://www.z-lib.invalid/through").status_code == 200
    assert [path for _, path, _, _ in seen] == ["http://www.z-lib.invalid/through"]

    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setattr(chrome_client.network, "proxy_for", lambda url: None)
    assert _send(base + "/direct").status_code == 200
    assert seen[-1][1] == "/direct"
