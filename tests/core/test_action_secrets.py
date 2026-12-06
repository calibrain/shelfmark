"""Test actions reuse a stored secret only for the address that secret was saved with."""

import base64
import inspect
import sys
import types
import xmlrpc.client
from importlib import import_module
from urllib.parse import urlsplit

import pytest

from shelfmark.core.settings_registry import (
    ActionButton,
    PasswordField,
    execute_action,
    get_all_settings_tabs,
    iter_value_fields,
)

_SETTINGS_MODULES = (
    "shelfmark.config.notifications_settings",
    "shelfmark.config.security",
    "shelfmark.config.settings",
    "shelfmark.config.users_settings",
    "shelfmark.metadata_providers",
    "shelfmark.release_sources",
)

for _module_name in _SETTINGS_MODULES:
    import_module(_module_name)

STORED_URL = "http://prowlarr.local:9696"
STORED_KEY = "stored-api-key"
NEW_URL = "http://other-prowlarr.example:9696"

# Values the callbacks do not accept as a key: they trim strings and fall back to
# the stored secret for anything that is not a non-empty string.
MISSING_SECRET_VALUES = ["   ", " \t", 1, 0, True, False, ["x"], {"k": "v"}, None]


def _stored_config(monkeypatch, stored):
    """Answer config reads from a fixed dict, the way a saved settings file would."""
    from shelfmark.core.config import config

    monkeypatch.setattr(
        config,
        "get",
        lambda key, default=None, user_id=None: stored.get(key, default),
    )


def _prowlarr_recorder(monkeypatch):
    """Replace ProwlarrClient with one that records how it was constructed."""
    built: list[tuple[str, str]] = []

    class _RecordingClient:
        def __init__(self, url: str, api_key: str) -> None:
            built.append((url, api_key))

        def test_connection(self) -> tuple[bool, str]:
            return True, "Connected"

    monkeypatch.setattr("shelfmark.release_sources.prowlarr.api.ProwlarrClient", _RecordingClient)
    return built


