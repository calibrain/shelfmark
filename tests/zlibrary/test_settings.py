"""Tests for the Z-Library Test Login action: which domains and account it uses."""

import types
from unittest.mock import patch

import pytest

from shelfmark.release_sources.zlibrary import settings as zlibrary_settings

_SAVED = {
    "ZLIB_SEARCH_DOMAINS": ["https://z-lib.example"],
    "ZLIB_EMAIL": "me@example.com",
    "ZLIB_PASSWORD": "saved-password",
    "ZLIB_SESSION_USER_ID": "7",
    "ZLIB_SESSION_KEY": "saved-key",
}


@pytest.fixture
def built():
    """Run the action against recorded clients and saved settings; return what it built."""
    clients: list[dict] = []

    class _RecordingClient:
        def __init__(self, domains, *, email, password, session_user_id, session_key):
            self.domains, self.email, self.password = domains, email, password
            self.session_user_id, self.session_key = session_user_id, session_key
            self.has_account = bool(email and password) or bool(session_user_id and session_key)
            clients.append(vars(self))

        def login(self):
            return None

        def profile(self):
            return types.SimpleNamespace(
                name="me", downloads_today=0, downloads_limit=10, limit_reached=False
            )

        def search(self, query, *, limit):
            return []

    with (
        patch("shelfmark.release_sources.zlibrary.api.ZLibraryClient", _RecordingClient),
        patch("shelfmark.core.config.config.get", side_effect=lambda k, d=None: _SAVED.get(k, d)),
    ):
        yield clients


def test_cleared_email_tests_the_saved_session(built):
    """Clearing Email is how the form switches to the browser session; the test must follow."""
    result = zlibrary_settings._test_zlibrary_connection({"ZLIB_EMAIL": ""})

    assert result["success"] is True
    (client,) = built
    assert client["email"] == ""
    assert (client["session_user_id"], client["session_key"]) == ("7", "saved-key")


def test_omitted_fields_fall_back_to_the_saved_values(built):
    zlibrary_settings._test_zlibrary_connection({})

    (client,) = built
    assert (client["email"], client["password"]) == ("me@example.com", "saved-password")
    assert client["domains"] == ["https://z-lib.example"]


def test_entered_password_is_sent_as_typed(built):
    """build_client sends the saved password untrimmed, so Test Login must too."""
    zlibrary_settings._test_zlibrary_connection(
        {"ZLIB_PASSWORD": " pass word ", "ZLIB_SESSION_KEY": " new-key "}
    )

    (client,) = built
    assert client["password"] == " pass word "
    assert client["session_key"] == "new-key"


@pytest.mark.parametrize(
    "domains",
    ["https://other.example, zlib.example", [None, "https://other.example", "zlib.example"]],
)
def test_entered_domains_are_tested(built, domains):
    zlibrary_settings._test_zlibrary_connection({"ZLIB_SEARCH_DOMAINS": domains})

    (client,) = built
    assert client["domains"] == ["https://other.example", "https://zlib.example"]
