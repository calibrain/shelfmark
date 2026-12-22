"""Unit tests for the abook.link download handler."""

from __future__ import annotations

import pytest

from shelfmark.core.models import DownloadTask
from shelfmark.release_sources.abooklink import handler as handler_module
from shelfmark.release_sources.abooklink import nntp
from shelfmark.release_sources.abooklink.api import (
    AbookLinkApiError,
    AbookLinkUnlockLimitError,
)
from shelfmark.release_sources.abooklink.handler import (
    AbookLinkHandler,
    _coerce_port,
    _extract_abook_id,
)


class StatusRecorder:
    def __init__(self):
        self.updates: list[tuple[str, str | None]] = []

    def __call__(self, status: str, message: str | None):
        self.updates.append((status, message))

    @property
    def last(self) -> tuple[str, str | None]:
        return self.updates[-1] if self.updates else ("", None)

    @property
    def messages(self) -> list[str]:
        return [message or "" for _status, message in self.updates]


class FakeAbookClient:
    """Stands in for AbookLinkClient; per-test results set on the class."""

    book_result: dict = {}
    book_error: Exception | None = None
    unlock_result: dict = {}
    unlock_error: Exception | None = None
    book_calls: list[str] = []
    unlock_calls: list[str] = []

    def __init__(self, api_key):
        self.api_key = api_key

    def get_book(self, book_id):
        FakeAbookClient.book_calls.append(book_id)
        if FakeAbookClient.book_error is not None:
            raise FakeAbookClient.book_error
        return FakeAbookClient.book_result

    def unlock_book(self, book_id):
        FakeAbookClient.unlock_calls.append(book_id)
        if FakeAbookClient.unlock_error is not None:
            raise FakeAbookClient.unlock_error
        return FakeAbookClient.unlock_result


CONFIG_VALUES = {
    "ABOOKLINK_API_KEY": "abook_test_key",
    "ABOOKLINK_NNTP_HOST": "news.example.net",
    "ABOOKLINK_NNTP_PORT": 563,
    "ABOOKLINK_NNTP_SSL": True,
    "ABOOKLINK_NNTP_USER": "user",
    "ABOOKLINK_NNTP_PASS": "pw",
    "ABOOKLINK_NEWSGROUP": "alt.binaries.mp3.abooks",
}


@pytest.fixture
def env(monkeypatch):
    """Wire up fake config, API client and NNTP calls; yields a state dict."""
    state = {"config": dict(CONFIG_VALUES), "find_calls": [], "find_result": [], "find_error": None}

    FakeAbookClient.book_result = {"id": "61472", "createdAt": "2021-05-04T08:49:01+00:00"}
    FakeAbookClient.book_error = None
    FakeAbookClient.unlock_result = {
        "searchString": "abook.link - token123",
        "password": "archivepw",
    }
    FakeAbookClient.unlock_error = None
    FakeAbookClient.book_calls = []
    FakeAbookClient.unlock_calls = []

    monkeypatch.setattr(handler_module, "AbookLinkClient", FakeAbookClient)
    monkeypatch.setattr(
        handler_module.config,
        "get",
        lambda key, default=None, **_kw: state["config"].get(key, default),
    )

    def fake_find_release(**kwargs):
        state["find_calls"].append(kwargs)
        if state["find_error"] is not None:
            raise state["find_error"]
        return state["find_result"]

    monkeypatch.setattr(handler_module.nntp, "find_release", fake_find_release)
    monkeypatch.setattr(
        handler_module.nntp, "build_nzb", lambda results, group: b"<nzb><file/></nzb>"
    )
    return state


def _task(**kwargs) -> DownloadTask:
    defaults = {
        "task_id": "61472",
        "source": "abooklink",
        "title": "Andy Weir - Project Hail Mary (2021)",
        "content_type": "audiobook",
    }
    defaults.update(kwargs)
    return DownloadTask(**defaults)


