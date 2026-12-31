"""Size limit and log content of the Z-Library client, against real responses."""

import io
import logging

import pytest
import requests
from urllib3.response import HTTPResponse

from shelfmark.download.network import get_session
from shelfmark.release_sources.zlibrary import api as zlibrary_api
from shelfmark.release_sources.zlibrary.api import ZLibraryClient, ZLibraryError


@pytest.fixture(autouse=True)
def _reset_client_state():
    ZLibraryClient._sessions.clear()
    ZLibraryClient._chrome_domains.clear()
    ZLibraryClient._last_good_domain = None
    yield
    ZLibraryClient._sessions.clear()
    ZLibraryClient._chrome_domains.clear()
    ZLibraryClient._last_good_domain = None


def _real(body: bytes) -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    response.raw = HTTPResponse(io.BytesIO(body), status=200, preload_content=False)
    return response


def _client(monkeypatch, answer, **account) -> ZLibraryClient:
    monkeypatch.setattr(get_session(), "request", lambda *a, **k: answer(k))
    return ZLibraryClient(["https://z-lib.example"], **account)


def test_real_streamed_answer_is_still_read(monkeypatch):
    seen = []

    def answer(kwargs):
        seen.append(kwargs)
        return _real(b'{"success": 1, "user": {"id": 42, "remix_userkey": "K"}}')

    session = _client(monkeypatch, answer, email="me@example.com", password="pw").login()
    assert (session.user_id, session.user_key) == ("42", "K")
    assert seen[0]["stream"] is True and seen[0]["allow_redirects"] is False


def test_oversized_answer_is_refused(monkeypatch):
    monkeypatch.setattr(zlibrary_api, "_MAX_ANSWER_BYTES", 1000)
    client = _client(monkeypatch, lambda k: _real(b"x" * 5000))
    with pytest.raises(ZLibraryError, match="ResponseTooLargeError"):
        client.search("example")


def test_failed_request_never_logs_the_cookie(monkeypatch, caplog):
    def answer(kwargs):
        raise requests.exceptions.InvalidHeader(f"bad header {kwargs['headers']['Cookie']}")

    client = _client(monkeypatch, answer, session_user_id="7", session_key="SECRETKEY")
    with caplog.at_level(logging.DEBUG), pytest.raises(ZLibraryError) as error:
        client.profile()
    assert "SECRETKEY" not in caplog.text and "SECRETKEY" not in str(error.value)
