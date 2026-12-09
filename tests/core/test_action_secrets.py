"""Test actions reuse a stored secret only for the address that secret was saved with."""

import base64
import inspect
import sys
import types
import xmlrpc.client
from importlib import import_module
from urllib.parse import urlsplit

import pytest

from shelfmark.core.action_secrets import (
    ACTION_SECRET_DESTINATIONS,
    FIXED_DESTINATION_SECRETS,
    NOT_SENT_BY_ACTIONS,
)
from shelfmark.core.settings_registry import (
    ActionButton,
    PasswordField,
    execute_action,
    get_all_settings_tabs,
    get_settings_tab,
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


def _opds_recorder(monkeypatch):
    """Replace the OPDS walk with one that records the form values it was handed."""
    calls: list[dict] = []

    def _fake_check_connection(current_values):
        calls.append(dict(current_values))
        return {"success": True, "message": "indexed 1 book(s)"}

    monkeypatch.setattr(
        "shelfmark.core.library_providers.opds.check_connection", _fake_check_connection
    )
    return calls


OPDS_STORED = {
    "OPDS_URL": "http://opds.local:8083/opds",
    "OPDS_PASSWORD": "stored-password",
    "OPDS_FEED_PATHS": "new,recent",
}


def test_changed_opds_url_without_credentials_is_blocked(monkeypatch):
    """An OPDS URL change cannot borrow the stored password or token."""
    _stored_config(monkeypatch, OPDS_STORED)
    calls = _opds_recorder(monkeypatch)

    result = execute_action(
        "general",
        "test_opds_library",
        {"OPDS_URL": NEW_URL, "OPDS_PASSWORD": "", "OPDS_TOKEN": ""},
    )

    assert result["success"] is False
    assert "OPDS Password" in result["message"]
    assert calls == []


def test_changed_opds_feed_paths_without_credentials_is_blocked(monkeypatch):
    """Feed Paths decide where the walk starts too: an absolute path is a new address."""
    _stored_config(monkeypatch, OPDS_STORED)
    calls = _opds_recorder(monkeypatch)

    result = execute_action(
        "general",
        "test_opds_library",
        {
            "OPDS_URL": OPDS_STORED["OPDS_URL"],
            "OPDS_FEED_PATHS": "http://other-host.example/feed",
            "OPDS_PASSWORD": "",
            "OPDS_TOKEN": "",
        },
    )

    assert result["success"] is False
    assert calls == []


def test_changed_opds_feed_paths_with_the_password_retyped_is_not_blocked(monkeypatch):
    """A password entered with the new feed list is what the user meant to test."""
    _stored_config(monkeypatch, OPDS_STORED)
    calls = _opds_recorder(monkeypatch)
    form = {
        "OPDS_URL": OPDS_STORED["OPDS_URL"],
        "OPDS_FEED_PATHS": "http://other-host.example/feed",
        "OPDS_PASSWORD": "new-password",
        "OPDS_TOKEN": "",
    }

    result = execute_action("general", "test_opds_library", form)

    assert result["success"] is True
    # execute_action drops the tab's blank password fields before the callback.
    assert calls == [{k: v for k, v in form.items() if v}]


def test_saved_opds_address_and_paths_with_blank_secrets_still_tests_the_saved_setup(
    monkeypatch,
):
    """Nothing about the address changed, so the blank boxes mean the saved secrets."""
    _stored_config(monkeypatch, OPDS_STORED)
    calls = _opds_recorder(monkeypatch)

    result = execute_action(
        "general",
        "test_opds_library",
        {
            "OPDS_URL": OPDS_STORED["OPDS_URL"],
            "OPDS_FEED_PATHS": OPDS_STORED["OPDS_FEED_PATHS"],
            "OPDS_PASSWORD": "",
            "OPDS_TOKEN": "",
        },
    )

    assert result["success"] is True
    assert len(calls) == 1


def _action_accepts_current_values(field):
    if not isinstance(field, ActionButton) or field.callback is None:
        return False
    try:
        return "current_values" in inspect.signature(field.callback).parameters
    except TypeError, ValueError:
        return False


def test_every_password_field_is_covered_by_a_map_entry():
    """A new password field must be classified before it ships."""
    secrets_by_tab: dict[str, set[str]] = {}
    for (tab_name, _action_key), (secret_keys, _destinations) in ACTION_SECRET_DESTINATIONS.items():
        secrets_by_tab.setdefault(tab_name, set()).update(secret_keys)

    classified = FIXED_DESTINATION_SECRETS | NOT_SENT_BY_ACTIONS
    uncovered: list[str] = []
    for tab in get_all_settings_tabs():
        if not any(_action_accepts_current_values(field) for field in tab.fields):
            continue
        for field in iter_value_fields(tab):
            if not isinstance(field, PasswordField):
                continue
            if field.key in secrets_by_tab.get(tab.name, set()):
                continue
            if field.key in classified:
                continue
            uncovered.append(f"{tab.name}:{field.key}")

    assert uncovered == []


def test_action_secret_map_matches_registered_fields():
    """Every map entry points at a real action, password field and destination field."""
    for (tab_name, action_key), (
        secret_keys,
        destination_keys,
    ) in ACTION_SECRET_DESTINATIONS.items():
        tab = get_settings_tab(tab_name)
        assert tab is not None, tab_name
        actions = {field.key: field for field in tab.fields if isinstance(field, ActionButton)}
        assert action_key in actions, (tab_name, action_key)
        assert actions[action_key].callback is not None

        fields = {field.key: field for field in iter_value_fields(tab)}
        for key in secret_keys:
            assert isinstance(fields.get(key), PasswordField), (tab_name, key)
        for key in destination_keys:
            assert key in fields, (tab_name, key)
            assert not isinstance(fields[key], PasswordField), (tab_name, key)


def test_fixed_destination_secrets_are_password_fields():
    """The fixed-host set names secrets that really are password fields."""
    fields = {field.key for tab in get_all_settings_tabs() for field in iter_value_fields(tab)}
    assert FIXED_DESTINATION_SECRETS <= fields
    assert NOT_SENT_BY_ACTIONS <= fields


# (tab_name, action_key) -> why the action takes the form values but is not in
# ACTION_SECRET_DESTINATIONS: it sends no secret, or only to a host fixed in code.
ACTIONS_WITHOUT_SECRETS: dict[tuple[str, str], str] = {
    ("general", "test_calibre_library"): (
        "reads the Calibre database path; the tab's tokens belong to the Audiobookshelf "
        "and OPDS tests"
    ),
    ("general", "apply_cross_format_tags"): (
        "writes the tags with the saved Audiobookshelf settings and ignores the form values"
    ),
    ("downloads", "test_destination"): "checks that the books folder is writable; sends no secret",
    ("downloads", "test_destination_audiobook"): (
        "checks that the audiobook folder is writable; sends no secret"
    ),
    ("security", "test_oidc"): (
        "fetches the discovery document and JWKS; the OIDC client secret is never sent"
    ),
    ("hardcover_sync", "sync_now"): "starts a sync from saved settings; sends no secret",
    ("hardcover_sync", "sync_now_admin"): "starts a sync from saved settings; sends no secret",
    ("prowlarr_config", "test_prowlarr_mam"): (
        "the MAM session goes to the fixed MyAnonamouse host"
    ),
    ("webshare_config", "test_webshare"): "logs in to the fixed Webshare host",
    ("hardcover", "test_connection"): "sends the key to the fixed Hardcover API host",
    ("googlebooks", "test_connection"): "sends the key to the fixed Google Books API host",
    ("prowlarr_clients", "test_alldebrid"): "sends the key to the fixed AllDebrid API host",
    ("prowlarr_clients", "test_debridlink"): "sends the key to the fixed Debrid-Link API host",
    ("prowlarr_clients", "test_realdebrid"): "sends the key to the fixed Real-Debrid API host",
    ("prowlarr_clients", "test_torbox"): "sends the key to the fixed TorBox API host",
}


def test_every_action_taking_form_values_on_a_secret_tab_is_classified():
    """A new action on a tab with a password field must be mapped or exempted."""
    unclassified: list[str] = []
    for tab in get_all_settings_tabs():
        if not any(isinstance(field, PasswordField) for field in iter_value_fields(tab)):
            continue
        for field in tab.fields:
            if not _action_accepts_current_values(field):
                continue
            entry = (tab.name, field.key)
            if entry in ACTION_SECRET_DESTINATIONS or entry in ACTIONS_WITHOUT_SECRETS:
                continue
            unclassified.append(f"{tab.name}:{field.key}")

    assert unclassified == []


def test_exempted_actions_really_take_form_values():
    """An exemption must name a real action that accepts the current form values."""
    for tab_name, action_key in ACTIONS_WITHOUT_SECRETS:
        assert (tab_name, action_key) not in ACTION_SECRET_DESTINATIONS
        tab = get_settings_tab(tab_name)
        assert tab is not None, tab_name
        actions = {field.key: field for field in tab.fields if isinstance(field, ActionButton)}
        assert _action_accepts_current_values(actions.get(action_key)), (tab_name, action_key)
