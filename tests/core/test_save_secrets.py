"""Saving a new service address does not keep a stored secret for it (#1791)."""

import json
from importlib import import_module

import pytest

from shelfmark.core import settings_registry
from shelfmark.core.config import config
from shelfmark.core.settings_registry import execute_action, update_settings

for _module_name in ("shelfmark.config.settings", "shelfmark.release_sources"):
    import_module(_module_name)

STORED_URL = "http://prowlarr.local:9696"
STORED_KEY = "stored-api-key"
NEW_URL = "http://other-prowlarr.example:9696"

_ENV_KEYS = (
    "PROWLARR_URL",
    "PROWLARR_API_KEY",
    "QBITTORRENT_URL",
    "QBITTORRENT_PASSWORD",
    "TRANSMISSION_URL",
    "TRANSMISSION_PASSWORD",
    "BOOKS_OUTPUT_MODE",
    "EMAIL_SMTP_HOST",
    "EMAIL_SMTP_PORT",
    "EMAIL_SMTP_SECURITY",
    "EMAIL_SMTP_USERNAME",
    "EMAIL_SMTP_PASSWORD",
    "EMAIL_FROM",
    "EMAIL_ALLOW_UNVERIFIED_TLS",
    "HARDCOVER_API_KEY",
    "GOOGLEBOOKS_API_KEY",
    "PROWLARR_ENABLED",
    "ABOOKLINK_NNTP_HOST",
    "ABOOKLINK_NNTP_USER",
    "ABOOKLINK_NNTP_PASS",
)


def _replace_file(tab_name: str, values: dict[str, object]) -> None:
    """Write a tab's settings file outright, as another process or an editor would."""
    path = settings_registry._get_config_file_path(tab_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values))


def _saved_file(tab_name: str) -> dict[str, object]:
    return settings_registry.load_config_file(tab_name)


def _store(tab_name: str, values: dict[str, object]) -> None:
    """Make ``values`` the saved settings of a tab and reload the settings cache."""
    _replace_file(tab_name, values)
    config.refresh(force=True)


@pytest.fixture
def settings_dir(monkeypatch, tmp_path):
    """Keep the settings files in a temporary directory, with Prowlarr set up."""
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings_registry, "_get_config_dir", lambda: tmp_path)
    # Copying environment values into the files happens once per process; keep it
    # out of the temporary directory so the files hold only what a test wrote.
    monkeypatch.setattr(config, "_env_synced", True, raising=False)
    monkeypatch.setattr(
        "shelfmark.download.network.apply_proxy_environment", lambda *_args, **_kwargs: None
    )
    _store("prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": STORED_KEY})
    yield tmp_path
    monkeypatch.undo()
    config.refresh(force=True)


def _prowlarr_recorder(monkeypatch):
    built: list[tuple[str, str]] = []

    class _RecordingClient:
        def __init__(self, url: str, api_key: str) -> None:
            built.append((url, api_key))

        def test_connection(self) -> tuple[bool, str]:
            return True, "Connected"

    monkeypatch.setattr("shelfmark.release_sources.prowlarr.api.ProwlarrClient", _RecordingClient)
    return built


def test_new_url_with_blank_key_is_not_saved_and_test_keeps_the_key_home(monkeypatch, settings_dir):
    """The steps from #1791: save a new URL only, then run Test with an empty body."""
    built = _prowlarr_recorder(monkeypatch)
    before = _saved_file("prowlarr_config")

    result = update_settings("prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": ""})
    execute_action("prowlarr_config", "test_prowlarr", {})

    assert result["success"] is False
    assert "API Key" in result["message"]
    assert _saved_file("prowlarr_config") == before
    assert built == [(STORED_URL, STORED_KEY)]


@pytest.mark.parametrize("request_values", [{}, {"PROWLARR_API_KEY": "   "}])
def test_new_url_without_a_usable_key_is_refused(settings_dir, request_values):
    before = _saved_file("prowlarr_config")

    result = update_settings("prowlarr_config", {"PROWLARR_URL": NEW_URL, **request_values})

    assert result["success"] is False
    assert _saved_file("prowlarr_config") == before


def test_saved_url_with_blank_key_still_saves(settings_dir):
    """Whitespace and a trailing slash are not a new address (#1713 keeps the key)."""
    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": f" {STORED_URL}/ ", "PROWLARR_API_KEY": ""}
    )

    assert result["success"] is True
    assert result["updated"] == ["PROWLARR_URL"]
    assert _saved_file("prowlarr_config")["PROWLARR_API_KEY"] == STORED_KEY


