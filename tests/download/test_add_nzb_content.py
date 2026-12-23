"""Tests for adding source-built NZB content (usenet download clients)."""

from __future__ import annotations

import base64
import json
from threading import Event

import pytest

import shelfmark.release_sources  # noqa: F401  # import before base_handler to avoid a circular import
from shelfmark.core.models import DownloadTask
from shelfmark.download.clients import DownloadClient
from shelfmark.download.clients.base_handler import DownloadRequest, ExternalClientHandler


class FakeResponse:
    def __init__(self, payload=None, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class RecordingSession:
    def __init__(self, payload, *, status_code=200, error=None):
        self.payload = payload
        self.status_code = status_code
        self.error = error
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if self.error is not None:
            raise self.error
        return FakeResponse(self.payload, self.status_code)


class TestBaseClientDefault:
    def test_default_add_nzb_content_raises_not_implemented(self):
        class DummyClient(DownloadClient):
            protocol = "torrent"
            name = "dummy"

            @staticmethod
            def is_configured():
                return True

            def test_connection(self):
                return True, "ok"

            def add_download(self, url, name, category=None, expected_hash=None, **kwargs):
                return "id"

            def get_status(self, download_id):
                raise NotImplementedError

            def remove(self, download_id, *, delete_files=False):
                return True

            def get_download_path(self, download_id):
                return None

        with pytest.raises(NotImplementedError, match="dummy does not accept NZB content"):
            DummyClient().add_nzb_content(b"<nzb/>", "Book")


class TestSabnzbdAddNzbContent:
    @staticmethod
    def _client(monkeypatch, payload=None, *, status_code=200, error=None):
        from shelfmark.download.clients import sabnzbd

        values = {
            "SABNZBD_URL": "http://localhost:8080",
            "SABNZBD_API_KEY": "abc123",
            "SABNZBD_CATEGORY": "books",
        }
        monkeypatch.setattr(
            sabnzbd.config, "get", lambda key, default=None, **_kw: values.get(key, default)
        )
        session = RecordingSession(
            payload or {"status": True, "nzo_ids": ["nzo-1"]},
            status_code=status_code,
            error=error,
        )
        monkeypatch.setattr(sabnzbd, "get_session", lambda: session)
        return sabnzbd.SABnzbdClient(), session

    def test_posts_addfile_with_password(self, monkeypatch):
        client, session = self._client(monkeypatch)
        nzo_id = client.add_nzb_content(
            b"<nzb><file/></nzb>", "Andy Weir - Project Hail Mary", password="archivepw"
        )
        assert nzo_id == "nzo-1"
        call = session.calls[0]
        assert call["url"] == "http://localhost:8080/api"
        assert call["params"]["mode"] == "addfile"
        assert call["params"]["cat"] == "books"
        assert call["params"]["nzbname"] == "Andy Weir - Project Hail Mary"
        # The archive password travels in the multipart body, never the URL/query string.
        assert "password" not in call["params"]
        assert call["data"] == {"password": "archivepw"}
        assert "archivepw" not in call["url"]
        filename, content, content_type = call["files"]["name"]
        assert filename == "Andy Weir - Project Hail Mary.nzb"
        assert content == b"<nzb><file/></nzb>"
        assert content_type == "application/x-nzb"

    def test_password_omitted_when_absent(self, monkeypatch):
        client, session = self._client(monkeypatch)
        client.add_nzb_content(b"<nzb/>", "Book")
        assert "password" not in session.calls[0]["params"]
        assert "password" not in session.calls[0].get("data", {})

    def test_explicit_category_overrides_default(self, monkeypatch):
        client, session = self._client(monkeypatch)
        client.add_nzb_content(b"<nzb/>", "Book", category="audiobooks")
        assert session.calls[0]["params"]["cat"] == "audiobooks"

    def test_filename_is_sanitized(self, monkeypatch):
        client, session = self._client(monkeypatch)
        client.add_nzb_content(b"<nzb/>", 'AC/DC: "Live"')
        filename = session.calls[0]["files"]["name"][0]
        assert filename.endswith(".nzb")
        assert "/" not in filename
        assert ":" not in filename

    def test_http_error_does_not_leak_secrets(self, monkeypatch):
        client, _session = self._client(monkeypatch, status_code=500)
        with pytest.raises(RuntimeError) as excinfo:
            client.add_nzb_content(b"<nzb/>", "Book", password="SECRET_ARCHIVE_PW")
        message = str(excinfo.value)
        assert "HTTP 500" in message
        assert "abc123" not in message
        assert "SECRET_ARCHIVE_PW" not in message

    def test_connection_error_does_not_leak_secrets(self, monkeypatch):
        import requests

        error = requests.ConnectionError(
            "Max retries exceeded with url: http://localhost:8080/api"
            "?apikey=abc123&mode=addfile&password=SECRET_ARCHIVE_PW"
        )
        client, _session = self._client(monkeypatch, error=error)
        with pytest.raises(RuntimeError) as excinfo:
            client.add_nzb_content(b"<nzb/>", "Book", password="SECRET_ARCHIVE_PW")
        message = str(excinfo.value)
        assert message == "SABnzbd upload failed: ConnectionError"
        assert "abc123" not in message
        assert "SECRET_ARCHIVE_PW" not in message
        # The secret-bearing request error must not survive as a chained traceback.
        assert excinfo.value.__cause__ is None
        assert excinfo.value.__suppress_context__ is True

    def test_error_payload_raises(self, monkeypatch):
        client, _session = self._client(monkeypatch, payload={"status": False, "error": "bad nzb"})
        with pytest.raises(RuntimeError, match="SABnzbd error: bad nzb"):
            client.add_nzb_content(b"<nzb/>", "Book")


class TestNzbgetAddNzbContent:
    @staticmethod
    def _client(monkeypatch, result=42):
        from shelfmark.download.clients import nzbget

        values = {
            "NZBGET_URL": "http://localhost:6789",
            "NZBGET_USERNAME": "nzbget",
            "NZBGET_PASSWORD": "secret",
            "NZBGET_CATEGORY": "Books",
        }
        monkeypatch.setattr(
            nzbget.config, "get", lambda key, default=None, **_kw: values.get(key, default)
        )
        session = RecordingSession({"jsonrpc": "2.0", "id": 1, "result": result})
        monkeypatch.setattr(nzbget, "get_session", lambda: session)
        return nzbget.NZBGetClient(), session

    def test_append_with_password(self, monkeypatch):
        client, session = self._client(monkeypatch)
        nzb_id = client.add_nzb_content(b"<nzb><file/></nzb>", "Book Name", password="archivepw")
        assert nzb_id == "42"
        payload = json.loads(session.calls[0]["data"])
        assert payload["method"] == "append"
        params = payload["params"]
        assert params[0] == "Book Name.nzb"
        assert base64.b64decode(params[1]) == b"<nzb><file/></nzb>"
        assert params[2] == "Books"
        # NZBGet's PPParameters is a list of {Name, Value} structures.
        assert params[9] == [{"Name": "*Unpack:Password", "Value": "archivepw"}]

    def test_no_password_leaves_pp_parameters_empty(self, monkeypatch):
        client, session = self._client(monkeypatch)
        client.add_nzb_content(b"<nzb/>", "Book Name")
        params = json.loads(session.calls[0]["data"])["params"]
        assert params[9] == []


class _FakeUsenetClient:
    name = "fakeusenet"
    protocol = "usenet"
    handoff_only = False

    def __init__(self, *, add_error=None, on_add=None):
        self.added = None
        self.find_existing_calls = 0
        self.add_error = add_error
        self.add_download_error = None
        self.add_download_calls = []
        self.on_add = on_add
        self.get_download_path_calls = []
        self.removed = []

    def find_existing(self, url, category=None):
        self.find_existing_calls += 1
        return None

    def add_download(self, url, name, category=None, expected_hash=None, **kwargs):
        self.add_download_calls.append(url)
        if self.add_download_error is not None:
            raise self.add_download_error
        return "job-42"

    def get_download_path(self, download_id):
        self.get_download_path_calls.append(download_id)
        return None

    def remove(self, download_id, *, delete_files=False):
        self.removed.append((download_id, delete_files))
        return True

    def add_nzb_content(self, nzb_content, name, category=None, *, password=None):
        if self.on_add is not None:
            self.on_add()
        if self.add_error is not None:
            raise self.add_error
        self.added = {
            "content": nzb_content,
            "name": name,
            "category": category,
            "password": password,
        }
        return "job-42"


class _Handler(ExternalClientHandler):
    def __init__(self, request, client, *, on_resolve=None):
        super().__init__()
        self._request = request
        self._client = client
        self._on_resolve = on_resolve
        self.resolve_cancel_flag = "not called"

    def _resolve_download(self, task, status_callback, cancel_flag=None):
        self.resolve_cancel_flag = cancel_flag
        if self._on_resolve is not None:
            self._on_resolve(cancel_flag)
        return self._request

    def _get_client(self, protocol):
        return self._client

    def _list_configured_clients(self):
        return ["usenet"]

    def _poll_and_complete(self, **kwargs):
        assert kwargs["download_id"] == "job-42"
        assert kwargs["added_by_shelfmark"] is True
        return "/downloads/Book"


class _PollingHandler(_Handler):
    """Handler using the real polling loop; optionally hooks request refresh."""

    def __init__(self, request, client, *, on_refresh=None):
        super().__init__(request, client)
        self._on_refresh = on_refresh
        self.refresh_calls = 0

    def _poll_and_complete(self, **kwargs):
        return ExternalClientHandler._poll_and_complete(self, **kwargs)

    def _refresh_download_request_after_add_failure(self, *, task, request, error, status_callback):
        self.refresh_calls += 1
        if self._on_refresh is not None:
            self._on_refresh()
        return request


class _PollingUsenetClient(_FakeUsenetClient):
    """Fake client that marks its attempt replaced when polling starts."""

    def __init__(self, flag, **kwargs):
        super().__init__(**kwargs)
        self._flag = flag
        self.status_calls = 0

    def get_status(self, download_id):
        self.status_calls += 1
        self._flag.replaced = True
        self._flag.set()
        return object()


class _RaisingStatusUsenetClient(_FakeUsenetClient):
    """Fake client that marks its attempt replaced and then fails the status call."""

    def __init__(self, flag):
        super().__init__()
        self._flag = flag
        self.status_calls = 0

    def get_status(self, download_id):
        self.status_calls += 1
        self._flag.replaced = True
        self._flag.set()
        raise RuntimeError("poll failed")


class _CompletedThenReplacedClient(_FakeUsenetClient):
    """Fake client reporting the download complete on the first status poll."""

    def get_status(self, download_id):
        from types import SimpleNamespace

        from shelfmark.download.clients import DownloadState

        return SimpleNamespace(
            progress=100.0,
            state=DownloadState.COMPLETE,
            complete=True,
            message="",
            file_path=None,
        )


class _WaitReplacedHandler(_PollingHandler):
    """Handler that marks its attempt replaced while resolving the completed path."""

    def __init__(self, request, client, flag):
        super().__init__(request, client)
        self._wait_flag = flag
        self.wait_calls = 0

    def _wait_for_completed_path(self, **kwargs):
        self.wait_calls += 1
        self._wait_flag.replaced = True
        self._wait_flag.set()
        return None, "gone"


class _CompletedPathReplacedHandler(_PollingHandler):
    """Handler whose completed-path probe succeeds, but the attempt was replaced/cancelled."""

    def __init__(self, request, client, flag, *, replaced=True):
        super().__init__(request, client)
        self._wait_flag = flag
        self._replaced = replaced
        self.wait_calls = 0
        self.handle_calls = 0

    def _wait_for_completed_path(self, **kwargs):
        from pathlib import Path

        self.wait_calls += 1
        if self._replaced:
            self._wait_flag.replaced = True
        self._wait_flag.set()
        return Path("/downloads/Book"), None

    def _handle_completed_file(self, **kwargs):
        self.handle_calls += 1
        return "/downloads/Book"


class TestExternalHandlerNzbContent:
    def test_uses_add_nzb_content_and_skips_find_existing(self):
        client = _FakeUsenetClient()
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
            archive_password="pw",
        )
        handler = _Handler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )
        statuses: list[tuple[str, str | None]] = []

        result = handler.download(
            task, Event(), lambda _p: None, lambda s, m=None: statuses.append((s, m))
        )

        assert result == "/downloads/Book"
        assert client.added == {
            "content": b"<nzb/>",
            "name": "Book",
            "category": None,
            "password": "pw",
        }
        assert client.find_existing_calls == 0
        assert not any(status == "error" for status, _ in statuses)

    def test_cancel_flag_reaches_resolve_download(self):
        client = _FakeUsenetClient()
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _Handler(request, client)
        flag = Event()
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert handler.resolve_cancel_flag is flag

    def test_empty_nzb_content_is_rejected_before_client_call(self):
        client = _FakeUsenetClient()
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"",
        )
        handler = _Handler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )
        statuses: list[tuple[str, str | None]] = []

        result = handler.download(
            task, Event(), lambda _p: None, lambda s, m=None: statuses.append((s, m))
        )

        assert result is None
        assert client.added is None
        assert statuses[-1] == ("error", "Download request carried no NZB data")

    def test_nzb_content_requires_usenet_protocol(self):
        client = _FakeUsenetClient()
        request = DownloadRequest(
            url="",
            protocol="torrent",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _Handler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )
        statuses: list[tuple[str, str | None]] = []

        result = handler.download(
            task, Event(), lambda _p: None, lambda s, m=None: statuses.append((s, m))
        )

        assert result is None
        assert statuses[-1][0] == "error"
        assert "usenet" in (statuses[-1][1] or "")

    def test_add_failure_status_message_redacts_credentials(self):
        secret_error = RuntimeError(
            "boom calling http://sab:8080/api?apikey=SECRET_KEY&mode=addfile&password=SECRET_PW"
        )
        client = _FakeUsenetClient(add_error=secret_error)
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _Handler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )
        statuses: list[tuple[str, str | None]] = []

        result = handler.download(
            task, Event(), lambda _p: None, lambda s, m=None: statuses.append((s, m))
        )

        assert result is None
        status, message = statuses[-1]
        assert status == "error"
        assert message is not None
        assert "SECRET_KEY" not in message
        assert "SECRET_PW" not in message
        assert "***" in message

    def test_redact_credentials_helper(self):
        from shelfmark.download.clients.base_handler import redact_credentials

        text = "failed for http://host/api?apikey=abc&password=pw&mode=addfile"
        redacted = redact_credentials(text)
        assert "abc" not in redacted
        assert "pw" not in redacted
        assert redacted.startswith("failed for http://host/api?***")

    def test_plain_error_message_is_unchanged(self):
        from shelfmark.download.clients.base_handler import redact_credentials

        assert redact_credentials("Something went wrong") == "Something went wrong"

    def test_cancelled_while_resolving_does_not_submit(self):
        client = _FakeUsenetClient()
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        flag = Event()
        handler = _Handler(request, client, on_resolve=lambda _flag: flag.set())
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )
        statuses: list[tuple[str, str | None]] = []

        result = handler.download(
            task, flag, lambda _p: None, lambda s, m=None: statuses.append((s, m))
        )

        assert result is None
        assert client.added is None
        assert statuses[-1] == ("cancelled", "Cancelled")

    def test_replaced_after_adding_removes_orphaned_job(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()

        def mark_replaced():
            flag.replaced = True

        client = _FakeUsenetClient(on_add=mark_replaced)
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _Handler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert result is None
        assert client.removed == [("job-42", True)]
        assert client.get_download_path_calls == ["job-42"]

    def test_cancel_during_refresh_prevents_resubmit(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _PollingUsenetClient(flag)
        client.add_download_error = RuntimeError("hash detection failed")
        request = DownloadRequest(
            url="https://indexer.example/book.torrent",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
        )
        handler = _PollingHandler(request, client, on_refresh=flag.set)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )
        statuses: list[tuple[str, str | None]] = []

        result = handler.download(
            task, flag, lambda _p: None, lambda s, m=None: statuses.append((s, m))
        )

        assert result is None
        assert handler.refresh_calls == 1
        # The refresh path re-enters the submission loop; the cancel check must run again.
        assert client.add_download_calls == ["https://indexer.example/book.torrent"]
        assert statuses[-1] == ("cancelled", "Cancelled")
        assert client.removed == []

    def test_replaced_inline_job_during_polling_is_removed(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _PollingUsenetClient(flag)
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _PollingHandler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert result is None
        assert client.removed == [("job-42", True)]

    def test_replaced_url_job_during_polling_is_left_for_the_replacement(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _PollingUsenetClient(flag)
        request = DownloadRequest(
            url="https://indexer.example/book.nzb",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
        )
        handler = _PollingHandler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert result is None
        # URL jobs stay: the replacing attempt can adopt them through find_existing.
        assert client.removed == []
        assert client.add_download_calls == ["https://indexer.example/book.nzb"]

    def test_replaced_inline_job_on_polling_exception_is_removed(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _RaisingStatusUsenetClient(flag)
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _PollingHandler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert result is None
        assert client.status_calls == 1
        assert client.removed == [("job-42", True)]

    def test_replaced_url_job_on_polling_exception_is_left(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _RaisingStatusUsenetClient(flag)
        request = DownloadRequest(
            url="https://indexer.example/book.nzb",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
        )
        handler = _PollingHandler(request, client)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert result is None
        assert client.removed == []

    def test_replaced_inline_job_while_resolving_completed_path_is_removed(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _CompletedThenReplacedClient()
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _WaitReplacedHandler(request, client, flag)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert result is None
        # The test must exercise the completed-path cancellation site, not an error path.
        assert handler.wait_calls == 1
        assert client.removed == [("job-42", True)]

    def test_replaced_inline_job_during_completed_path_probe_is_removed(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _CompletedThenReplacedClient()
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _CompletedPathReplacedHandler(request, client, flag)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert result is None
        assert handler.wait_calls == 1
        # Returned before importing: the orchestrator would discard a replaced result.
        assert handler.handle_calls == 0
        assert client.removed == [("job-42", True)]

    def test_replaced_url_job_during_completed_path_probe_is_kept(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _CompletedThenReplacedClient()
        request = DownloadRequest(
            url="https://indexer.example/book.nzb",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
        )
        handler = _CompletedPathReplacedHandler(request, client, flag)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        # URL jobs keep the adoption path: the completed file is handled as before.
        assert result == "/downloads/Book"
        assert handler.handle_calls == 1
        assert client.removed == []

    def test_cancelled_inline_job_during_completed_path_probe_is_removed(self):
        from shelfmark.core.queue import AttemptFlag

        flag = AttemptFlag()
        client = _CompletedThenReplacedClient()
        request = DownloadRequest(
            url="",
            protocol="usenet",
            release_name="Book",
            expected_hash=None,
            nzb_content=b"<nzb/>",
        )
        handler = _CompletedPathReplacedHandler(request, client, flag, replaced=False)
        task = DownloadTask(
            task_id="t1", source="abooklink", title="Book", content_type="audiobook"
        )

        result = handler.download(task, flag, lambda _p: None, lambda _s, _m=None: None)

        assert result is None
        assert handler.wait_calls == 1
        assert handler.handle_calls == 0
        assert client.removed == [("job-42", True)]
