"""Tests for the optional NZBGet User-Agent setting (issue #906)."""

from unittest.mock import MagicMock, patch

import pytest

from shelfmark.download.clients.nzbget import NZBGetClient
from shelfmark.download.clients.settings import _test_nzbget_connection


def _client(monkeypatch, user_agent):
    values = {
        "NZBGET_URL": "http://localhost:6789",
        "NZBGET_USERNAME": "nzbget",
        "NZBGET_PASSWORD": "password",
        "NZBGET_USER_AGENT": user_agent,
    }
    monkeypatch.setattr(
        "shelfmark.download.clients.nzbget.config.get",
        lambda key, default="": values.get(key, default),
    )
    return NZBGetClient()


def test_custom_user_agent_sent_with_rpc(monkeypatch):
    client = _client(monkeypatch, "  MyAllowedClient/1.0  ")
    response = MagicMock()
    response.json.return_value = {"result": {"Version": "1.0"}}
    with patch("shelfmark.download.clients.nzbget.get_session") as session:
        session.return_value.post.return_value = response
        client._rpc_call("status")
        headers = session.return_value.post.call_args.kwargs["headers"]
        assert headers["User-Agent"] == "MyAllowedClient/1.0"
        assert headers["Content-Type"] == "application/json"


def test_custom_user_agent_sent_with_nzb_fetch(monkeypatch):
    client = _client(monkeypatch, "MyAllowedClient/1.0")
    response = MagicMock()
    response.content = b"NZB"
    with patch("shelfmark.download.clients.nzbget.get_session") as session:
        session.return_value.get.return_value = response
        with patch.object(client, "_rpc_call", return_value=42):
            assert client.add_download("https://example.org/book.nzb", "book") == "42"
        assert session.return_value.get.call_args.kwargs["headers"] == {
            "User-Agent": "MyAllowedClient/1.0"
        }


@pytest.mark.parametrize("empty_user_agent", ["", " \t ", "\r\n", " \x00\n ", "🚀\u2013"])
def test_default_user_agent_is_not_overridden(monkeypatch, empty_user_agent):
    client = _client(monkeypatch, empty_user_agent)
    response = MagicMock()
    response.json.return_value = {"result": True}
    with patch("shelfmark.download.clients.nzbget.get_session") as session:
        session.return_value.post.return_value = response
        client._rpc_call("status")
        assert "User-Agent" not in session.return_value.post.call_args.kwargs["headers"]


@pytest.mark.parametrize(
    "raw_user_agent",
    [
        "  MyAllowed\r\nClient/1.0  ",
        "MyAllowed\x00Client/1.0\x7f",
        "MyAllowed\u2013Client/1.0🚀",
    ],
)
def test_control_and_non_latin1_characters_are_stripped_from_user_agent(
    monkeypatch, raw_user_agent
):
    client = _client(monkeypatch, raw_user_agent)
    response = MagicMock()
    response.content = b"NZB"
    with patch("shelfmark.download.clients.nzbget.get_session") as session:
        session.return_value.get.return_value = response
        with patch.object(client, "_rpc_call", return_value=42):
            assert client.add_download("https://example.org/book.nzb", "book") == "42"
        assert session.return_value.get.call_args.kwargs["headers"] == {
            "User-Agent": "MyAllowedClient/1.0"
        }


@pytest.mark.parametrize(
    ("form_values", "expected_headers"),
    [
        ({}, {"User-Agent": "SavedClient/1.0"}),
        ({"NZBGET_USER_AGENT": "  FormClient/2.0  "}, {"User-Agent": "FormClient/2.0"}),
        ({"NZBGET_USER_AGENT": "  Form\r\nClient/2.0  "}, {"User-Agent": "FormClient/2.0"}),
        ({"NZBGET_USER_AGENT": "  Form\u2013Client/2.0🚀  "}, {"User-Agent": "FormClient/2.0"}),
        ({"NZBGET_USER_AGENT": ""}, None),
        ({"NZBGET_USER_AGENT": "  "}, None),
        ({"NZBGET_USER_AGENT": "\r\n\t"}, None),
        ({"NZBGET_USER_AGENT": "🚀\u2013"}, None),
    ],
)
def test_connection_uses_effective_user_agent(monkeypatch, form_values, expected_headers):
    _client(monkeypatch, "  SavedClient/1.0  ")
    response = MagicMock()
    response.json.return_value = {"result": {"Version": "1.0"}}
    with patch("shelfmark.download.clients.settings.get_session") as session:
        session.return_value.post.return_value = response
        assert _test_nzbget_connection(form_values) == {
            "success": True,
            "message": "Connected to NZBGet 1.0",
        }
        assert session.return_value.post.call_args.kwargs["headers"] == expected_headers