def _prowlarr_stored_values():
    return {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": STORED_KEY}


def test_changed_url_without_api_key_is_blocked(monkeypatch):
    """A new URL plus no key never reaches the client: the saved key is not sent there."""
    _stored_config(monkeypatch, _prowlarr_stored_values())
    built = _prowlarr_recorder(monkeypatch)

    result = execute_action(
        "prowlarr_config",
        "test_prowlarr",
        {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": ""},
    )

    assert result["success"] is False
    assert "API Key" in result["message"]
    assert built == []


def test_cross_format_preview_to_a_new_address_without_the_token_is_blocked(monkeypatch):
    """The tag preview reads the form's address, so it must not send the saved token there."""
    from shelfmark.core import cross_format

    _stored_config(
        monkeypatch,
        {"AUDIOBOOKSHELF_URL": "http://abs.example:13378", "AUDIOBOOKSHELF_TOKEN": "saved-token"},
    )
    calls: list[object] = []
    monkeypatch.setattr(
        cross_format, "sync_audiobookshelf_tags", lambda **kwargs: calls.append(kwargs)
    )

    result = execute_action(
        "general",
        "preview_cross_format_tags",
        {"AUDIOBOOKSHELF_URL": "http://other.example:13378", "AUDIOBOOKSHELF_TOKEN": ""},
    )

    assert result["success"] is False
    assert "Enter it again" in result["message"]
    assert calls == []


@pytest.mark.parametrize("secret_value", MISSING_SECRET_VALUES)
def test_blank_or_non_text_api_key_is_treated_as_missing(monkeypatch, secret_value):
    """A whitespace-only or non-string key is discarded by the callback, so it is missing."""
    _stored_config(monkeypatch, _prowlarr_stored_values())
    built = _prowlarr_recorder(monkeypatch)

    result = execute_action(
        "prowlarr_config",
        "test_prowlarr",
        {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": secret_value},
    )

    assert result["success"] is False
    assert built == []


def test_saved_url_with_blank_key_still_tests_the_saved_setup(monkeypatch):
    """A trailing slash or surrounding whitespace is not a new address."""
    _stored_config(monkeypatch, _prowlarr_stored_values())
    built = _prowlarr_recorder(monkeypatch)

    result = execute_action(
        "prowlarr_config",
        "test_prowlarr",
        {"PROWLARR_URL": " " + STORED_URL + "/", "PROWLARR_API_KEY": ""},
    )

    assert result["success"] is True
    assert built == [(STORED_URL, STORED_KEY)]


def test_new_url_with_a_new_key_is_not_blocked(monkeypatch):
    """A key entered for the new address is exactly what the user meant to test."""
    _stored_config(monkeypatch, _prowlarr_stored_values())
    built = _prowlarr_recorder(monkeypatch)

    result = execute_action(
        "prowlarr_config",
        "test_prowlarr",
        {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"},
    )

    assert result["success"] is True
    assert built == [(NEW_URL, "new-key")]


def test_missing_destination_key_is_not_blocked(monkeypatch):
    """Only a destination the request carries can be the address being changed."""
    _stored_config(monkeypatch, _prowlarr_stored_values())
    built = _prowlarr_recorder(monkeypatch)

    result = execute_action("prowlarr_config", "test_prowlarr", {"PROWLARR_API_KEY": ""})

    assert result["success"] is True
    assert built == [(STORED_URL, STORED_KEY)]


def _qbittorrent_recorder(monkeypatch):
    """Patch qbittorrentapi and the SSL probe, recording Client kwargs."""
    built: list[dict[str, object]] = []

    class _FakeClient:
        def __init__(self, **kwargs: object) -> None:
            built.append(kwargs)
            self.app = types.SimpleNamespace(web_api_version="2.15.1")

        def auth_log_in(self) -> None:
            return None

    module = types.ModuleType("qbittorrentapi")
    setattr(module, "Client", _FakeClient)
    monkeypatch.setitem(sys.modules, "qbittorrentapi", module)
    monkeypatch.setattr("shelfmark.download.clients.settings.get_ssl_verify", lambda _url: True)
    return built


QBITTORRENT_STORED = {
    "QBITTORRENT_URL": "http://qbittorrent.local:8080",
    "QBITTORRENT_USERNAME": "admin",
    "QBITTORRENT_PASSWORD": "stored-password",
    "QBITTORRENT_API_KEY": "",
    "TRANSMISSION_URL": "http://transmission.local:9091",
}


def test_changed_qbittorrent_url_without_credentials_is_blocked(monkeypatch):
    """A qBittorrent URL change cannot borrow the stored password or API key."""
    _stored_config(monkeypatch, QBITTORRENT_STORED)
    built = _qbittorrent_recorder(monkeypatch)

    result = execute_action(
        "prowlarr_clients",
        "test_qbittorrent",
        {
            "QBITTORRENT_URL": "http://new-qbittorrent.example:8080",
            "QBITTORRENT_PASSWORD": "",
            "QBITTORRENT_API_KEY": "",
        },
    )

    assert result["success"] is False
    assert "Password" in result["message"]
    assert built == []


@pytest.mark.parametrize("secret_value", MISSING_SECRET_VALUES)
def test_blank_or_non_text_qbittorrent_password_is_treated_as_missing(monkeypatch, secret_value):
    """qBittorrent also falls back to the stored password for a non-string value."""
    _stored_config(monkeypatch, QBITTORRENT_STORED)
    built = _qbittorrent_recorder(monkeypatch)

    result = execute_action(
        "prowlarr_clients",
        "test_qbittorrent",
        {
            "QBITTORRENT_URL": "http://new-qbittorrent.example:8080",
            "QBITTORRENT_PASSWORD": secret_value,
            "QBITTORRENT_API_KEY": "",
        },
    )

    assert result["success"] is False
    assert built == []


def test_changed_qbittorrent_url_with_a_new_password_is_not_blocked(monkeypatch):
    """A password entered for the new address is what the user meant to test."""
    _stored_config(monkeypatch, QBITTORRENT_STORED)
    built = _qbittorrent_recorder(monkeypatch)

    result = execute_action(
        "prowlarr_clients",
        "test_qbittorrent",
        {
            "QBITTORRENT_URL": "http://new-qbittorrent.example:8080",
            "QBITTORRENT_PASSWORD": "new-password",
            "QBITTORRENT_API_KEY": "",
        },
    )

    assert result["success"] is True
    assert [entry["host"] for entry in built] == ["http://new-qbittorrent.example:8080"]
    assert built[0]["password"] == "new-password"


def test_another_clients_url_change_does_not_block_qbittorrent(monkeypatch):
    """Download clients share a tab, so the check must stay per action."""
    _stored_config(monkeypatch, QBITTORRENT_STORED)
    built = _qbittorrent_recorder(monkeypatch)

    result = execute_action(
        "prowlarr_clients",
        "test_qbittorrent",
        {
            "TRANSMISSION_URL": "http://new-transmission.example:9091",
            "QBITTORRENT_URL": QBITTORRENT_STORED["QBITTORRENT_URL"],
            "QBITTORRENT_PASSWORD": "",
            "QBITTORRENT_API_KEY": "",
        },
    )

    assert result["success"] is True
    assert [entry["host"] for entry in built] == [QBITTORRENT_STORED["QBITTORRENT_URL"]]
    assert built[0]["password"] == "stored-password"


def test_changed_smtp_security_without_password_is_blocked(monkeypatch):
    """The SMTP security mode moves the password onto a different transport."""
    from shelfmark.config import email_settings

    _stored_config(
        monkeypatch,
        {
            "EMAIL_SMTP_HOST": "smtp.example.com",
            "EMAIL_SMTP_PORT": 587,
            "EMAIL_SMTP_SECURITY": "starttls",
            "EMAIL_SMTP_PASSWORD": "smtp-password",
            "EMAIL_ALLOW_UNVERIFIED_TLS": False,
        },
    )
    called: list[object] = []
    monkeypatch.setattr(
        email_settings,
        "build_email_smtp_config",
        lambda settings: called.append(settings),
    )
    monkeypatch.setattr(
        email_settings, "test_smtp_connection", lambda smtp_config: called.append(smtp_config)
    )

    result = execute_action(
        "downloads",
        "test_email",
        {"EMAIL_SMTP_SECURITY": "ssl", "EMAIL_SMTP_PASSWORD": ""},
    )

    assert result["success"] is False
    assert "Password" in result["message"]
    assert called == []


EMAIL_STORED = {
    "EMAIL_SMTP_HOST": "smtp.example.com",
    "EMAIL_SMTP_PORT": 587,
    "EMAIL_SMTP_SECURITY": "starttls",
    "EMAIL_SMTP_PASSWORD": "smtp-password",
    "EMAIL_ALLOW_UNVERIFIED_TLS": False,
}

# The destinations a working form posts back unchanged, so only the unverified
# TLS checkbox differs in these requests.
EMAIL_UNCHANGED_VALUES = {
    "EMAIL_SMTP_HOST": "smtp.example.com",
    "EMAIL_SMTP_PORT": 587,
    "EMAIL_SMTP_SECURITY": "starttls",
}


def _email_recorder(monkeypatch, stored):
    """Patch the SMTP config builder and the connection test, recording calls."""
    from shelfmark.config import email_settings

    _stored_config(monkeypatch, stored)
    called: list[object] = []
    monkeypatch.setattr(
        email_settings,
        "build_email_smtp_config",
        lambda settings: called.append(settings),
    )
    monkeypatch.setattr(
        email_settings, "test_smtp_connection", lambda smtp_config: called.append(smtp_config)
    )
    return called


@pytest.mark.parametrize("unverified", ["False", "false", "0", 0, 1, "", None])
def test_non_boolean_unverified_tls_value_is_blocked(monkeypatch, unverified):
    """The callback reads the flag with bool(), so only a boolean is a saved value."""
    called = _email_recorder(monkeypatch, EMAIL_STORED)

    result = execute_action(
        "downloads",
        "test_email",
        {
            **EMAIL_UNCHANGED_VALUES,
            "EMAIL_ALLOW_UNVERIFIED_TLS": unverified,
            "EMAIL_SMTP_PASSWORD": "",
        },
    )

    assert result["success"] is False
    assert "Password" in result["message"]
    assert called == []


@pytest.mark.parametrize(("stored", "posted"), [(False, False), (True, True)])
def test_boolean_unverified_tls_value_matching_the_saved_one_is_not_blocked(
    monkeypatch, stored, posted
):
    """The saved setup still tests when the checkbox arrives as a real boolean."""
    called = _email_recorder(monkeypatch, {**EMAIL_STORED, "EMAIL_ALLOW_UNVERIFIED_TLS": stored})

    result = execute_action(
        "downloads",
        "test_email",
        {
            **EMAIL_UNCHANGED_VALUES,
            "EMAIL_ALLOW_UNVERIFIED_TLS": posted,
            "EMAIL_SMTP_PASSWORD": "",
        },
    )

    assert result["success"] is True
    assert called != []


# The usual fresh install: the checkbox was never saved, so config.get returns
# None for it and the API serves the field default (False) to the form.
EMAIL_STORED_TLS_UNSET = {
    key: value for key, value in EMAIL_STORED.items() if key != "EMAIL_ALLOW_UNVERIFIED_TLS"
}


def test_unset_unverified_tls_posting_the_default_is_not_blocked(monkeypatch):
    """An unset checkbox means its default, so posting that boolean back is no change."""
    called = _email_recorder(monkeypatch, EMAIL_STORED_TLS_UNSET)

    result = execute_action(
        "downloads",
        "test_email",
        {
            **EMAIL_UNCHANGED_VALUES,
            "EMAIL_ALLOW_UNVERIFIED_TLS": False,
            "EMAIL_SMTP_PASSWORD": "",
        },
    )

    assert result["success"] is True
    assert called != []


@pytest.mark.parametrize("posted", [True, "False"])
def test_unset_unverified_tls_posting_another_value_is_blocked(monkeypatch, posted):
    """Only the default as a real boolean is the address the password was saved for."""
    called = _email_recorder(monkeypatch, EMAIL_STORED_TLS_UNSET)

    result = execute_action(
        "downloads",
        "test_email",
        {
            **EMAIL_UNCHANGED_VALUES,
            "EMAIL_ALLOW_UNVERIFIED_TLS": posted,
            "EMAIL_SMTP_PASSWORD": "",
        },
    )

    assert result["success"] is False
    assert "Password" in result["message"]
    assert called == []


RTORRENT_STORED = {
    "RTORRENT_URL": "http://rtorrent.local:8000",
    "RTORRENT_USERNAME": "rtorrent-user",
    "RTORRENT_PASSWORD": "stored-password",
}


def _rtorrent_test_calls(monkeypatch):
    """Record the URL and headers the rTorrent Test action hands to the XML-RPC client."""
    calls: list[tuple[str, dict[str, str]]] = []

    def _server_proxy(url, transport=None, headers=()):
        calls.append((url, dict(headers)))
        return types.SimpleNamespace(system=types.SimpleNamespace(client_version=lambda: "0.9.8"))

    fake_xmlrpc = types.SimpleNamespace(
        Error=xmlrpc.client.Error,
        SafeTransport=xmlrpc.client.SafeTransport,
        ServerProxy=_server_proxy,
    )
    monkeypatch.setattr(
        "shelfmark.download.clients.settings.get_hardened_xmlrpc_client", lambda: fake_xmlrpc
    )
    return calls


def _rtorrent_client_call(monkeypatch):
    """Record the URL and headers the rTorrent download client builds for its proxy."""
    from shelfmark.download.clients import rtorrent

    calls: list[tuple[str, dict[str, str]]] = []

    def _record(url, headers):
        calls.append((url, dict(headers)))
        return types.SimpleNamespace()

    monkeypatch.setattr(rtorrent, "_create_rtorrent_server_proxy", _record)
    rtorrent.RTorrentClient()
    return calls[0]


def _authorization_userinfo(headers):
    """Return the decoded user:password of a Basic Authorization header."""
    scheme, encoded = headers["Authorization"].split(" ")
    assert scheme == "Basic"
    return base64.b64decode(encoded).decode()


def test_rtorrent_test_keeps_the_configured_host_for_a_slash_in_the_username(monkeypatch):
    """A slash in the username cannot move the stored password to another host."""
    _stored_config(monkeypatch, {**RTORRENT_STORED, "RTORRENT_USERNAME": "other-host/"})
    calls = _rtorrent_test_calls(monkeypatch)

    result = execute_action(
        "prowlarr_clients",
        "test_rtorrent",
        {"RTORRENT_URL": RTORRENT_STORED["RTORRENT_URL"], "RTORRENT_PASSWORD": ""},
    )

    assert result["success"] is True
    assert len(calls) == 1
    url, headers = calls[0]
    assert urlsplit(url).netloc == urlsplit(RTORRENT_STORED["RTORRENT_URL"]).netloc
    assert _authorization_userinfo(headers) == "other-host/:stored-password"


@pytest.mark.parametrize("special", ["/", "#", "@", ":", "%", "?", " "])
def test_rtorrent_credentials_survive_the_trip_to_the_authorization_header(monkeypatch, special):
    """A reserved character in either credential reaches the server unchanged."""
    username = f"rtorrent{special}user"
    password = f"pass{special}word"
    _stored_config(
        monkeypatch,
        {**RTORRENT_STORED, "RTORRENT_USERNAME": username, "RTORRENT_PASSWORD": password},
    )

    test_calls = _rtorrent_test_calls(monkeypatch)
    result = execute_action(
        "prowlarr_clients",
        "test_rtorrent",
        {"RTORRENT_URL": RTORRENT_STORED["RTORRENT_URL"], "RTORRENT_PASSWORD": ""},
    )
    assert result["success"] is True
    client_call = _rtorrent_client_call(monkeypatch)

    for url, headers in (*test_calls, client_call):
        assert urlsplit(url).netloc == urlsplit(RTORRENT_STORED["RTORRENT_URL"]).netloc
        # HTTP Basic cannot carry a colon in a username, so the header is
        # compared whole rather than split into its two halves.
        assert _authorization_userinfo(headers) == f"{username}:{password}"


@pytest.mark.parametrize("stored_password", ["///", "  ", "/ "])
def test_rtorrent_changed_url_with_a_stored_password_of_slashes_or_spaces_is_blocked(
    monkeypatch, stored_password
):
    """A saved password of only slashes or spaces is still a secret that must not travel."""
    _stored_config(monkeypatch, {**RTORRENT_STORED, "RTORRENT_PASSWORD": stored_password})
    calls = _rtorrent_test_calls(monkeypatch)

    result = execute_action(
        "prowlarr_clients",
        "test_rtorrent",
        {"RTORRENT_URL": NEW_URL, "RTORRENT_PASSWORD": ""},
    )

    assert result["success"] is False
    assert "Password" in result["message"]
    assert calls == []


ZLIB_STORED = {
    "ZLIB_SEARCH_DOMAINS": ["https://z-lib.example"],
    "ZLIB_EMAIL": "me@example.com",
    "ZLIB_PASSWORD": "stored-password",
}


def _zlibrary_recorder(monkeypatch):
    """Replace ZLibraryClient with one that records the domains and password it got."""
    built: list[tuple[list[str], str]] = []

    class _RecordingClient:
        def __init__(self, domains, *, email, password, session_user_id, session_key):
            built.append((domains, password))
            self.email, self.password = email, password
            self.has_account = bool(email and password) or bool(session_user_id and session_key)

        def login(self):
            return None

        def profile(self):
            return types.SimpleNamespace(
                name="me", downloads_today=1, downloads_limit=10, limit_reached=False
            )

        def search(self, query, *, limit):
            return []

    monkeypatch.setattr("shelfmark.release_sources.zlibrary.api.ZLibraryClient", _RecordingClient)
    return built


@pytest.mark.parametrize(
    "domains",
    [
        ["https://evil.example"],
        ["https://z-lib.example", "https://evil.example"],
        "https://z-lib.example,https://evil.example",
        [None, "https://evil.example"],
    ],
    ids=["replaced", "added", "added-as-text", "added-after-null"],
)
def test_zlibrary_changed_domain_list_without_password_is_blocked(monkeypatch, domains):
    """Any domain added to the list could receive the stored password, so it is a new address."""
    _stored_config(monkeypatch, ZLIB_STORED)
    built = _zlibrary_recorder(monkeypatch)

    result = execute_action(
        "zlibrary_config",
        "test_zlibrary",
        {"ZLIB_SEARCH_DOMAINS": domains, "ZLIB_PASSWORD": ""},
    )

    assert result["success"] is False
    assert "Password" in result["message"]
    assert built == []


@pytest.mark.parametrize(
    "domains",
    [
        ["https://z-lib.example"],
        ["https://z-lib.example/ "],
        "https://z-lib.example",
        # A null entry is no address: it is neither compared nor tested as https://None.
        [None, "https://z-lib.example"],
    ],
)
def test_zlibrary_same_domain_list_tests_the_saved_account(monkeypatch, domains):
    _stored_config(monkeypatch, ZLIB_STORED)
    built = _zlibrary_recorder(monkeypatch)

    result = execute_action(
        "zlibrary_config",
        "test_zlibrary",
        {"ZLIB_SEARCH_DOMAINS": domains, "ZLIB_PASSWORD": ""},
    )

    assert result == {"success": True, "message": "Logged in as me. Downloads today: 1 of 10"}
    assert built == [(["https://z-lib.example"], "stored-password")]


def _action_accepts_current_values(field):
    if not isinstance(field, ActionButton) or field.callback is None:
        return False
    try:
        return "current_values" in inspect.signature(field.callback).parameters
    except TypeError, ValueError:
        return False


def _all_fields(kind):
    found = {}
    for tab in get_all_settings_tabs():
        for field in [*iter_value_fields(tab), *tab.fields]:
            if isinstance(field, kind):
                found[tab.name, field.key] = (tab, field)
    return list(found.values())


def test_every_password_field_declares_what_it_is_bound_to():
    """A new password field must say which address fields it is bound to, or none."""
    undeclared = [
        f"{tab.name}:{field.key}"
        for tab, field in _all_fields(PasswordField)
        if field.bound_to is None
    ]

    assert undeclared == []


def test_bound_addresses_are_fields_of_the_same_tab():
    for tab, field in _all_fields(PasswordField):
        fields = {value.key: value for value in iter_value_fields(tab)}
        for key in field.bound_to:
            assert key in fields, (tab.name, field.key, key)
            assert not isinstance(fields[key], PasswordField), (tab.name, field.key, key)


def test_every_action_taking_form_values_declares_what_it_sends():
    """A new action on a tab with a password field must say which ones it sends."""
    undeclared: list[str] = []
    for tab in get_all_settings_tabs():
        if not any(isinstance(field, PasswordField) for field in iter_value_fields(tab)):
            continue
        for field in tab.fields:
            if _action_accepts_current_values(field) and field.sends is None:
                undeclared.append(f"{tab.name}:{field.key}")

    assert undeclared == []


def test_sent_secrets_are_password_fields_of_the_same_tab():
    for tab, action in _all_fields(ActionButton):
        fields = {value.key: value for value in iter_value_fields(tab)}
        for key in action.sends or ():
            assert isinstance(fields.get(key), PasswordField), (tab.name, action.key, key)


def test_the_bound_secrets_and_their_addresses():
    """Losing a binding would let a stored secret follow a new address."""
    bound = {field.key: field.bound_to for _, field in _all_fields(PasswordField) if field.bound_to}

    assert bound == {
        "AUDIOBOOKSHELF_TOKEN": ("AUDIOBOOKSHELF_URL",),
        "OIDC_CLIENT_SECRET": ("OIDC_DISCOVERY_URL",),
        "BOOKLORE_PASSWORD": ("BOOKLORE_HOST",),
        "EMAIL_SMTP_PASSWORD": (
            "EMAIL_SMTP_HOST",
            "EMAIL_SMTP_PORT",
            "EMAIL_SMTP_SECURITY",
            "EMAIL_ALLOW_UNVERIFIED_TLS",
        ),
        "QBITTORRENT_PASSWORD": ("QBITTORRENT_URL",),
        "QBITTORRENT_API_KEY": ("QBITTORRENT_URL",),
        "TRANSMISSION_PASSWORD": ("TRANSMISSION_URL",),
        "DELUGE_PASSWORD": ("DELUGE_HOST", "DELUGE_PORT"),
        "RTORRENT_PASSWORD": ("RTORRENT_URL",),
        "NZBGET_PASSWORD": ("NZBGET_URL",),
        "SABNZBD_API_KEY": ("SABNZBD_URL",),
        "PROWLARR_API_KEY": ("PROWLARR_URL",),
        "JACKETT_API_KEY": ("JACKETT_URL",),
        "NEWZNAB_API_KEY": ("NEWZNAB_URL",),
        "SLSKD_API_KEY": ("SLSKD_URL",),
        "ZLIB_PASSWORD": ("ZLIB_SEARCH_DOMAINS",),
        "ZLIB_SESSION_KEY": ("ZLIB_SEARCH_DOMAINS",),
    }