def test_new_url_with_new_key_saves_both(settings_dir):
    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"}
    )

    assert result["success"] is True
    assert _saved_file("prowlarr_config") == {
        "PROWLARR_URL": NEW_URL,
        "PROWLARR_API_KEY": "new-key",
    }


def test_new_url_without_a_stored_key_saves(settings_dir):
    _store("prowlarr_config", {"PROWLARR_URL": STORED_URL})

    result = update_settings("prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": ""})

    assert result["success"] is True
    assert _saved_file("prowlarr_config")["PROWLARR_URL"] == NEW_URL


def test_saving_other_fields_without_the_url_saves(settings_dir):
    result = update_settings("prowlarr_config", {"PROWLARR_ENABLED": True})

    assert result["success"] is True
    assert _saved_file("prowlarr_config")["PROWLARR_ENABLED"] is True


def test_secret_set_through_the_environment_is_not_asked_for(monkeypatch, settings_dir):
    """The form cannot take an environment secret again, so the save goes through."""
    monkeypatch.setenv("PROWLARR_API_KEY", STORED_KEY)

    result = update_settings("prowlarr_config", {"PROWLARR_URL": NEW_URL})

    assert result["success"] is True
    assert _saved_file("prowlarr_config")["PROWLARR_URL"] == NEW_URL


def test_save_compares_with_the_saved_file_not_a_stale_cache(settings_dir):
    """A file written without a cache refresh is still the address the key belongs to."""
    _replace_file("prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"})
    assert config.get("PROWLARR_URL") == STORED_URL  # the cache still has the old pair

    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": ""}
    )

    assert result["success"] is False
    assert _saved_file("prowlarr_config") == {
        "PROWLARR_URL": NEW_URL,
        "PROWLARR_API_KEY": "new-key",
    }


def test_download_client_pairs_are_checked_per_client(settings_dir):
    """A new Transmission URL asks for the Transmission password, not qBittorrent's."""
    _store(
        "prowlarr_clients",
        {
            "QBITTORRENT_URL": "http://qbittorrent.local:8080",
            "QBITTORRENT_PASSWORD": "stored-qbit-password",
            "TRANSMISSION_URL": "http://transmission.local:9091",
            "TRANSMISSION_PASSWORD": "stored-transmission-password",
        },
    )
    request = {
        "QBITTORRENT_URL": "http://qbittorrent.local:8080",
        "TRANSMISSION_URL": "http://other-transmission.example:9091",
    }

    refused = update_settings("prowlarr_clients", request)
    saved = update_settings(
        "prowlarr_clients", {**request, "TRANSMISSION_PASSWORD": "new-transmission-password"}
    )

    assert refused["success"] is False
    assert saved["success"] is True
    saved_clients = _saved_file("prowlarr_clients")
    assert saved_clients["TRANSMISSION_URL"] == "http://other-transmission.example:9091"
    assert saved_clients["QBITTORRENT_PASSWORD"] == "stored-qbit-password"


ABOOKLINK_NNTP_SAVED = {
    "ABOOKLINK_NNTP_HOST": "news.example.net",
    "ABOOKLINK_NNTP_USER": "reader",
    "ABOOKLINK_NNTP_PASS": "stored-nntp-password",
}


@pytest.mark.parametrize(
    "posted",
    [
        {"ABOOKLINK_NNTP_HOST": "news.other.example"},
        {"ABOOKLINK_NNTP_USER": "other-reader"},
        {"ABOOKLINK_NNTP_USER": "reader/"},
    ],
)
def test_changed_abooklink_nntp_destination_asks_for_password(settings_dir, posted):
    _store("abooklink_config", ABOOKLINK_NNTP_SAVED)

    result = update_settings("abooklink_config", {**posted, "ABOOKLINK_NNTP_PASS": ""})

    assert result["success"] is False
    assert "NNTP Password" in result["message"]
    assert _saved_file("abooklink_config") == ABOOKLINK_NNTP_SAVED


