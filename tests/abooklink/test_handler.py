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
    cancel_flags: list[object] = []

    def __init__(self, api_key, *, cancel_flag=None):
        self.api_key = api_key
        self.cancel_flag = cancel_flag
        FakeAbookClient.cancel_flags.append(cancel_flag)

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
    state = {
        "config": dict(CONFIG_VALUES),
        "find_calls": [],
        "find_result": [],
        "find_incomplete": 0,
        "find_error": None,
    }

    FakeAbookClient.book_result = {"id": "61472", "createdAt": "2021-05-04T08:49:01+00:00"}
    FakeAbookClient.book_error = None
    FakeAbookClient.unlock_result = {
        "searchString": "abook.link - token123",
        "password": "archivepw",
    }
    FakeAbookClient.unlock_error = None
    FakeAbookClient.book_calls = []
    FakeAbookClient.unlock_calls = []
    FakeAbookClient.cancel_flags = []

    monkeypatch.setattr(handler_module, "AbookLinkClient", FakeAbookClient)
    monkeypatch.setattr(handler_module, "get_client", lambda _protocol: object())
    monkeypatch.setattr(
        handler_module.config,
        "get_all",
        lambda: dict(state["config"]),
    )
    monkeypatch.setattr(
        handler_module.config,
        "get",
        lambda key, default=None, **_kw: state["config"].get(key, default),
    )

    def fake_find_release(**kwargs):
        state["find_calls"].append(kwargs)
        if state["find_error"] is not None:
            raise state["find_error"]
        return nntp.ReleaseSearch(files=state["find_result"], incomplete=state["find_incomplete"])

    monkeypatch.setattr(handler_module.nntp, "find_release", fake_find_release)
    monkeypatch.setattr(
        handler_module.nntp, "build_nzb", lambda results, group: b"<nzb><file/></nzb>"
    )
    return state


def _headers_result():
    return [{"expected_parts": 1, "segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}]}]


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
    def test_partial_release_warns_before_submitting(self, env):
        env["find_result"] = [{"segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}]}]
        env["find_incomplete"] = 2
        recorder = StatusRecorder()
        task = _task()

        request = AbookLinkHandler()._resolve_download(task, recorder)

        assert request is not None
        assert "2 matching Usenet file group(s) were incomplete" in (
            request.completion_notice or ""
        )
        assert task.completion_notice is None
        assert any(
            status == "resolving"
            and "2 matching Usenet file group(s) were incomplete" in (msg or "")
            for status, msg in recorder.updates
        )

    def test_handler_does_not_mutate_task_completion_notice(self, env):
        env["find_result"] = [{"segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}]}]
        task = _task()
        task.completion_notice = "old warning"
        recorder = StatusRecorder()

        request = AbookLinkHandler()._resolve_download(task, recorder)

        assert request is not None
        assert request.completion_notice is None
        assert task.completion_notice == "old warning"

    def test_success_builds_nzb_request(self, env):
        env["find_result"] = [{"segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}]}]
        recorder = StatusRecorder()

        request = AbookLinkHandler()._resolve_download(_task(), recorder)

        assert request is not None
        assert request.protocol == "usenet"
        assert request.url == ""
        assert request.release_name == "Andy Weir - Project Hail Mary (2021) [61472]"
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
        assert FakeAbookClient.unlock_calls == []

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
        assert "No complete Usenet headers" in (recorder.last[1] or "")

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
        # Prerequisites are validated before the unlock: no thank is spent.
        assert FakeAbookClient.unlock_calls == []

    def test_missing_usenet_client_reports_error_without_unlocking(self, env, monkeypatch):
        monkeypatch.setattr(handler_module, "get_client", lambda _protocol: None)
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "No usenet download client" in (recorder.last[1] or "")
        assert FakeAbookClient.book_calls == []
        assert FakeAbookClient.unlock_calls == []

    def test_invalid_newsgroup_reports_error_without_unlocking(self, env):
        env["config"]["ABOOKLINK_NEWSGROUP"] = "alt.binaries.mp3.abooks other"
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "Invalid newsgroup name" in (recorder.last[1] or "")
        assert FakeAbookClient.unlock_calls == []

    def test_credential_line_break_reports_error_without_unlocking(self, env):
        env["config"]["ABOOKLINK_NNTP_PASS"] = "pw\r\nQUIT"
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "line break" in (recorder.last[1] or "")
        assert FakeAbookClient.unlock_calls == []

    def test_cancelled_during_nzb_build_reports_cancelled(self, env, monkeypatch):
        from threading import Event

        env["find_result"] = _headers_result()
        flag = Event()

        def build_and_cancel(_results, _group):
            flag.set()
            return b"<nzb><file/></nzb>"

        monkeypatch.setattr(handler_module.nntp, "build_nzb", build_and_cancel)
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder, cancel_flag=flag) is None
        assert recorder.last == ("cancelled", "Cancelled")

    def test_pre_cancelled_task_does_not_unlock(self, env):
        from threading import Event

        flag = Event()
        flag.set()
        recorder = StatusRecorder()
        handler = AbookLinkHandler()

        assert handler._resolve_download(_task(), recorder, cancel_flag=flag) is None
        assert recorder.last == ("cancelled", "Cancelled")
        assert FakeAbookClient.book_calls == []
        assert FakeAbookClient.unlock_calls == []

    def test_cancel_flag_is_handed_to_the_api_client(self, env):
        from threading import Event

        env["find_result"] = _headers_result()
        flag = Event()
        request = AbookLinkHandler()._resolve_download(_task(), StatusRecorder(), cancel_flag=flag)
        assert request is not None
        assert FakeAbookClient.cancel_flags == [flag]

    def test_cancelled_during_lookup_reports_cancelled(self, env):
        FakeAbookClient.book_error = AbookLinkApiError("Cancelled", code="cancelled")
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last == ("cancelled", "Cancelled")
        assert FakeAbookClient.unlock_calls == []

    def test_cancelled_during_unlock_reports_cancelled(self, env):
        FakeAbookClient.unlock_error = AbookLinkApiError("Cancelled", code="cancelled")
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last == ("cancelled", "Cancelled")

    def test_cancelled_during_header_search_reports_cancelled(self, env):
        FakeAbookClient.unlock_error = None
        env["find_result"] = _headers_result()
        env["find_error"] = nntp.NntpCancelledError("cancelled")
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last == ("cancelled", "Cancelled")

    def test_cancel_check_reflects_the_flag(self, env):
        from threading import Event

        env["find_result"] = _headers_result()
        flag = Event()
        request = AbookLinkHandler()._resolve_download(_task(), StatusRecorder(), cancel_flag=flag)
        assert request is not None
        cancel_check = env["find_calls"][0]["cancel_check"]
        assert cancel_check() is False
        flag.set()
        assert cancel_check() is True

    def test_nzb_build_failure_reports_error(self, env, monkeypatch):
        env["find_result"] = _headers_result()

        def broken_build(_results, _group):
            msg = "No complete Usenet segments available to build an NZB"
            raise nntp.NntpError(msg)

        monkeypatch.setattr(handler_module.nntp, "build_nzb", broken_build)
        recorder = StatusRecorder()

        assert AbookLinkHandler()._resolve_download(_task(), recorder) is None
        assert recorder.last[0] == "error"
        assert "Could not build the NZB" in (recorder.last[1] or "")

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
        assert _coerce_port(443.0) == 443
        assert _coerce_port("443.0") == 443
        assert _coerce_port(443.5) == 563
        assert _coerce_port("nope") == 563
        assert _coerce_port(0) == 563
        assert _coerce_port(70000) == 563
