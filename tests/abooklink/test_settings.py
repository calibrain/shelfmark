"""Tests for abook.link settings and the connection test button."""

from __future__ import annotations

import pytest

from shelfmark.core.config import config as core_config
from shelfmark.core.settings_registry import ActionButton, PasswordField
from shelfmark.release_sources.abooklink import api as api_module
from shelfmark.release_sources.abooklink.settings import (
    _test_abooklink_connection,
    abooklink_config_settings,
)


def test_settings_fields_present():
    fields = abooklink_config_settings()
    keys = [getattr(field, "key", None) for field in fields]
    assert keys == [
        "abooklink_heading",
        "ABOOKLINK_ENABLED",
        "ABOOKLINK_API_KEY",
        "test_abooklink",
        "ABOOKLINK_SEARCH_LIMIT",
        "abooklink_nntp_heading",
        "ABOOKLINK_NNTP_HOST",
        "ABOOKLINK_NNTP_PORT",
        "ABOOKLINK_NNTP_SSL",
        "ABOOKLINK_NNTP_USER",
        "ABOOKLINK_NNTP_PASS",
        "ABOOKLINK_NEWSGROUP",
    ]

    api_key_field = next(f for f in fields if getattr(f, "key", None) == "ABOOKLINK_API_KEY")
    assert isinstance(api_key_field, PasswordField)

    ssl_field = next(f for f in fields if getattr(f, "key", None) == "ABOOKLINK_NNTP_SSL")
    assert "cleartext" in ssl_field.description.lower()

    test_button = next(f for f in fields if getattr(f, "key", None) == "test_abooklink")
    assert isinstance(test_button, ActionButton)
    assert test_button.callback is _test_abooklink_connection


class _FakeClient:
    capabilities_result: dict = {}
    capabilities_error: Exception | None = None
    keys_seen: list[str] = []

    def __init__(self, api_key):
        self.api_key = api_key
        _FakeClient.keys_seen.append(api_key)

    def capabilities(self):
        if _FakeClient.capabilities_error is not None:
            raise _FakeClient.capabilities_error
        return _FakeClient.capabilities_result


@pytest.fixture(autouse=True)
def _no_saved_key(monkeypatch):
    """By default no API key is saved in Shelfmark's config."""
    monkeypatch.setattr(core_config, "get", lambda _key, default=None, **_kw: default)


def _install(monkeypatch, *, result=None, error=None):
    _FakeClient.capabilities_result = result or {}
    _FakeClient.capabilities_error = error
    _FakeClient.keys_seen = []
    monkeypatch.setattr(api_module, "AbookLinkClient", _FakeClient)


def test_connection_success_reports_scopes(monkeypatch):
    _install(
        monkeypatch,
        result={
            "accountId": "1499",
            "scopes": ["catalogue:read", "releases:unlock"],
            "boards": [],
        },
    )
    result = _test_abooklink_connection({"ABOOKLINK_API_KEY": "abook_live"})
    assert result["success"] is True
    assert result["message"] == "Connected to abook.link"
    assert result["details"][0] == "Scopes: catalogue:read, releases:unlock"
    assert _FakeClient.keys_seen == ["abook_live"]


def test_connection_lookup_only_key_warns(monkeypatch):
    _install(monkeypatch, result={"scopes": ["catalogue:read"]})
    result = _test_abooklink_connection({"ABOOKLINK_API_KEY": "abook_live"})
    assert result["success"] is False
    assert "Look up and unlock" in result["message"]


def test_connection_rejected_key(monkeypatch):
    from shelfmark.release_sources.abooklink.api import AbookLinkApiError

    _install(monkeypatch, error=AbookLinkApiError("key invalid", status=401, code="invalid_key"))
    result = _test_abooklink_connection({"ABOOKLINK_API_KEY": "abook_bad"})
    assert result == {
        "success": False,
        "message": "abook.link rejected the key: key invalid",
    }


def test_connection_requires_api_key(monkeypatch):
    _install(monkeypatch)
    assert _test_abooklink_connection({}) == {"success": False, "message": "API key is required"}


def test_connection_falls_back_to_saved_key(monkeypatch):
    _install(monkeypatch, result={"scopes": ["catalogue:read", "releases:unlock"]})
    monkeypatch.setattr(
        core_config,
        "get",
        lambda key, default=None, **_kw: "abook_saved" if key == "ABOOKLINK_API_KEY" else default,
    )
    result = _test_abooklink_connection({})
    assert result["success"] is True
    assert _FakeClient.keys_seen == ["abook_saved"]


def test_connection_server_error_is_not_reported_as_bad_key(monkeypatch):
    from shelfmark.release_sources.abooklink.api import AbookLinkApiError

    _install(monkeypatch, error=AbookLinkApiError("backend down", status=500))
    result = _test_abooklink_connection({"ABOOKLINK_API_KEY": "abook_live"})
    assert result["success"] is False
    assert result["message"].startswith("Could not reach abook.link")
    assert "rejected the key" not in result["message"]


def test_connection_without_scopes_warns(monkeypatch):
    _install(monkeypatch, result={})
    result = _test_abooklink_connection({"ABOOKLINK_API_KEY": "abook_live"})
    assert result["success"] is True
    assert "scopes not reported" in result["message"]
    assert result["details"] == ["Scopes: not reported"]