def test_changed_abooklink_nntp_destination_with_new_password_saves(settings_dir):
    _store("abooklink_config", ABOOKLINK_NNTP_SAVED)

    result = update_settings(
        "abooklink_config",
        {
            "ABOOKLINK_NNTP_HOST": "news.other.example",
            "ABOOKLINK_NNTP_USER": "reader",
            "ABOOKLINK_NNTP_PASS": "new-nntp-password",
        },
    )

    assert result["success"] is True
    saved = _saved_file("abooklink_config")
    assert saved["ABOOKLINK_NNTP_HOST"] == "news.other.example"
    assert saved["ABOOKLINK_NNTP_PASS"] == "new-nntp-password"


def test_same_abooklink_nntp_destination_keeps_stored_password(settings_dir):
    _store("abooklink_config", ABOOKLINK_NNTP_SAVED)

    result = update_settings(
        "abooklink_config",
        {
            "ABOOKLINK_NNTP_HOST": "news.example.net",
            "ABOOKLINK_NNTP_USER": "reader",
            "ABOOKLINK_NNTP_PASS": "",
        },
    )

    assert result["success"] is True
    assert _saved_file("abooklink_config")["ABOOKLINK_NNTP_PASS"] == "stored-nntp-password"


def test_same_abooklink_nntp_username_with_whitespace_keeps_stored_password(settings_dir):
    _store("abooklink_config", ABOOKLINK_NNTP_SAVED)

    result = update_settings(
        "abooklink_config",
        {
            "ABOOKLINK_NNTP_HOST": "news.example.net",
            "ABOOKLINK_NNTP_USER": "  reader  ",
            "ABOOKLINK_NNTP_PASS": "",
        },
    )

    assert result["success"] is True
    assert _saved_file("abooklink_config")["ABOOKLINK_NNTP_PASS"] == "stored-nntp-password"


EMAIL_SAVED = {
    "EMAIL_SMTP_HOST": "smtp.example.com",
    "EMAIL_SMTP_PORT": 587,
    "EMAIL_SMTP_SECURITY": "starttls",
}


@pytest.mark.parametrize(
    ("stored_flag", "posted_flag", "saves"),
    [
        (False, False, True),
        (None, False, True),
        (False, True, False),
        (False, "False", False),
    ],
)
def test_unverified_tls_checkbox_is_compared_as_a_boolean(
    settings_dir, stored_flag, posted_flag, saves
):
    """Turning on unverified TLS is a new destination for the stored SMTP password."""
    stored = {**EMAIL_SAVED, "EMAIL_SMTP_PASSWORD": "stored-smtp-password"}
    if stored_flag is not None:
        stored["EMAIL_ALLOW_UNVERIFIED_TLS"] = stored_flag
    _store("downloads", stored)

    result = update_settings(
        "downloads",
        {**EMAIL_SAVED, "EMAIL_ALLOW_UNVERIFIED_TLS": posted_flag, "EMAIL_SMTP_PASSWORD": ""},
    )

    assert result["success"] is saves
    if not saves:
        assert "Password" in result["message"]
        assert _saved_file("downloads") == stored


EMAIL_OUTPUT = {
    "BOOKS_OUTPUT_MODE": "email",
    "EMAIL_FROM": "Shelfmark <shelfmark@example.com>",
    **EMAIL_SAVED,
    "EMAIL_SMTP_PASSWORD": "stored-smtp-password",
}


@pytest.mark.parametrize(
    ("stored_overrides", "posted"),
    [
        ({}, {"EMAIL_SMTP_SECURITY": "STARTTLS"}),
        ({}, {"EMAIL_SMTP_PORT": "0587"}),
        ({}, {"EMAIL_SMTP_PORT": 587.0}),
        ({}, {"EMAIL_SMTP_PORT": 587.5}),
        ({"EMAIL_SMTP_SECURITY": "STARTTLS", "EMAIL_SMTP_PORT": "587"}, {}),
    ],
)
def test_equivalent_smtp_values_are_the_saved_destination(settings_dir, stored_overrides, posted):
    """The port is read with int() and the security choice without case."""
    _store("downloads", {**EMAIL_OUTPUT, **stored_overrides})

    result = update_settings(
        "downloads",
        {**EMAIL_SAVED, "EMAIL_SMTP_PASSWORD": "", "EMAIL_SUBJECT_TEMPLATE": "{Title}", **posted},
    )

    assert result["success"] is True, result["message"]
    assert _saved_file("downloads")["EMAIL_SMTP_PASSWORD"] == "stored-smtp-password"


