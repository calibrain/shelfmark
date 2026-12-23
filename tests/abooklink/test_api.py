"""Unit tests for the abook.link API client."""

from __future__ import annotations

import pytest

from shelfmark.release_sources.abooklink import api
from shelfmark.release_sources.abooklink.api import (
    AbookLinkApiError,
    AbookLinkClient,
    AbookLinkUnlockLimitError,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None, bad_json=False):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """Stands in for NetworkSession: records calls, returns scripted responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _client_with(responses, api_key="abook_test_key"):
    client = AbookLinkClient(api_key)
    session = FakeSession(responses)
    client._session = session
    return client, session


class TestRequestPlumbing:
    def test_missing_key_raises(self):
        client, _ = _client_with([])
        client.api_key = ""
        with pytest.raises(AbookLinkApiError, match="API key is not configured"):
            client.capabilities()

    def test_capabilities_uses_bearer_and_v1_path(self):
        client, session = _client_with([FakeResponse(payload={"scopes": ["catalogue:read"]})])
        result = client.capabilities()
        assert result == {"scopes": ["catalogue:read"]}
        call = session.calls[0]
        assert call["method"] == "GET"
        assert call["url"] == "https://abook.link/api/abook/v1/capabilities"
        assert call["headers"]["Authorization"] == "Bearer abook_test_key"

    def test_search_books_drops_empty_params(self):
        client, session = _client_with([FakeResponse(payload={"items": []})])
        client.search_books(title="Dune", author="", limit=20)
        assert session.calls[0]["params"] == {"title": "Dune", "limit": 20}

    def test_unlock_book_is_a_post(self):
        client, session = _client_with(
            [FakeResponse(payload={"searchString": "abook.link - x", "password": "pw"})]
        )
        result = client.unlock_book("12345")
        assert result["searchString"] == "abook.link - x"
        assert session.calls[0]["method"] == "POST"
        assert session.calls[0]["url"] == "https://abook.link/api/abook/v1/books/12345/unlock"

    def test_get_book_unwraps_item(self):
        client, _ = _client_with([FakeResponse(payload={"item": {"id": "1", "details": {}}})])
        assert client.get_book("1") == {"id": "1", "details": {}}

    def test_get_book_accepts_flat_response(self):
        client, _ = _client_with([FakeResponse(payload={"id": "1", "details": {}})])
        assert client.get_book("1") == {"id": "1", "details": {}}


class TestErrorMapping:
    def test_401_carries_code_and_status(self):
        client, _ = _client_with(
            [
                FakeResponse(
                    401,
                    {
                        "error": {
                            "code": "invalid_key",
                            "message": "The developer key is invalid, expired or revoked.",
                        }
                    },
                )
            ]
        )
        with pytest.raises(AbookLinkApiError) as excinfo:
            client.capabilities()
        assert excinfo.value.status == 401
        assert excinfo.value.code == "invalid_key"
        assert "invalid, expired or revoked" in str(excinfo.value)

    def test_unlock_limit_is_its_own_error(self):
        client, _ = _client_with(
            [
                FakeResponse(
                    429,
                    {"error": {"code": "unlock_limit", "message": "Daily unlock limit reached"}},
                    {"Retry-After": "3600"},
                )
            ]
        )
        with pytest.raises(AbookLinkUnlockLimitError) as excinfo:
            client.unlock_book("1")
        assert excinfo.value.retry_after == 3600

    def test_rate_limited_waits_and_retries_once(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr(api.time, "sleep", lambda seconds: sleeps.append(seconds))
        client, session = _client_with(
            [
                FakeResponse(
                    429,
                    {"error": {"code": "rate_limited", "message": "Slow down"}},
                    {"Retry-After": "7"},
                ),
                FakeResponse(payload={"ok": True}),
            ]
        )
        assert client.capabilities() == {"ok": True}
        assert sleeps == [7]
        assert len(session.calls) == 2

    def test_rate_limited_gives_up_after_one_retry(self, monkeypatch):
        monkeypatch.setattr(api.time, "sleep", lambda _s: None)
        retry = FakeResponse(
            429,
            {"error": {"code": "rate_limited", "message": "Slow down"}},
            {"Retry-After": "5"},
        )
        client, _ = _client_with([retry, retry])
        with pytest.raises(AbookLinkApiError) as excinfo:
            client.capabilities()
        assert excinfo.value.code == "rate_limited"

    def test_connection_error_is_wrapped(self):
        import requests

        client, _ = _client_with([requests.ConnectionError("boom")])
        with pytest.raises(AbookLinkApiError, match="Could not reach abook\\.link"):
            client.capabilities()

    def test_unreadable_response(self):
        client, _ = _client_with([FakeResponse(payload=None, bad_json=True)])
        with pytest.raises(AbookLinkApiError, match="unreadable response"):
            client.capabilities()


class TestRateLimitRespect:
    def test_retry_after_http_date_is_parsed(self):
        from datetime import UTC, datetime, timedelta

        when = datetime.now(UTC) + timedelta(seconds=20)
        raw = when.strftime("%a, %d %b %Y %H:%M:%S GMT")
        parsed = api._parse_retry_after(raw)
        assert parsed is not None
        assert 15 <= parsed <= 25
        assert api._parse_retry_after("not a delay") is None
        assert api._parse_retry_after(None) is None

    def test_retry_after_fractional_http_date_rounds_up(self):
        from datetime import UTC, datetime, timedelta

        when = datetime.now(UTC) + timedelta(seconds=20.4)
        raw = when.strftime("%a, %d %b %Y %H:%M:%S GMT")
        assert api._parse_retry_after(raw) >= 20

    def test_rate_limit_long_delay_is_not_retried_early(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr(api.time, "sleep", lambda seconds: sleeps.append(seconds))
        client, session = _client_with(
            [
                FakeResponse(
                    429,
                    {"error": {"code": "rate_limited", "message": "Slow down"}},
                    {"Retry-After": "3600"},
                ),
                FakeResponse(payload={"ok": True}),
            ]
        )
        with pytest.raises(AbookLinkApiError) as excinfo:
            client.capabilities()
        assert excinfo.value.code == "rate_limited"
        assert len(session.calls) == 1
        assert sleeps == []

    def test_unlock_limit_is_never_retried(self):
        client, session = _client_with(
            [
                FakeResponse(
                    429,
                    {"error": {"code": "unlock_limit", "message": "Daily unlock limit reached"}},
                    {"Retry-After": "5"},
                ),
                FakeResponse(payload={"ok": True}),
            ]
        )
        with pytest.raises(AbookLinkUnlockLimitError):
            client.unlock_book("1")
        assert len(session.calls) == 1


class TestCancellation:
    def test_cancelled_flag_stops_before_any_request(self):
        from threading import Event

        flag = Event()
        flag.set()
        client = AbookLinkClient("abook_test_key", cancel_flag=flag)
        session = FakeSession([])
        client._session = session
        with pytest.raises(AbookLinkApiError) as excinfo:
            client.capabilities()
        assert excinfo.value.code == "cancelled"
        assert session.calls == []

    def test_cancelled_flag_interrupts_rate_limit_wait(self):
        from threading import Event, Timer

        flag = Event()
        client = AbookLinkClient("abook_test_key", cancel_flag=flag)
        client._session = FakeSession(
            [
                FakeResponse(
                    429,
                    {"error": {"code": "rate_limited", "message": "Slow down"}},
                    {"Retry-After": "30"},
                )
            ]
        )
        Timer(0.05, flag.set).start()
        with pytest.raises(AbookLinkApiError) as excinfo:
            client.capabilities()
        assert excinfo.value.code == "cancelled"