class TestResolveDownload:
    def test_success_builds_nzb_request(self, env):
        env["find_result"] = [{"segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}]}]
        recorder = StatusRecorder()

        request = AbookLinkHandler()._resolve_download(_task(), recorder)

        assert request is not None
        assert request.protocol == "usenet"
        assert request.url == ""
        assert request.release_name == "Andy Weir - Project Hail Mary (2021)"
        assert request.nzb_content == b"<nzb><file/></nzb>"
        assert request.archive_password == "archivepw"

        call = env["find_calls"][0]
        assert call["host"] == "news.example.net"
        assert call["port"] == 563
        assert call["use_ssl"] is True
        assert call["username"] == "user"
        assert call["password"] == "pw"
        assert call["group"] == "alt.binaries.mp3.abooks"
        assert call["search_string"] == "abook.link - token123"
        assert call["created_at"].isoformat() == "2021-05-04T08:49:01+00:00"

        statuses = [status for status, _message in recorder.updates]
        assert statuses == ["resolving"] * len(statuses)
        assert "Searching Usenet headers" in recorder.messages
        assert not any(status == "error" for status, _ in recorder.updates)

    def test_unlock_limit_reports_retry_time(self, env):
        FakeAbookClient.unlock_error = AbookLinkUnlockLimitError(
            "Daily unlock limit reached", status=429, code="unlock_limit", retry_after=120
        )
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        status, message = recorder.last
        assert status == "error"
        assert "daily unlock limit reached" in (message or "")
        assert "retry after" in (message or "")

    def test_unlock_limit_without_retry_after(self, env):
        FakeAbookClient.unlock_error = AbookLinkUnlockLimitError(
            "Daily unlock limit reached", status=429, code="unlock_limit"
        )
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert "rolling 24h window" in (recorder.last[1] or "")

    def test_unlock_failure_reports_error(self, env):
        FakeAbookClient.unlock_error = AbookLinkApiError("unlock exploded", status=500)
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "abook.link unlock failed" in (recorder.last[1] or "")

    def test_lookup_failure_reports_error(self, env):
        FakeAbookClient.book_error = AbookLinkApiError("nope", status=404)
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "abook.link lookup failed" in (recorder.last[1] or "")

    def test_missing_post_date_reports_error(self, env):
        FakeAbookClient.book_result = {"id": "61472"}
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "post date" in (recorder.last[1] or "")

    def test_missing_search_string_reports_error(self, env):
        FakeAbookClient.unlock_result = {"password": "archivepw"}
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "search string" in (recorder.last[1] or "")

    def test_no_usenet_headers_reports_error(self, env):
        env["find_result"] = []
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "No matching Usenet headers" in (recorder.last[1] or "")

    def test_nntp_error_reports_error(self, env):
        env["find_error"] = nntp.NntpError("auth failed")
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "Usenet header search failed" in (recorder.last[1] or "")

    def test_missing_nntp_host_reports_error(self, env):
        env["config"]["ABOOKLINK_NNTP_HOST"] = ""
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "NNTP server is not configured" in (recorder.last[1] or "")

    def test_missing_api_key_reports_error(self, env):
        env["config"]["ABOOKLINK_API_KEY"] = ""
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last == ("error", "abook.link API key is not configured")

    def test_missing_id_reports_error(self, env):
        recorder = StatusRecorder()
        task = _task(task_id="not-an-id", source_url=None)
        assert AbookLinkHandler()._resolve_download(task, recorder) is None
        assert recorder.last == ("error", "Missing abook.link release id")

    def test_id_can_come_from_source_url(self, env):
        env["find_result"] = [{"segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}]}]
        recorder = StatusRecorder()
        task = _task(
            task_id="whatever",
            source_url="https://abook.link/d/777-some-book",
        )
        request = AbookLinkHandler()._resolve_download(task, recorder)
        assert request is not None
        assert FakeAbookClient.book_calls == ["777"]

    def test_password_absent_sets_none(self, env):
        env["find_result"] = [{"segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}]}]
        FakeAbookClient.unlock_result = {"searchString": "token123"}
        request = AbookLinkHandler()._resolve_download(_task(), StatusRecorder())
        assert request is not None
        assert request.archive_password is None


class TestHelpers:
    def test_extract_abook_id(self):
        assert _extract_abook_id("61472") == "61472"
        assert _extract_abook_id("https://abook.link/d/61472-some-slug") == "61472"
        assert _extract_abook_id("") == ""
        assert _extract_abook_id("abc") == ""

    def test_coerce_port(self):
        assert _coerce_port(563) == 563
        assert _coerce_port("119") == 119
        assert _coerce_port("nope") == 563
        assert _coerce_port(0) == 563
        assert _coerce_port(70000) == 563