@pytest.mark.parametrize(
    "posted",
    [
        {"EMAIL_SMTP_HOST": "smtp.other.example"},
        {"EMAIL_SMTP_PORT": 465},
        {"EMAIL_SMTP_PORT": "587.5"},
        {"EMAIL_SMTP_SECURITY": "ssl"},
        {"EMAIL_ALLOW_UNVERIFIED_TLS": True},
    ],
)
def test_changed_smtp_destination_asks_for_the_password(settings_dir, posted):
    _store("downloads", EMAIL_OUTPUT)

    result = update_settings("downloads", {**EMAIL_SAVED, "EMAIL_SMTP_PASSWORD": "", **posted})

    assert result["success"] is False
    assert "Password" in result["message"]
    assert _saved_file("downloads") == EMAIL_OUTPUT


def test_test_email_treats_an_equivalent_port_as_the_saved_one(monkeypatch, settings_dir):
    """The Test action and the save share the comparison."""
    from shelfmark.config import email_settings

    _store("downloads", EMAIL_OUTPUT)
    tested: list[object] = []
    monkeypatch.setattr(email_settings, "build_email_smtp_config", lambda settings: settings)
    monkeypatch.setattr(email_settings, "test_smtp_connection", tested.append)

    result = execute_action(
        "downloads",
        "test_email",
        {**EMAIL_SAVED, "EMAIL_SMTP_PORT": "0587", "EMAIL_SMTP_SECURITY": "STARTTLS"},
    )

    assert result["success"] is True, result["message"]
    assert len(tested) == 1


def _onboarding_values(**overrides):
    import shelfmark.core.onboarding as onboarding

    return {
        "SEARCH_MODE": "universal",
        "METADATA_PROVIDER": "hardcover",
        onboarding.ONBOARDING_RELEASE_SOURCES_KEY: ["prowlarr"],
        **overrides,
    }


