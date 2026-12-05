"""Tests for the optional NZBGet User-Agent setting (issue #906)."""
from unittest.mock import MagicMock, patch

from shelfmark.download.clients.nzbget import NZBGetClient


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
    client = _client(monkeypatch, "MyAllowedClient/1.0")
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


def test_default_user_agent_is_not_overridden(monkeypatch):
    client = _client(monkeypatch, "")
    response = MagicMock()
    response.json.return_value = {"result": True}
    with patch("shelfmark.download.clients.nzbget.get_session") as session:
        session.return_value.post.return_value = response
        client._rpc_call("status")
        assert "User-Agent" not in session.return_value.post.call_args.kwargs["headers"]
