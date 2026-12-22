"""Tests for adding source-built NZB content (usenet download clients)."""

from __future__ import annotations

import base64
import json
from threading import Event

import pytest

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
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return FakeResponse(self.payload)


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
    def _client(monkeypatch, payload=None):
        from shelfmark.download.clients import sabnzbd

        values = {
            "SABNZBD_URL": "http://localhost:8080",
            "SABNZBD_API_KEY": "abc123",
            "SABNZBD_CATEGORY": "books",
        }
        monkeypatch.setattr(
            sabnzbd.config, "get", lambda key, default=None, **_kw: values.get(key, default)
        )
        session = RecordingSession(payload or {"status": True, "nzo_ids": ["nzo-1"]})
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
        assert call["params"]["password"] == "archivepw"
        filename, content, content_type = call["files"]["name"]
        assert filename == "Andy Weir - Project Hail Mary.nzb"
        assert content == b"<nzb><file/></nzb>"
        assert content_type == "application/x-nzb"

    def test_password_omitted_when_absent(self, monkeypatch):
        client, session = self._client(monkeypatch)
        client.add_nzb_content(b"<nzb/>", "Book")
        assert "password" not in session.calls[0]["params"]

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
        assert params[9] == [{"*Unpack:Password": "archivepw"}]

    def test_no_password_leaves_pp_parameters_empty(self, monkeypatch):
        client, session = self._client(monkeypatch)
        client.add_nzb_content(b"<nzb/>", "Book Name")
        params = json.loads(session.calls[0]["data"])["params"]
        assert params[9] == []


class _FakeUsenetClient:
    name = "fakeusenet"
    protocol = "usenet"
    handoff_only = False

    def __init__(self):
        self.added = None
        self.find_existing_calls = 0

    def find_existing(self, url, category=None):
        self.find_existing_calls += 1
        return None

    def add_nzb_content(self, nzb_content, name, category=None, *, password=None):
        self.added = {
            "content": nzb_content,
            "name": name,
            "category": category,
            "password": password,
        }
        return "job-42"


class _Handler(ExternalClientHandler):
    def __init__(self, request, client):
        super().__init__()
        self._request = request
        self._client = client

    def _resolve_download(self, task, status_callback):
        return self._request

    def _get_client(self, protocol):
        return self._client

    def _list_configured_clients(self):
        return ["usenet"]

    def _poll_and_complete(self, **kwargs):
        assert kwargs["download_id"] == "job-42"
        assert kwargs["added_by_shelfmark"] is True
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