def test_onboarding_with_new_url_and_blank_key_writes_nothing(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    completed: list[bool] = []
    monkeypatch.setattr(onboarding, "mark_onboarding_complete", lambda: completed.append(True))
    files_before = sorted(path.name for path in settings_dir.rglob("*.json"))
    prowlarr_before = _saved_file("prowlarr_config")

    result = onboarding.save_onboarding_settings(
        _onboarding_values(PROWLARR_URL=NEW_URL, PROWLARR_API_KEY="")
    )

    assert result["success"] is False
    assert "API Key" in result["message"]
    assert completed == []
    assert sorted(path.name for path in settings_dir.rglob("*.json")) == files_before
    assert _saved_file("prowlarr_config") == prowlarr_before


def test_onboarding_with_new_url_and_new_key_saves(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    monkeypatch.setattr(onboarding, "mark_onboarding_complete", lambda: True)

    result = onboarding.save_onboarding_settings(
        _onboarding_values(PROWLARR_URL=NEW_URL, PROWLARR_API_KEY="new-key")
    )

    assert result == {"success": True, "message": "Onboarding complete!"}
    saved = _saved_file("prowlarr_config")
    assert saved["PROWLARR_URL"] == NEW_URL
    assert saved["PROWLARR_API_KEY"] == "new-key"


def test_onboarding_refreshes_the_cache_before_the_next_save(monkeypatch, settings_dir):
    """Back-to-back saves inside the refresh cooldown cannot return the key to the old URL."""
    import shelfmark.core.onboarding as onboarding

    monkeypatch.setattr(onboarding, "mark_onboarding_complete", lambda: True)
    # Every refresh that is not forced falls inside the cooldown, as on a fast second request.
    monkeypatch.setattr("shelfmark.core.config._SETTINGS_REFRESH_COOLDOWN_SECONDS", 1e9)

    onboarded = onboarding.save_onboarding_settings(
        _onboarding_values(PROWLARR_URL=NEW_URL, PROWLARR_API_KEY="new-key")
    )
    cached_url = config.get("PROWLARR_URL")
    back = update_settings("prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": ""})

    assert onboarded["success"] is True
    assert cached_url == NEW_URL
    assert back["success"] is False
    assert _saved_file("prowlarr_config")["PROWLARR_URL"] == NEW_URL


@pytest.mark.parametrize(
    ("env_key", "env_value", "posted"),
    [
        ("PROWLARR_URL", "http://env-prowlarr.example:9696", {"PROWLARR_API_KEY": ""}),
        ("PROWLARR_API_KEY", "env-api-key", {"PROWLARR_API_KEY": "typed-over-env"}),
    ],
)
def test_onboarding_leaves_environment_settings_out_of_the_files(
    monkeypatch, settings_dir, env_key, env_value, posted
):
    """The wizard posts the environment value back; the file keeps its own value."""
    import shelfmark.core.onboarding as onboarding

    monkeypatch.setattr(onboarding, "mark_onboarding_complete", lambda: True)
    monkeypatch.setenv(env_key, env_value)
    config.refresh(force=True)

    result = onboarding.save_onboarding_settings(
        _onboarding_values(PROWLARR_URL=config.get("PROWLARR_URL"), **posted)
    )

    assert result["success"] is True, result["message"]
    saved = _saved_file("prowlarr_config")
    assert saved["PROWLARR_URL"] == STORED_URL
    assert saved["PROWLARR_API_KEY"] == STORED_KEY
    assert config.get(env_key) == env_value


@pytest.mark.parametrize(
    ("env_key", "env_value", "tab_name", "file_value", "overrides"),
    [
        (
            "HARDCOVER_API_KEY",
            "env-hardcover-key",
            "hardcover",
            "file-hardcover-key",
            {"HARDCOVER_API_KEY": "typed-hardcover-key"},
        ),
        (
            "GOOGLEBOOKS_API_KEY",
            "env-googlebooks-key",
            "googlebooks",
            "file-googlebooks-key",
            {"METADATA_PROVIDER": "googlebooks", "GOOGLEBOOKS_API_KEY": "typed-googlebooks-key"},
        ),
        ("PROWLARR_ENABLED", "false", "prowlarr_config", False, {}),
    ],
)
def test_onboarding_provider_and_source_writes_leave_environment_settings_alone(
    monkeypatch, settings_dir, env_key, env_value, tab_name, file_value, overrides
):
    """The provider's API key and the selected source's switch are written last."""
    import shelfmark.core.onboarding as onboarding

    monkeypatch.setattr(onboarding, "mark_onboarding_complete", lambda: True)
    _replace_file(tab_name, {**_saved_file(tab_name), env_key: file_value})
    monkeypatch.setenv(env_key, env_value)
    config.refresh(force=True)
    effective = config.get(env_key)

    result = onboarding.save_onboarding_settings(_onboarding_values(**overrides))

    assert result["success"] is True, result["message"]
    assert _saved_file(tab_name)[env_key] == file_value
    assert config.get(env_key) == effective


def test_settings_save_without_a_readable_saved_file_writes_nothing(monkeypatch, settings_dir):
    """Unreadable is not empty: the check cannot tell which stored key a write would keep."""
    path = settings_registry._get_config_file_path("prowlarr_config")
    before = path.read_text()
    read_file = settings_registry._read_config_file
    writes: list[object] = []

    def unreadable(tab_name: str) -> dict[str, object]:
        if settings_registry._get_config_file_path(tab_name) == path:
            raise PermissionError(13, "Permission denied", str(path))
        return read_file(tab_name)

    monkeypatch.setattr(settings_registry, "_read_config_file", unreadable)
    monkeypatch.setattr(settings_registry, "save_config_file", lambda *args: writes.append(args))

    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"}
    )

    assert result["success"] is False
    assert result["message"] == "Failed to save settings"
    assert writes == []
    assert path.read_text() == before


def test_table_restore_and_plain_secret_check_share_one_read(monkeypatch, settings_dir):
    """Saving a tab with both plain secrets and table secrets checks both against one read."""
    _replace_file(
        "newznab_config",
        {
            "NEWZNAB_URL": "https://indexer.example",
            "NEWZNAB_API_KEY": "plain-secret",
            "NEWZNAB_INDEXERS": [
                {
                    "name": "Primary",
                    "url": "https://indexer.example",
                    "api_key": "row-secret",
                    "enabled": True,
                }
            ],
        },
    )
    config.refresh(force=True)

    reads: list[str] = []
    read_file = settings_registry._read_config_file

    def counting_read(tab_name: str) -> dict[str, object]:
        reads.append(tab_name)
        return read_file(tab_name)

    monkeypatch.setattr(settings_registry, "_read_config_file", counting_read)

    # Changing the plain URL without re-entering the plain API key is blocked before writing,
    # even when the table rows are unchanged and valid.
    blocked = update_settings(
        "newznab_config",
        {
            "NEWZNAB_URL": "https://other-indexer.example",
            "NEWZNAB_API_KEY": "",
            "NEWZNAB_INDEXERS": [
                {
                    "name": "Primary",
                    "url": "https://indexer.example",
                    "api_key": "",
                    "enabled": True,
                }
            ],
        },
    )
    assert blocked["success"] is False
    assert "API Key" in blocked["message"]
    assert reads == ["newznab_config"]

    # Keeping the plain URL unchanged restores the blank table api_key and saves cleanly.
    reads.clear()
    saved = update_settings(
        "newznab_config",
        {
            "NEWZNAB_URL": "https://indexer.example",
            "NEWZNAB_API_KEY": "",
            "NEWZNAB_INDEXERS": [
                {
                    "name": "Primary",
                    "url": "https://indexer.example",
                    "api_key": "",
                    "enabled": True,
                }
            ],
        },
    )
    assert saved["success"] is True
    stored = json.loads(settings_registry._get_config_file_path("newznab_config").read_text())
    assert stored["NEWZNAB_API_KEY"] == "plain-secret"
    assert stored["NEWZNAB_INDEXERS"][0]["api_key"] == "row-secret"


def test_new_discovery_url_with_blank_client_secret_is_not_saved(settings_dir):
    """The client secret belongs to the provider it was entered for."""
    import shelfmark.config.security  # noqa: F401 - registers the tab

    stored = {
        "OIDC_DISCOVERY_URL": "https://id.example/.well-known/openid-configuration",
        "OIDC_CLIENT_SECRET": "stored-secret",
    }
    _store("security", stored)
    new_url = "https://other.example/.well-known/openid-configuration"

    result = update_settings("security", {"OIDC_DISCOVERY_URL": new_url, "OIDC_CLIENT_SECRET": ""})

    assert result["success"] is False
    assert "Client Secret" in result["message"]
    assert _saved_file("security")["OIDC_DISCOVERY_URL"] == stored["OIDC_DISCOVERY_URL"]

    result = update_settings(
        "security", {"OIDC_DISCOVERY_URL": new_url, "OIDC_CLIENT_SECRET": "new-secret"}
    )

    assert result["success"] is True
    assert _saved_file("security")["OIDC_CLIENT_SECRET"] == "new-secret"


def test_a_null_password_removes_the_saved_one(settings_dir):
    result = update_settings("prowlarr_config", {"PROWLARR_API_KEY": None})

    assert result["success"] is True
    assert _saved_file("prowlarr_config")["PROWLARR_API_KEY"] == ""
    assert config.get("PROWLARR_API_KEY", "") == ""


def test_a_removed_key_does_not_hold_back_a_new_address(settings_dir):
    """Nothing is left to follow the address, so it saves in one go."""
    result = update_settings("prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": None})

    assert result["success"] is True
    assert _saved_file("prowlarr_config")["PROWLARR_URL"] == NEW_URL
    assert _saved_file("prowlarr_config")["PROWLARR_API_KEY"] == ""


def test_the_api_says_only_whether_a_password_is_saved(settings_dir):
    def _key_field():
        """The serialized Prowlarr key field, as the browser receives it."""
        tab = settings_registry.serialize_tab(settings_registry.get_settings_tab("prowlarr_config"))
        return next(field for field in tab["fields"] if field["key"] == "PROWLARR_API_KEY")

    assert (_key_field()["hasValue"], _key_field()["value"]) == (True, "")

    update_settings("prowlarr_config", {"PROWLARR_API_KEY": None})

    assert _key_field()["hasValue"] is False


def test_a_test_waits_while_a_removal_is_not_saved(monkeypatch, settings_dir):
    """The callback reads a blank secret as the saved one, so it must not run yet."""
    tab = settings_registry.get_settings_tab("prowlarr_config")
    button = next(field for field in tab.fields if field.key == "test_prowlarr")
    calls: list[object] = []
    monkeypatch.setattr(
        button, "callback", lambda current_values=None: calls.append(current_values)
    )

    result = settings_registry.execute_action(
        "prowlarr_config", "test_prowlarr", {"PROWLARR_API_KEY": None}
    )

    assert result["success"] is False
    assert "Save before testing" in result["message"]
    assert calls == []
