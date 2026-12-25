"""Table cells that hold a secret are masked on read and restored only from its row."""

from __future__ import annotations

from importlib import import_module
from itertools import product
from urllib.parse import unquote, urlsplit

import pytest
from requests.models import PreparedRequest

from shelfmark.core.settings_registry import (
    ActionButton,
    TableField,
    execute_action,
    get_all_settings_tabs,
    get_settings_tab,
    iter_value_fields,
    serialize_field,
    update_settings,
)
from shelfmark.core.table_secrets import (
    MASK,
    CredentialUrlColumn,
    SecretColumn,
    mask_credential_url,
    mask_table_value,
    restore_table_value,
    stored_table_secrets,
)
from shelfmark.release_sources.newznab.api import NewznabClient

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


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _field(key: str) -> TableField:
    for tab in get_all_settings_tabs():
        for settings_field in iter_value_fields(tab):
            if settings_field.key == key:
                assert isinstance(settings_field, TableField)
                return settings_field
    raise AssertionError(f"{key} is not a registered table")


def _install_stored(monkeypatch, stored: dict[str, object]) -> None:
    """Answer every settings read from a fixed dict, the way a saved file would."""
    from shelfmark.core import settings_registry

    def _fake_get_setting_value(field, tab_name):
        if field.key in stored:
            return stored[field.key]
        return field.default

    monkeypatch.setattr(settings_registry, "get_setting_value", _fake_get_setting_value)
    monkeypatch.setattr(settings_registry, "is_value_from_env", lambda _field: False)


def _install_save_recorder(monkeypatch) -> dict[str, dict[str, object]]:
    """Capture what update_settings hands to save_config_file, one entry per tab."""
    from shelfmark.core import settings_registry
    from shelfmark.core.config import config as config_obj
    from shelfmark.download import network

    saved: dict[str, dict[str, object]] = {}

    def _fake_save(tab_name, values):
        saved[tab_name] = values
        return True

    monkeypatch.setattr(settings_registry, "save_config_file", _fake_save)
    monkeypatch.setattr(config_obj, "refresh", lambda **_kwargs: None)
    # The post-save hook writes the process's proxy variables; these tests are not
    # about that, and the host environment's NO_PROXY would leak into other tests.
    monkeypatch.setattr(network, "apply_proxy_environment", lambda: None)
    return saved


# --------------------------------------------------------------------------- #
# a. Masking a credential URL
# --------------------------------------------------------------------------- #

# (URL, its credential strings, the masked URL the read endpoint returns).
MASK_CASES = [
    (
        "tgram://123456:AAHfake-bot-token/987654321",
        ["123456:AAHfake-bot-token"],
        "tgram://(removed)/987654321",
    ),
    (
        "ntfys://someuser:s3cretpass@ntfy.sh/shelfmark",
        ["s3cretpass"],
        "ntfys://someuser:(removed)@ntfy.sh/shelfmark",
    ),
    (
        "discord://1234567890/AbCdEfToken",
        ["1234567890", "AbCdEfToken"],
        "discord://(removed)/(removed)",
    ),
    (
        "slack://TokenAAA/TokenBBB/TokenCCC",
        ["TokenAAA", "TokenBBB", "TokenCCC"],
        "slack://(removed)/(removed)/(removed)",
    ),
    (
        "gotify://gotify.example.com/G0tifyT0ken",
        ["G0tifyT0ken"],
        "gotify://gotify.example.com/(removed)",
    ),
    (
        "pover://user@PushoverT0ken@pushover",
        ["user", "PushoverT0ken"],
        "pover://(removed)@(removed)@pushover",
    ),
    (
        "mailtos://user:MailPass@gmail.com",
        ["MailPass"],
        "mailtos://user:(removed)@gmail.com",
    ),
]


@pytest.mark.parametrize(("url", "secrets", "expected"), MASK_CASES)
def test_mask_credential_url_hides_every_secret_part(url, secrets, expected):
    """Apprise reports which parts are secret, including a token kept in the host."""
    masked = mask_credential_url(url)

    for secret in secrets:
        assert secret.lower() not in masked.lower()
    # The scheme survives and the non-secret parts stay readable.
    assert masked == expected
    assert masked.startswith(url.split("://", 1)[0] + "://")


@pytest.mark.parametrize(("url", "secrets", "expected"), MASK_CASES)
def test_mask_credential_url_is_deterministic(url, secrets, expected):
    assert mask_credential_url(url) == mask_credential_url(url) == expected


@pytest.mark.parametrize("url", ["ntfys://ntfy.sh/shelfmark", "ntfys://ntfy.sh/{User}"])
def test_credential_free_url_comes_back_unchanged(url):
    """A public topic and a placeholder path carry nothing to hide."""
    assert mask_credential_url(url) == url


@pytest.mark.parametrize("url", ["not a url", "ftp://example.com/shelfmark"])
def test_unparseable_or_rejected_url_is_fully_masked(url):
    """A URL Apprise cannot check cannot be partially masked, so nothing is shown."""
    masked = mask_credential_url(url)

    assert "example.com" not in masked
    assert masked.endswith(MASK)


def test_a_secret_encoded_differently_is_fully_masked():
    """An encoded form the plain replacement misses must not leave a partial mask."""
    url = "json://user:pass%2bword@host.example/shelfmark"

    masked = mask_credential_url(url)

    assert masked == f"json://{MASK}"
    assert "pass" not in masked.lower()


def test_missing_apprise_masks_the_whole_url(monkeypatch):
    """Without the library the secret parts are unknown, so the URL is hidden."""
    from shelfmark.core import table_secrets

    monkeypatch.setattr(table_secrets, "_apprise_module", lambda: None)

    assert mask_credential_url("discord://1234567890/AbCdEfToken") == f"discord://{MASK}"


def test_mask_credential_url_never_raises(monkeypatch):
    """A broken plugin must not break the settings read, and is really asked."""
    from shelfmark.core import table_secrets

    calls: list[str] = []

    class _Broken:
        @staticmethod
        def instantiate(url):
            calls.append(url)
            raise RuntimeError("plugin exploded")

    class _BrokenAppriseModule:
        Apprise = _Broken

    monkeypatch.setattr(table_secrets, "_apprise_module", lambda: _BrokenAppriseModule)

    assert mask_credential_url("discord://1234567890/AbCdEfToken") == f"discord://{MASK}"
    assert calls == ["discord://1234567890/AbCdEfToken"]


def test_mask_table_value_returns_new_rows():
    """The live config object must never be edited in place."""
    rows = [
        {"name": "Geek", "url": "https://api.nzbgeek.info", "api_key": "stored-key"},
    ]

    masked = mask_table_value(_cells("NEWZNAB_INDEXERS"), rows)

    assert masked == [
        {
            "name": "Geek",
            "url": "https://api.nzbgeek.info",
            "api_key": "",
            "_hasSavedSecret": True,
        }
    ]
    assert rows[0]["api_key"] == "stored-key"
    assert masked is not rows and masked[0] is not rows[0]


def test_mask_table_value_ignores_other_and_non_list_values():
    assert mask_table_value(_cells("SOME_OTHER_TABLE"), [{"api_key": "x"}]) == [{"api_key": "x"}]
    assert mask_table_value(_cells("NEWZNAB_INDEXERS"), None) is None
    assert mask_table_value(_cells("NEWZNAB_INDEXERS"), "text") == "text"


# --------------------------------------------------------------------------- #
# b. Reading a tab
# --------------------------------------------------------------------------- #


def test_serialize_newznab_table_blanks_the_api_key(monkeypatch):
    stored = [{"name": "NZBGeek", "url": "https://api.nzbgeek.info", "api_key": "stored-key"}]
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": stored})

    serialized = serialize_field(_field("NEWZNAB_INDEXERS"), "newznab_config", include_value=True)

    assert serialized["value"] == [
        {
            "name": "NZBGeek",
            "url": "https://api.nzbgeek.info",
            "api_key": "",
            "_hasSavedSecret": True,
        }
    ]
    assert stored[0]["api_key"] == "stored-key"


def test_serialize_notification_routes_masks_the_credentials(monkeypatch):
    stored = [
        {"event": ["all"], "url": "discord://1234567890/AbCdEfToken"},
        {"event": ["request_created"], "url": "ntfys://ntfy.sh/shelfmark"},
    ]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})

    serialized = serialize_field(
        _field("ADMIN_NOTIFICATION_ROUTES"), "notifications", include_value=True
    )

    assert serialized["value"] == [
        {"event": ["all"], "url": "discord://(removed)/(removed)"},
        {"event": ["request_created"], "url": "ntfys://ntfy.sh/shelfmark"},
    ]
    assert stored[0]["url"] == "discord://1234567890/AbCdEfToken"


# --------------------------------------------------------------------------- #
# c. Saving the Newznab table
# --------------------------------------------------------------------------- #

STORED_INDEXERS = [
    {"name": "Geek", "url": "https://api.nzbgeek.info", "api_key": "geek-key"},
    {"name": "Dog", "url": "https://api.dognzb.cr", "api_key": "dog-key"},
]


def _saved_indexers(monkeypatch, incoming):
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(row) for row in STORED_INDEXERS]})
    saved = _install_save_recorder(monkeypatch)

    result = update_settings("newznab_config", {"NEWZNAB_INDEXERS": incoming})

    return result, saved.get("newznab_config", {}).get("NEWZNAB_INDEXERS")


def test_unchanged_rows_with_blank_keys_keep_their_stored_keys(monkeypatch):
    incoming = [{**row, "api_key": ""} for row in STORED_INDEXERS]

    result, saved = _saved_indexers(monkeypatch, incoming)

    assert result["success"] is True
    assert saved == STORED_INDEXERS


def test_changed_url_with_a_blank_key_is_saved_without_a_key(monkeypatch):
    incoming = [
        {**STORED_INDEXERS[0], "api_key": ""},
        {**STORED_INDEXERS[1], "url": "https://new.dognzb.example", "api_key": ""},
    ]

    result, saved = _saved_indexers(monkeypatch, incoming)

    assert result["success"] is True
    assert saved == [
        STORED_INDEXERS[0],
        {"name": "Dog", "url": "https://new.dognzb.example", "api_key": ""},
    ]


def test_a_typed_key_wins_over_the_stored_one(monkeypatch):
    incoming = [{**STORED_INDEXERS[0], "api_key": "typed-key"}, STORED_INDEXERS[1]]

    result, saved = _saved_indexers(monkeypatch, incoming)

    assert result["success"] is True
    assert saved[0]["api_key"] == "typed-key"


def test_renaming_a_row_keeps_its_key(monkeypatch):
    incoming = [{**STORED_INDEXERS[0], "name": "Renamed", "api_key": ""}, STORED_INDEXERS[1]]

    result, saved = _saved_indexers(monkeypatch, incoming)

    assert result["success"] is True
    assert saved[0]["name"] == "Renamed"
    assert saved[0]["api_key"] == "geek-key"


def test_deleting_the_first_row_keeps_the_second_rows_key(monkeypatch):
    incoming = [{**STORED_INDEXERS[1], "api_key": ""}]

    result, saved = _saved_indexers(monkeypatch, incoming)

    assert result["success"] is True
    assert saved == [STORED_INDEXERS[1]]


# --------------------------------------------------------------------------- #
# d. An address used by more than one saved indexer
# --------------------------------------------------------------------------- #

STORED_DUPLICATE_URL = [
    {"name": "One", "url": "https://api.same.example", "api_key": "key-one"},
    {"name": "Two", "url": "https://api.same.example", "api_key": "key-two"},
]


def test_renaming_a_shared_address_indexer_is_refused(monkeypatch):
    """With two keys on one address, a name that matches no saved row is a guess."""
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(r) for r in STORED_DUPLICATE_URL]})
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "newznab_config",
        {
            "NEWZNAB_INDEXERS": [
                {"name": "Renamed", "url": "https://api.same.example", "api_key": ""},
                {**STORED_DUPLICATE_URL[1], "api_key": ""},
            ]
        },
    )

    assert result["success"] is False
    assert "Renamed" in result["message"]
    assert "more than one saved indexer" in result["message"]
    assert saved == {}


def test_deleting_the_first_shared_address_row_keeps_the_others_key(monkeypatch):
    """One row left at that address: the name says which saved key belongs to it."""
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(r) for r in STORED_DUPLICATE_URL]})
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "newznab_config",
        {"NEWZNAB_INDEXERS": [{**STORED_DUPLICATE_URL[1], "api_key": ""}]},
    )

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"] == [STORED_DUPLICATE_URL[1]]


def test_unchanged_duplicate_rows_keep_their_own_keys(monkeypatch):
    """An untouched save keeps every row's key, even at a shared address."""
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(r) for r in STORED_DUPLICATE_URL]})
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "newznab_config",
        {"NEWZNAB_INDEXERS": [{**row, "api_key": ""} for row in STORED_DUPLICATE_URL]},
    )

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"] == STORED_DUPLICATE_URL


# --------------------------------------------------------------------------- #
# e. Testing the Newznab indexers
# --------------------------------------------------------------------------- #


class _NewznabRecorder:
    """Stand-in for NewznabClient that records what it is asked to test."""

    def __init__(self, monkeypatch):
        self.built: list[tuple[str, str]] = []
        self.result: tuple[bool, str] = (True, "Connected")
        self.raises: Exception | None = None
        recorder = self

        class _Client:
            def __init__(self, url: str, api_key: str) -> None:
                recorder.built.append((url, api_key))

            def test_connection(self) -> tuple[bool, str]:
                if recorder.raises is not None:
                    raise recorder.raises
                return recorder.result

        monkeypatch.setattr("shelfmark.release_sources.newznab.api.NewznabClient", _Client)


def test_blank_key_on_an_unchanged_row_tests_with_the_stored_key(monkeypatch):
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(row) for row in STORED_INDEXERS]})
    recorder = _NewznabRecorder(monkeypatch)

    result = execute_action(
        "newznab_config",
        "test_newznab",
        {"NEWZNAB_INDEXERS": [{**row, "api_key": ""} for row in STORED_INDEXERS]},
    )

    assert result["success"] is True
    assert [key for _, key in recorder.built] == ["geek-key", "dog-key"]


def test_blank_key_on_a_new_url_tests_without_a_key(monkeypatch):
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(row) for row in STORED_INDEXERS]})
    recorder = _NewznabRecorder(monkeypatch)

    execute_action(
        "newznab_config",
        "test_newznab",
        {
            "NEWZNAB_INDEXERS": [
                {**STORED_INDEXERS[0], "api_key": ""},
                {**STORED_INDEXERS[1], "url": "https://new.dognzb.example", "api_key": ""},
            ]
        },
    )

    assert recorder.built[1][1] == ""


@pytest.mark.parametrize("as_exception", [False, True])
def test_test_result_never_echoes_the_stored_key(monkeypatch, as_exception):
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(row) for row in STORED_INDEXERS]})
    recorder = _NewznabRecorder(monkeypatch)
    if as_exception:
        recorder.raises = RuntimeError("refused: key geek-key is invalid")
    else:
        recorder.result = (False, "Connection failed: key geek-key is invalid")

    result = execute_action(
        "newznab_config",
        "test_newznab",
        {"NEWZNAB_INDEXERS": [{**row, "api_key": ""} for row in STORED_INDEXERS]},
    )

    assert result["success"] is False
    assert "geek-key" not in result["message"]
    assert all("geek-key" not in detail for detail in result["details"])
    assert any(MASK in detail for detail in result["details"])


def test_result_message_and_details_are_scrubbed(monkeypatch):
    """The callback's own message can quote a stored key, so it is scrubbed too."""
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(row) for row in STORED_INDEXERS]})
    tab = get_settings_tab("newznab_config")
    assert tab is not None
    action = next(
        field
        for field in tab.fields
        if isinstance(field, ActionButton) and field.key == "test_newznab"
    )

    def _quote(*, current_values):
        # The request omits the table, so the callback gets the snapshot.
        assert [row["api_key"] for row in current_values["NEWZNAB_INDEXERS"]] == [
            "geek-key",
            "dog-key",
        ]
        return {
            "success": False,
            "message": "key geek-key was refused",
            "details": ["https://api.nzbgeek.info?apikey=geek-key"],
        }

    monkeypatch.setattr(action, "callback", _quote)

    result = execute_action("newznab_config", "test_newznab", {})

    assert result["message"] == "key (removed) was refused"
    assert result["details"] == ["https://api.nzbgeek.info?apikey=(removed)"]


def test_action_exception_is_scrubbed(monkeypatch):
    """An exception out of the callback is a result too, and can quote the URL."""
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(row) for row in STORED_INDEXERS]})
    tab = get_settings_tab("newznab_config")
    assert tab is not None
    action = next(
        field
        for field in tab.fields
        if isinstance(field, ActionButton) and field.key == "test_newznab"
    )

    def _explode(**_kwargs):
        raise RuntimeError("request to api.nzbgeek.info failed with key geek-key")

    monkeypatch.setattr(action, "callback", _explode)

    result = execute_action("newznab_config", "test_newznab", {})

    assert result["success"] is False
    assert "geek-key" not in result["message"]
    assert MASK in result["message"]


# --------------------------------------------------------------------------- #
# f. Saving notification routes
# --------------------------------------------------------------------------- #

STORED_ROUTES = [
    {"event": ["all"], "url": "discord://1234567890/AbCdEfToken"},
    {"event": ["request_created"], "url": "ntfys://someuser:s3cretpass@ntfy.sh/shelfmark"},
]


def _saved_routes(monkeypatch, incoming, stored=None):
    routes = [dict(row) for row in (stored or STORED_ROUTES)]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": routes})
    saved = _install_save_recorder(monkeypatch)

    result = update_settings("notifications", {"ADMIN_NOTIFICATION_ROUTES": incoming})

    return result, saved


def test_masked_route_with_edited_events_keeps_its_stored_url(monkeypatch):
    incoming = [
        {"event": ["download_complete"], "url": mask_credential_url(STORED_ROUTES[0]["url"])},
        {"event": ["request_created"], "url": mask_credential_url(STORED_ROUTES[1]["url"])},
    ]

    result, saved = _saved_routes(monkeypatch, incoming)

    rows = saved["notifications"]["ADMIN_NOTIFICATION_ROUTES"]
    assert result["success"] is True
    assert [row["url"] for row in rows] == [row["url"] for row in STORED_ROUTES]
    assert rows[0]["event"] == ["download_complete"]


def test_masked_route_with_an_edited_visible_part_is_refused(monkeypatch):
    incoming = [
        {"event": ["all"], "url": mask_credential_url(STORED_ROUTES[0]["url"])},
        {"event": ["all"], "url": "discord://9999999999/(removed)"},
    ]

    result, saved = _saved_routes(monkeypatch, incoming)

    assert result["success"] is False
    assert "Route 2" in result["message"]
    assert saved == {}
    assert "AbCdEfToken" not in result["message"]
    assert "1234567890" not in result["message"]


def test_typed_route_is_saved_as_typed(monkeypatch):
    incoming = [{"event": ["all"], "url": "ntfys://ntfy.sh/newtopic"}]

    result, saved = _saved_routes(monkeypatch, incoming)

    assert result["success"] is True
    assert saved["notifications"]["ADMIN_NOTIFICATION_ROUTES"] == incoming


def test_identical_masks_keep_their_own_urls_when_unchanged(monkeypatch):
    stored = [
        {"event": ["all"], "url": "discord://1111111111/TokenAAA"},
        {"event": ["download_failed"], "url": "discord://2222222222/TokenBBB"},
    ]
    incoming = [{**row, "url": mask_credential_url(row["url"])} for row in stored]

    result, saved = _saved_routes(monkeypatch, incoming, stored=stored)

    rows = saved["notifications"]["ADMIN_NOTIFICATION_ROUTES"]
    assert result["success"] is True
    assert [row["url"] for row in rows] == [row["url"] for row in stored]


def test_identical_masks_after_a_deletion_keep_the_remaining_url(monkeypatch):
    """With different events the remaining route says which saved URL it is."""
    stored = [
        {"event": ["all"], "url": "discord://1111111111/TokenAAA"},
        {"event": ["download_failed"], "url": "discord://2222222222/TokenBBB"},
    ]
    incoming = [{"event": ["download_failed"], "url": mask_credential_url(stored[1]["url"])}]

    result, saved = _saved_routes(monkeypatch, incoming, stored=stored)

    rows = saved["notifications"]["ADMIN_NOTIFICATION_ROUTES"]
    assert result["success"] is True
    assert [row["url"] for row in rows] == [stored[1]["url"]]


def test_identical_masks_with_equal_events_after_a_deletion_are_refused(monkeypatch):
    """With equal events the remaining route cannot say which saved URL it is."""
    stored = [
        {"event": ["all"], "url": "discord://1111111111/TokenAAA"},
        {"event": ["all"], "url": "discord://2222222222/TokenBBB"},
    ]
    incoming = [{"event": ["all"], "url": mask_credential_url(stored[1]["url"])}]

    result, saved = _saved_routes(monkeypatch, incoming, stored=stored)

    assert result["success"] is False
    assert "Route 1" in result["message"]
    assert saved == {}
    assert "TokenAAA" not in result["message"]
    assert "TokenBBB" not in result["message"]


# --------------------------------------------------------------------------- #
# g. Testing notification routes
# --------------------------------------------------------------------------- #


def _install_route_sender(monkeypatch, result=None):
    from shelfmark.config import notifications_settings

    sent: list[list[str]] = []

    def _fake_send(urls, **kwargs):
        del kwargs
        sent.append(list(urls))
        return result or {"success": True, "message": "Test notification sent"}

    monkeypatch.setattr(notifications_settings, "send_test_notification", _fake_send)
    return sent


def test_unchanged_masked_routes_are_sent_to_the_stored_urls(monkeypatch):
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": [dict(r) for r in STORED_ROUTES]})
    sent = _install_route_sender(monkeypatch)
    incoming = [{**row, "url": mask_credential_url(row["url"])} for row in STORED_ROUTES]

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["success"] is True
    assert sent == [[row["url"] for row in STORED_ROUTES]]


def test_unmatched_masked_route_is_not_sent(monkeypatch):
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": [dict(r) for r in STORED_ROUTES]})
    sent = _install_route_sender(monkeypatch)
    incoming = [
        {**STORED_ROUTES[0], "url": "discord://9999999999/(removed)"},
        {**STORED_ROUTES[1], "url": mask_credential_url(STORED_ROUTES[1]["url"])},
    ]

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["success"] is False
    assert "Route 1" in result["message"]
    assert sent == []


def test_route_failure_detail_never_echoes_the_stored_url(monkeypatch):
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": [dict(r) for r in STORED_ROUTES]})
    _install_route_sender(
        monkeypatch,
        result={
            "success": False,
            "message": "One or more routes failed",
            "details": [f"discord: 401 for {STORED_ROUTES[0]['url']}"],
        },
    )
    incoming = [{**row, "url": mask_credential_url(row["url"])} for row in STORED_ROUTES]

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["success"] is False
    assert result["details"] == ["discord: 401 for discord://(removed)/(removed)"]


# --------------------------------------------------------------------------- #
# i. Apprise custom header, query and payload parameters
# --------------------------------------------------------------------------- #

# Apprise reads ?+Name=value as a header, ?-name=value as a GET argument and
# ?:name=value as a payload field, and prints all three in its privacy URL.
CUSTOM_PARAM_URLS = [
    ("json://example.com/hook?+Authorization=Bearer%20SUPERSECRET", "Bearer SUPERSECRET"),
    ("jsons://user:pw1@example.com/hook?+X-Api-Key=SECRET2", "SECRET2"),
    ("xml://example.com/x?-apikey=SECRET3", "SECRET3"),
    ("form://example.com/f?:token=SECRET4", "SECRET4"),
]


@pytest.mark.parametrize(("url", "secret"), CUSTOM_PARAM_URLS)
def test_custom_param_value_is_masked(url, secret):
    """A value Apprise prints verbatim is a secret even though both URLs agree on it."""
    masked = mask_credential_url(url)

    assert secret.lower() not in masked.lower()
    assert secret.lower() not in unquote(masked).lower()
    assert MASK in masked
    assert secret in stored_table_secrets(_cells("ADMIN_NOTIFICATION_ROUTES"), [{"url": url}])


def test_serialize_hides_a_custom_authorization_header(monkeypatch):
    url, secret = CUSTOM_PARAM_URLS[0]
    stored = [{"event": ["all"], "url": url}]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})

    serialized = serialize_field(
        _field("ADMIN_NOTIFICATION_ROUTES"), "notifications", include_value=True
    )

    masked = serialized["value"][0]["url"]
    assert secret not in masked
    assert "Bearer" not in masked
    assert stored[0]["url"] == url


@pytest.mark.parametrize(("url", "_secret"), CUSTOM_PARAM_URLS)
def test_unchanged_masked_custom_param_route_is_restored(monkeypatch, url, _secret):
    stored = [{"event": ["all"], "url": url}]

    result, saved = _saved_routes(
        monkeypatch,
        [{"event": ["all"], "url": mask_credential_url(url)}],
        stored=stored,
    )

    assert result["success"] is True
    assert saved["notifications"]["ADMIN_NOTIFICATION_ROUTES"][0]["url"] == url


# --------------------------------------------------------------------------- #
# j. Encoded secret forms in a Test result
# --------------------------------------------------------------------------- #

STORED_ENCODED_ROUTES = [
    {"event": ["all"], "url": "json://user:pa%40ss@example.com/hook"},
    {"event": ["all"], "url": "json://example.com/hook?+X-Path=aaaa/bbbb"},
]


# A client quotes the URL it prepared, so a secret comes back raw or encoded,
# with the hex digits in either case.
SECRET_FORMS = ["pa@ss", "pa%40ss", "aaaa/bbbb", "aaaa%2Fbbbb", "aaaa%2fbbbb"]


@pytest.mark.parametrize("secret_form", SECRET_FORMS)
def test_scrub_removes_raw_and_encoded_secret_forms(monkeypatch, secret_form):
    _install_stored(
        monkeypatch,
        {"ADMIN_NOTIFICATION_ROUTES": [dict(row) for row in STORED_ENCODED_ROUTES]},
    )
    _install_route_sender(
        monkeypatch,
        result={
            "success": False,
            "message": f"route failed: {secret_form}",
            "details": [secret_form],
        },
    )
    incoming = [{**row, "url": mask_credential_url(row["url"])} for row in STORED_ENCODED_ROUTES]

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["message"] == "route failed: (removed)"
    assert result["details"] == ["(removed)"]


# A space in a secret comes back raw, as %20 or as + in a prepared query
# parameter, so all three forms have to be scrubbed.
SPACE_FORMS = ["ab cd", "ab%20cd", "ab+cd"]
SPACE_HEADER_FORMS = ["Bearer SUPERSECRET", "Bearer%20SUPERSECRET", "Bearer+SUPERSECRET"]

STORED_SPACE_KEY_INDEXERS = [
    {"name": "Space", "url": "https://api.nzbgeek.info", "api_key": "ab cd"},
]
STORED_SPACE_HEADER_ROUTE = {
    "event": ["all"],
    "url": "json://example.com/hook?+Authorization=Bearer%20SUPERSECRET",
}


def _install_config_get(monkeypatch, stored):
    """Answer config reads from the same dict, for a callback that reads saved values."""
    from shelfmark.core.config import config as config_obj

    monkeypatch.setattr(
        config_obj, "get", lambda key, default=None, user_id=None: stored.get(key, default)
    )


@pytest.mark.parametrize("secret_form", SPACE_HEADER_FORMS)
def test_scrub_removes_the_plus_encoded_form_of_a_route_header(monkeypatch, secret_form):
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": [dict(STORED_SPACE_HEADER_ROUTE)]})
    _install_route_sender(
        monkeypatch,
        result={
            "success": False,
            "message": f"route failed: {secret_form}",
            "details": [secret_form],
        },
    )
    incoming = [
        {
            "event": ["all"],
            "url": mask_credential_url(STORED_SPACE_HEADER_ROUTE["url"]),
        }
    ]

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["message"] == "route failed: (removed)"
    assert result["details"] == ["(removed)"]


@pytest.mark.parametrize("secret_form", SPACE_FORMS)
def test_scrub_removes_the_plus_encoded_form_of_a_newznab_key(monkeypatch, secret_form):
    _install_stored(
        monkeypatch, {"NEWZNAB_INDEXERS": [dict(row) for row in STORED_SPACE_KEY_INDEXERS]}
    )
    tab = get_settings_tab("newznab_config")
    assert tab is not None
    action = next(
        field
        for field in tab.fields
        if isinstance(field, ActionButton) and field.key == "test_newznab"
    )

    def _quote(*, current_values):
        # The request omits the table, so the callback gets the snapshot.
        assert current_values["NEWZNAB_INDEXERS"][0]["api_key"] == "ab cd"
        return {
            "success": False,
            "message": f"key {secret_form} refused",
            "details": [f"apikey={secret_form}"],
        }

    monkeypatch.setattr(action, "callback", _quote)

    result = execute_action("newznab_config", "test_newznab", {})

    assert result["message"] == "key (removed) refused"
    assert result["details"] == ["apikey=(removed)"]


def test_newznab_test_result_scrubs_the_plus_encoded_key(monkeypatch):
    """The end-to-end path: a client error quoting requests' apikey=ab+cd form."""
    stored = {"NEWZNAB_INDEXERS": [dict(row) for row in STORED_SPACE_KEY_INDEXERS]}
    _install_stored(monkeypatch, stored)
    _install_config_get(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)
    recorder.result = (False, "request to https://api.example/api?t=caps&apikey=ab+cd failed")

    result = execute_action("newznab_config", "test_newznab", {})

    assert result["success"] is False
    assert "ab+cd" not in result["details"][0]
    assert "(removed)" in result["details"][0]


def test_stored_keys_are_stripped_for_scrubbing():
    """The Newznab source trims the cell, so the scrub list holds the trimmed key."""
    secrets = stored_table_secrets(
        _cells("NEWZNAB_INDEXERS"),
        [{"name": "S", "url": "https://x.example", "api_key": " kA "}],
    )
    blank = stored_table_secrets(
        _cells("NEWZNAB_INDEXERS"),
        [{"name": "S", "url": "https://x.example", "api_key": "  "}],
    )

    assert secrets == ["kA"]
    assert blank == []


def test_newznab_test_result_scrubs_the_stripped_key(monkeypatch):
    """The key is sent trimmed, so a client quoting it must not pass the raw cell."""
    stored = {
        "NEWZNAB_INDEXERS": [{"name": "Padded", "url": "https://x.example", "api_key": " kA "}]
    }
    _install_stored(monkeypatch, stored)
    _install_config_get(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)
    recorder.result = (False, "request to https://x.example/api?t=caps&apikey=kA failed")

    result = execute_action("newznab_config", "test_newznab", {})

    assert result["success"] is False
    assert "kA" not in result["message"]
    assert all("kA" not in detail for detail in result["details"])
    assert "(removed)" in result["details"][0]


def test_a_whitespace_only_key_does_not_touch_the_result_text(monkeypatch):
    """A stored blank key is not a secret, so ordinary spaces stay as they are."""
    stored = {"NEWZNAB_INDEXERS": [{"name": "Blank", "url": "https://x.example", "api_key": " "}]}
    _install_stored(monkeypatch, stored)
    _install_config_get(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)
    recorder.result = (False, "no key was sent")

    result = execute_action("newznab_config", "test_newznab", {})

    assert result["success"] is False
    assert result["message"] == "One or more Newznab indexers failed"
    assert result["details"] == ["Blank: no key was sent"]


# --------------------------------------------------------------------------- #
# k. A route table sent as a single row object
# --------------------------------------------------------------------------- #

STORED_TGRAM_ROUTE = {"event": ["all"], "url": "tgram://123456:AAHsecret/987654321"}


def test_dict_route_body_is_restored(monkeypatch):
    """The notifications handler accepts one dict as one route, so a masked dict is restored."""
    stored = [dict(STORED_TGRAM_ROUTE)]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "notifications",
        {
            "ADMIN_NOTIFICATION_ROUTES": {
                "event": ["all"],
                "url": mask_credential_url(STORED_TGRAM_ROUTE["url"]),
            }
        },
    )

    assert result["success"] is True
    assert saved["notifications"]["ADMIN_NOTIFICATION_ROUTES"] == stored


def test_unmatched_dict_route_body_is_refused(monkeypatch):
    stored = [dict(STORED_TGRAM_ROUTE)]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "notifications",
        {"ADMIN_NOTIFICATION_ROUTES": {"event": ["all"], "url": "tgram://(removed)/999999999"}},
    )

    assert result["success"] is False
    assert "Route 1" in result["message"]
    assert saved == {}


# --------------------------------------------------------------------------- #
# Scratch helpers for restore_table_value, kept close to the save cases
# --------------------------------------------------------------------------- #


def test_restore_table_value_passes_through_other_keys_and_non_lists():
    assert restore_table_value(_cells("SOME_OTHER_TABLE"), [{"a": 1}], []) == ([{"a": 1}], None)
    assert restore_table_value(_cells("NEWZNAB_INDEXERS"), "text", []) == ("text", None)
    assert restore_table_value(_cells("NEWZNAB_INDEXERS"), {"url": "https://x"}, []) == (
        {"url": "https://x"},
        None,
    )
    assert restore_table_value(_cells("ADMIN_NOTIFICATION_ROUTES"), "text", []) == ("text", None)


def test_stored_table_secrets_lists_keys_and_url_credentials():
    secrets = stored_table_secrets(
        _cells("ADMIN_NOTIFICATION_ROUTES"),
        [
            {"event": ["all"], "url": "discord://1234567890/AbCdEfToken"},
            {"event": ["all"], "url": "ntfys://ntfy.sh/shelfmark"},
        ],
    )

    assert secrets == ["1234567890", "AbCdEfToken"]


# --------------------------------------------------------------------------- #
# h. Coverage of the declarations
# --------------------------------------------------------------------------- #


def _column_keys(field: TableField) -> list[str]:
    columns = field.columns() if callable(field.columns) else field.columns
    return [column["key"] for column in columns]


def _table_fields() -> list[TableField]:
    return [
        settings_field
        for tab in get_all_settings_tabs()
        for settings_field in iter_value_fields(tab)
        if isinstance(settings_field, TableField)
    ]


def _cells(key: str) -> SecretColumn | CredentialUrlColumn | None:
    """The secret column a registered table declares, None for any other key."""
    return next((field.secret_cells for field in _table_fields() if field.key == key), None)


def test_every_password_column_is_declared():
    """Every password-type column of a table must be declared, and only that one."""
    for field in _table_fields():
        columns = field.columns() if callable(field.columns) else field.columns
        password_columns = {column["key"] for column in columns if column.get("type") == "password"}
        if isinstance(field.secret_cells, SecretColumn):
            assert password_columns == {field.secret_cells.column}, field.key
        else:
            assert password_columns == set(), field.key


def test_declared_columns_exist():
    declared = [field for field in _table_fields() if field.secret_cells is not None]

    assert {field.key for field in declared} == {
        "NEWZNAB_INDEXERS",
        "ADMIN_NOTIFICATION_ROUTES",
        "USER_NOTIFICATION_ROUTES",
    }
    for field in declared:
        cells = field.secret_cells
        wanted = {cells.column}
        if isinstance(cells, SecretColumn):
            wanted.add(cells.address)
        assert wanted <= set(_column_keys(field)), field.key


# --------------------------------------------------------------------------- #
# l. Rows that share an address or a mask
# --------------------------------------------------------------------------- #

SAME_ADDRESS_INDEXERS = [
    {"name": "A", "url": "https://x.example", "api_key": "kA"},
    {"name": "B", "url": "https://x.example", "api_key": "kB"},
]
KEYED_AND_KEYLESS_INDEXERS = [
    {"name": "K", "url": "https://y.example", "api_key": "kK"},
    {"name": "L", "url": "https://y.example", "api_key": ""},
]
IDENTICAL_INDEXERS = [
    {"name": "Same", "url": "https://z.example", "api_key": "kFirst"},
    {"name": "Same", "url": "https://z.example", "api_key": "kSecond"},
]
IDENTICAL_MASK_ROUTES = [
    {"event": ["all"], "url": "discord://1111111111/TokenAAA"},
    {"event": ["download_failed"], "url": "discord://2222222222/TokenBBB"},
]
EQUAL_EVENT_ROUTES = [
    {"event": ["all"], "url": "discord://1111111111/TokenAAA"},
    {"event": ["all"], "url": "discord://2222222222/TokenBBB"},
]


def _masked_routes(routes):
    return [{**row, "url": mask_credential_url(row["url"])} for row in routes]


def _stored_indexers(monkeypatch, rows):
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": [dict(row) for row in rows]})


def test_reversed_same_address_indexers_keep_their_own_keys(monkeypatch):
    stored = [dict(row) for row in SAME_ADDRESS_INDEXERS]
    _stored_indexers(monkeypatch, stored)
    saved = _install_save_recorder(monkeypatch)
    incoming = [{**row, "api_key": ""} for row in reversed(stored)]

    result = update_settings("newznab_config", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"] == list(reversed(stored))


def test_reversed_same_address_indexers_test_with_their_own_keys(monkeypatch):
    stored = [dict(row) for row in SAME_ADDRESS_INDEXERS]
    _stored_indexers(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)
    incoming = [{**row, "api_key": ""} for row in reversed(stored)]

    result = execute_action("newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is True
    assert [key for _, key in recorder.built] == ["kB", "kA"]


def test_delete_and_add_on_a_shared_address_is_refused(monkeypatch):
    stored = [dict(row) for row in SAME_ADDRESS_INDEXERS]
    _stored_indexers(monkeypatch, stored)
    saved = _install_save_recorder(monkeypatch)
    incoming = [
        {**stored[1], "api_key": ""},
        {"name": "New", "url": "https://x.example", "api_key": ""},
    ]

    result = update_settings("newznab_config", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is False
    assert "New" in result["message"]
    assert saved == {}


def test_delete_and_add_on_a_shared_address_is_not_tested(monkeypatch):
    stored = [dict(row) for row in SAME_ADDRESS_INDEXERS]
    _stored_indexers(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)
    incoming = [
        {**stored[1], "api_key": ""},
        {"name": "New", "url": "https://x.example", "api_key": ""},
    ]

    result = execute_action("newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is False
    assert "New" in result["message"]
    assert recorder.built == []


def test_keyless_row_stays_keyless_after_the_keyed_one_is_deleted(monkeypatch):
    _stored_indexers(monkeypatch, KEYED_AND_KEYLESS_INDEXERS)
    saved = _install_save_recorder(monkeypatch)
    incoming = [{**KEYED_AND_KEYLESS_INDEXERS[1], "api_key": ""}]

    result = update_settings("newznab_config", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"] == [KEYED_AND_KEYLESS_INDEXERS[1]]


def test_keyless_row_is_tested_without_a_key(monkeypatch):
    _stored_indexers(monkeypatch, KEYED_AND_KEYLESS_INDEXERS)
    recorder = _NewznabRecorder(monkeypatch)
    incoming = [{**KEYED_AND_KEYLESS_INDEXERS[1], "api_key": ""}]

    execute_action("newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": incoming})

    assert [key for _, key in recorder.built] == [""]


def test_reversed_identical_mask_routes_keep_their_own_urls(monkeypatch):
    stored = [dict(row) for row in IDENTICAL_MASK_ROUTES]
    incoming = list(reversed(_masked_routes(stored)))

    result, saved = _saved_routes(monkeypatch, incoming, stored=stored)

    rows = saved["notifications"]["ADMIN_NOTIFICATION_ROUTES"]
    assert result["success"] is True
    assert [(row["event"], row["url"]) for row in rows] == [
        (["download_failed"], "discord://2222222222/TokenBBB"),
        (["all"], "discord://1111111111/TokenAAA"),
    ]


def test_reversed_identical_mask_routes_are_sent_to_their_own_urls(monkeypatch):
    stored = [dict(row) for row in IDENTICAL_MASK_ROUTES]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})
    sent = _install_route_sender(monkeypatch)
    incoming = list(reversed(_masked_routes(stored)))

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["success"] is True
    assert sent == [["discord://2222222222/TokenBBB", "discord://1111111111/TokenAAA"]]


def test_renaming_a_shared_address_indexer_is_not_tested(monkeypatch):
    _stored_indexers(monkeypatch, SAME_ADDRESS_INDEXERS)
    recorder = _NewznabRecorder(monkeypatch)
    incoming = [
        {"name": "Renamed", "url": "https://x.example", "api_key": ""},
        {**SAME_ADDRESS_INDEXERS[1], "api_key": ""},
    ]

    result = execute_action("newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is False
    assert "Renamed" in result["message"]
    assert recorder.built == []


def test_editing_an_identical_mask_routes_event_is_refused(monkeypatch):
    stored = [dict(row) for row in IDENTICAL_MASK_ROUTES]
    masked = _masked_routes(stored)
    incoming = [{**masked[0], "event": ["download_complete"]}, masked[1]]

    result, saved = _saved_routes(monkeypatch, incoming, stored=stored)

    assert result["success"] is False
    assert "Route 1" in result["message"]
    assert saved == {}


def test_editing_an_identical_mask_routes_event_is_not_sent(monkeypatch):
    stored = [dict(row) for row in IDENTICAL_MASK_ROUTES]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})
    sent = _install_route_sender(monkeypatch)
    masked = _masked_routes(stored)
    incoming = [{**masked[0], "event": ["download_complete"]}, masked[1]]

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["success"] is False
    assert "Route 1" in result["message"]
    assert sent == []


def test_identical_masks_after_a_deletion_are_not_sent_when_events_match(monkeypatch):
    stored = [dict(row) for row in EQUAL_EVENT_ROUTES]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})
    sent = _install_route_sender(monkeypatch)
    incoming = [_masked_routes(stored)[1]]

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["success"] is False
    assert "Route 1" in result["message"]
    assert sent == []


def test_unchanged_identical_indexers_keep_their_own_keys(monkeypatch):
    """Two rows with the same name and address are told apart by their position."""
    stored = [dict(row) for row in IDENTICAL_INDEXERS]
    _stored_indexers(monkeypatch, stored)
    saved = _install_save_recorder(monkeypatch)
    incoming = [{**row, "api_key": ""} for row in stored]

    result = update_settings("newznab_config", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"] == stored


def test_unchanged_identical_indexers_test_with_their_own_keys(monkeypatch):
    stored = [dict(row) for row in IDENTICAL_INDEXERS]
    _stored_indexers(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)
    incoming = [{**row, "api_key": ""} for row in stored]

    execute_action("newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": incoming})

    assert [key for _, key in recorder.built] == ["kFirst", "kSecond"]


# --------------------------------------------------------------------------- #
# m. One stored read per action
# --------------------------------------------------------------------------- #


def _install_shifting_reader(monkeypatch, key, values):
    """Answer a mapped key with the next value on each read, and count the reads."""
    from shelfmark.core import settings_registry

    reads: list[str] = []

    def _fake_get_setting_value(field, tab_name):
        if field.key != key:
            return field.default
        reads.append(field.key)
        return values[min(len(reads), len(values)) - 1]

    monkeypatch.setattr(settings_registry, "get_setting_value", _fake_get_setting_value)
    monkeypatch.setattr(settings_registry, "is_value_from_env", lambda _field: False)
    return reads


def _replace_newznab_callback(monkeypatch, callback):
    tab = get_settings_tab("newznab_config")
    assert tab is not None
    action = next(
        field
        for field in tab.fields
        if isinstance(field, ActionButton) and field.key == "test_newznab"
    )
    monkeypatch.setattr(action, "callback", callback)


def _blank_key_indexers():
    return [{"name": "S", "url": "https://x.example", "api_key": ""}]


def _stored_key_indexers(key):
    return [{"name": "S", "url": "https://x.example", "api_key": key}]


def test_an_action_reads_the_stored_table_once(monkeypatch):
    """The scrub uses the snapshot, so the key the callback saw is the one removed."""
    reads = _install_shifting_reader(
        monkeypatch,
        "NEWZNAB_INDEXERS",
        [_stored_key_indexers("kOld"), _stored_key_indexers("kNew")],
    )

    def _quote(*, current_values):
        key = current_values["NEWZNAB_INDEXERS"][0]["api_key"]
        return {"success": False, "message": f"key {key} refused", "details": [key]}

    _replace_newznab_callback(monkeypatch, _quote)

    result = execute_action(
        "newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": _blank_key_indexers()}
    )

    assert reads == ["NEWZNAB_INDEXERS"]
    assert result["message"] == "key (removed) refused"
    assert result["details"] == ["(removed)"]


def test_an_action_exception_is_scrubbed_from_the_snapshot(monkeypatch):
    reads = _install_shifting_reader(
        monkeypatch,
        "NEWZNAB_INDEXERS",
        [_stored_key_indexers("kOld"), _stored_key_indexers("kNew")],
    )

    def _explode(*, current_values):
        key = current_values["NEWZNAB_INDEXERS"][0]["api_key"]
        raise RuntimeError(f"request with key {key} failed")

    _replace_newznab_callback(monkeypatch, _explode)

    result = execute_action(
        "newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": _blank_key_indexers()}
    )

    assert reads == ["NEWZNAB_INDEXERS"]
    assert result["success"] is False
    assert "kOld" not in result["message"]
    assert "kNew" not in result["message"]
    assert "(removed)" in result["message"]


def test_a_failed_snapshot_read_reports_no_exception_text(monkeypatch):
    from shelfmark.core import settings_registry

    called: list[str] = []

    def _failing_get_setting_value(field, tab_name):
        if field.key == "NEWZNAB_INDEXERS":
            raise OSError("the config file is gone")
        return field.default

    monkeypatch.setattr(settings_registry, "get_setting_value", _failing_get_setting_value)

    def _callback(*, current_values):
        called.append("ran")
        return {"success": True, "message": "ok"}

    _replace_newznab_callback(monkeypatch, _callback)

    result = execute_action(
        "newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": _blank_key_indexers()}
    )

    assert result == {
        "success": False,
        "message": "The action did not run: its stored settings could not be read.",
    }
    assert called == []


# --------------------------------------------------------------------------- #
# n. Two rows may not take one saved secret
# --------------------------------------------------------------------------- #

TYPED_ROUTE_URL = "ntfys://ntfy.sh/typed-topic"
ROUTE_MASK = "discord://(removed)/(removed)"


def test_two_rows_cannot_claim_one_saved_indexer(monkeypatch):
    """Renaming A to B would otherwise let both rows copy B's key and drop kA."""
    stored = [dict(row) for row in SAME_ADDRESS_INDEXERS]
    _stored_indexers(monkeypatch, stored)
    saved = _install_save_recorder(monkeypatch)
    incoming = [
        {"name": "B", "url": "https://x.example", "api_key": ""},
        {"name": "B", "url": "https://x.example", "api_key": ""},
    ]

    result = update_settings("newznab_config", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is False
    assert "B" in result["message"]
    assert saved == {}


def test_two_rows_cannot_claim_one_saved_indexer_when_tested(monkeypatch):
    stored = [dict(row) for row in SAME_ADDRESS_INDEXERS]
    _stored_indexers(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)
    incoming = [
        {"name": "B", "url": "https://x.example", "api_key": ""},
        {"name": "B", "url": "https://x.example", "api_key": ""},
    ]

    result = execute_action("newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": incoming})

    assert result["success"] is False
    assert "B" in result["message"]
    assert recorder.built == []


def test_two_routes_cannot_claim_one_saved_url(monkeypatch):
    """Changing route 1's events would otherwise send both routes to tokenBBB."""
    stored = [dict(row) for row in IDENTICAL_MASK_ROUTES]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})
    saved = _install_save_recorder(monkeypatch)
    incoming = [
        {"event": ["download_failed"], "url": ROUTE_MASK},
        {"event": ["download_failed"], "url": ROUTE_MASK},
    ]

    result = update_settings("notifications", {"ADMIN_NOTIFICATION_ROUTES": incoming})

    assert result["success"] is False
    assert "Route 2" in result["message"]
    assert saved == {}


def test_two_routes_cannot_claim_one_saved_url_when_tested(monkeypatch):
    stored = [dict(row) for row in IDENTICAL_MASK_ROUTES]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": stored})
    sent = _install_route_sender(monkeypatch)
    incoming = [
        {"event": ["download_failed"], "url": ROUTE_MASK},
        {"event": ["download_failed"], "url": ROUTE_MASK},
    ]

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": incoming}
    )

    assert result["success"] is False
    assert "Route 2" in result["message"]
    assert sent == []


# --------------------------------------------------------------------------- #
# o. The restore invariant over small tables
# --------------------------------------------------------------------------- #

INDEXER_URL = "https://x.example"


def _indexer_stored_tables():
    rows = [
        {"name": name, "url": INDEXER_URL, "api_key": key}
        for name in ("A", "B")
        for key in ("kA", "kB", "")
    ]
    for size in (1, 2, 3):
        yield from product(rows, repeat=size)


def _indexer_incoming_tables():
    rows = [
        {"name": name, "url": INDEXER_URL, "api_key": key}
        for name in ("A", "B", "New")
        for key in ("", "typed")
    ]
    for size in (0, 1, 2, 3):
        yield from product(rows, repeat=size)


def _check_indexer_restore(stored, incoming, restored):
    """Assert one of the allowed outcomes for one restored indexer table."""
    stored_keys = {row["api_key"] for row in stored}
    for original, result_row in zip(incoming, restored, strict=True):
        if original["api_key"]:
            assert result_row["api_key"] == original["api_key"], (stored, incoming, restored)
            continue
        # (a) a blank cell only ever gets a saved key, or stays blank
        assert result_row["api_key"] in stored_keys | {""}, (stored, incoming, restored)
    if len(stored_keys) <= 1:
        return  # one value at the address: any blank row may take it

    used: dict[tuple[object, ...], int] = {}
    for original, result_row in zip(incoming, restored, strict=True):
        if original["api_key"]:
            continue
        identity = (INDEXER_URL, original["name"])
        saved_keys = [row["api_key"] for row in stored if (INDEXER_URL, row["name"]) == identity]
        # (b) a disagreeing address: the key must come from the same identity
        assert result_row["api_key"] in saved_keys, (stored, incoming, restored)
        # (c) one identity answers for at most as many rows as it has
        used[identity] = used.get(identity, 0) + 1
        assert used[identity] <= len(saved_keys), (stored, incoming, restored)


def test_restore_invariant_for_indexer_tables(monkeypatch):
    """Every restored indexer table refuses or obeys (a), (b) and (c) above."""
    from shelfmark.core import table_secrets

    # The sweep calls the production restore thousands of times; the endpoint of
    # an address is pure, so cache it instead of parsing every row every time.
    addresses: dict[tuple[object, object], str] = {}
    real_address = table_secrets._table_address

    def _cached_address(value, endpoint=None):
        cache_key = (value, endpoint)
        if cache_key not in addresses:
            addresses[cache_key] = real_address(value, endpoint)
        return addresses[cache_key]

    monkeypatch.setattr(table_secrets, "_table_address", _cached_address)

    checked = 0
    for stored in _indexer_stored_tables():
        for incoming in _indexer_incoming_tables():
            restored, error = restore_table_value(
                _cells("NEWZNAB_INDEXERS"), list(incoming), list(stored)
            )
            if error is not None:
                continue
            _check_indexer_restore(stored, incoming, restored)
            checked += 1
    assert checked > 0


def _route_stored_tables():
    rows = [
        {"event": events, "url": url}
        for events in (["all"], ["download_failed"])
        for url in ("discord://1111111111/TokenAAA", "discord://2222222222/TokenBBB")
    ]
    for size in (1, 2, 3):
        yield from product(rows, repeat=size)


def _route_incoming_tables():
    rows = [
        {"event": events, "url": url}
        for events in (["all"], ["download_failed"])
        for url in (ROUTE_MASK, TYPED_ROUTE_URL)
    ]
    for size in (0, 1, 2, 3):
        yield from product(rows, repeat=size)


def _check_route_restore(stored, stored_identities, incoming, restored):
    """Assert one of the allowed outcomes for one restored route table."""
    stored_urls = {row["url"] for row in stored}
    for original, result_row in zip(incoming, restored, strict=True):
        if MASK not in original["url"]:
            assert result_row["url"] == original["url"], (stored, incoming, restored)
            continue
        # (a) a masked cell only ever gets a saved URL
        assert result_row["url"] in stored_urls, (stored, incoming, restored)
    if len(stored_urls) <= 1:
        return  # one value at the mask: any masked row may take it

    used: dict[tuple[object, ...], int] = {}
    for original, result_row in zip(incoming, restored, strict=True):
        if MASK not in original["url"]:
            continue
        identity = (ROUTE_MASK, tuple(sorted(original["event"])))
        saved_urls = [
            url for url, stored_identity in stored_identities if stored_identity == identity
        ]
        # (b) a disagreeing mask: the URL must come from the same identity
        assert result_row["url"] in saved_urls, (stored, incoming, restored)
        # (c) one identity answers for at most as many rows as it has
        used[identity] = used.get(identity, 0) + 1
        assert used[identity] <= len(saved_urls), (stored, incoming, restored)


def test_restore_invariant_for_route_tables(monkeypatch):
    """Every restored route table refuses or obeys (a), (b) and (c) above."""
    from shelfmark.core import table_secrets

    # The sweep calls the production restore thousands of times; the mask of a
    # URL is pure, so cache it instead of asking Apprise every time.
    masks: dict[str, str] = {}
    real_mask = table_secrets.mask_credential_url

    def _cached_mask(url):
        if url not in masks:
            masks[url] = real_mask(url)
        return masks[url]

    monkeypatch.setattr(table_secrets, "mask_credential_url", _cached_mask)

    checked = 0
    for stored in _route_stored_tables():
        stored_identities = [
            (row["url"], (_cached_mask(row["url"]), tuple(sorted(row["event"])))) for row in stored
        ]
        for incoming in _route_incoming_tables():
            restored, error = restore_table_value(
                _cells("ADMIN_NOTIFICATION_ROUTES"), list(incoming), list(stored)
            )
            if error is not None:
                continue
            _check_route_restore(stored, stored_identities, incoming, restored)
            checked += 1
    assert checked > 0


# --------------------------------------------------------------------------- #
# p. The address the client connects to
# --------------------------------------------------------------------------- #

INDEXER_ADDRESS_CASES = [
    ("indexer.example", "http://indexer.example"),
    ("http://indexer.example/", "indexer.example"),
    ("http://indexer.example/api?apikey=old", "http://indexer.example/api"),
]


@pytest.mark.parametrize(("stored_url", "sent_url"), INDEXER_ADDRESS_CASES)
def test_the_same_indexer_address_keeps_its_key(monkeypatch, stored_url, sent_url):
    """A scheme, a trailing slash or a query string is the same endpoint."""
    stored = [{"name": "N", "url": stored_url, "api_key": "kA"}]
    _stored_indexers(monkeypatch, stored)
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "newznab_config",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": sent_url, "api_key": ""}]},
    )

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"][0]["api_key"] == "kA"


@pytest.mark.parametrize(("stored_url", "sent_url"), INDEXER_ADDRESS_CASES)
def test_the_same_indexer_address_is_tested_with_its_key(monkeypatch, stored_url, sent_url):
    stored = [{"name": "N", "url": stored_url, "api_key": "kA"}]
    _stored_indexers(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)

    result = execute_action(
        "newznab_config",
        "test_newznab",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": sent_url, "api_key": ""}]},
    )

    assert result["success"] is True
    assert [key for _, key in recorder.built] == ["kA"]


def test_another_indexer_address_gets_no_stored_key(monkeypatch):
    _stored_indexers(monkeypatch, [{"name": "N", "url": "indexer.example", "api_key": "kA"}])
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "newznab_config",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": "http://other.example", "api_key": ""}]},
    )

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"][0]["api_key"] == ""


def test_another_indexer_address_is_tested_without_a_key(monkeypatch):
    _stored_indexers(monkeypatch, [{"name": "N", "url": "indexer.example", "api_key": "kA"}])
    recorder = _NewznabRecorder(monkeypatch)

    execute_action(
        "newznab_config",
        "test_newznab",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": "http://other.example", "api_key": ""}]},
    )

    assert [key for _, key in recorder.built] == [""]


# --------------------------------------------------------------------------- #
# q. The snapshot for a table the request omits
# --------------------------------------------------------------------------- #


def test_an_omitted_indexer_table_comes_from_the_snapshot(monkeypatch):
    """The callback must not read a newer table than the one the scrub holds."""
    snapshot = [{"name": "S", "url": "https://x.example", "api_key": "kSnap"}]
    later = [{"name": "S", "url": "https://x.example", "api_key": "kLater"}]
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": snapshot})
    _install_config_get(monkeypatch, {"NEWZNAB_INDEXERS": later})
    recorder = _NewznabRecorder(monkeypatch)
    recorder.result = (False, "request with key kSnap failed")

    result = execute_action("newznab_config", "test_newznab", {})

    assert [key for _, key in recorder.built] == ["kSnap"]
    assert "kLater" not in str(result)
    assert "kSnap" not in str(result)
    assert "(removed)" in result["details"][0]


def test_an_omitted_route_table_comes_from_the_snapshot(monkeypatch):
    snapshot = [{"event": ["all"], "url": "discord://1111111111/TokenAAA"}]
    later = [{"event": ["all"], "url": "discord://2222222222/TokenBBB"}]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": snapshot})
    _install_config_get(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": later})
    sent = _install_route_sender(monkeypatch)

    result = execute_action("notifications", "test_admin_notification", {})

    assert result["success"] is True
    assert sent == [["discord://1111111111/TokenAAA"]]


# --------------------------------------------------------------------------- #
# r. The endpoint the Newznab client requests
# --------------------------------------------------------------------------- #

ENDPOINT_KEPT = [
    ("https://x.example", "https://x.example/api"),
    ("https://x.example/api", "https://x.example"),
    ("https://x.example", "HTTPS://x.example"),
    ("https://x.example", "https://X.EXAMPLE"),
    ("https://x.example", "https://x.example:443"),
    ("http://x.example", "http://x.example:80"),
    ("https://x.example/api", "https://x.example/shelf/../api"),
    ("https://x.example/api", "https://x.example/./api"),
    ("https://x.example/api", "https://x.example/api/.."),
    ("https://x.example/api", "https://x.ex%61mple"),
    ("https://xn--bcher-kva.example/api", "https://b\u00fccher.example"),
    ("https://x.example/a%2Fb/api", "https://x.example/a%2fb"),
    ("https://user:pw@x.example/api", "https://user:pw@x.example:443"),
    ("https://[::1]/api", "https://[::1]:443"),
]
ENDPOINT_NOT_KEPT = [
    "https://x.example:8443",
    "https://x.example/API2",
    "https://other.example",
    "https://x.example/api/../v2",
    "https://x.example/shelf/api",
    "https://user:pw@x.example",
    "https://[::1]:8443",
]
BAD_INDEXER_URL = "http://example.com[/api"
BAD_INDEXER_URLS = [
    BAD_INDEXER_URL,
    "https://x.example:99999",
    "https://x.example:abc",
    "https://[::1",
    "https:// x.example",
]


@pytest.mark.parametrize(("stored_url", "sent_url"), ENDPOINT_KEPT)
def test_the_same_indexer_endpoint_keeps_its_key(monkeypatch, stored_url, sent_url):
    """The /api rule, case and a default port still name the same endpoint."""
    stored = [{"name": "N", "url": stored_url, "api_key": "kA"}]
    _stored_indexers(monkeypatch, stored)
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "newznab_config",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": sent_url, "api_key": ""}]},
    )

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"][0]["api_key"] == "kA"


@pytest.mark.parametrize(("stored_url", "sent_url"), ENDPOINT_KEPT)
def test_the_same_indexer_endpoint_is_tested_with_its_key(monkeypatch, stored_url, sent_url):
    stored = [{"name": "N", "url": stored_url, "api_key": "kA"}]
    _stored_indexers(monkeypatch, stored)
    recorder = _NewznabRecorder(monkeypatch)

    result = execute_action(
        "newznab_config",
        "test_newznab",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": sent_url, "api_key": ""}]},
    )

    assert result["success"] is True
    assert [key for _, key in recorder.built] == ["kA"]


@pytest.mark.parametrize("sent_url", ENDPOINT_NOT_KEPT)
def test_another_indexer_endpoint_gets_no_stored_key(monkeypatch, sent_url):
    """Another port, path or host is another endpoint and gets no stored key."""
    _stored_indexers(monkeypatch, [{"name": "N", "url": "https://x.example", "api_key": "kA"}])
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "newznab_config",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": sent_url, "api_key": ""}]},
    )

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"][0]["api_key"] == ""


@pytest.mark.parametrize("sent_url", ENDPOINT_NOT_KEPT)
def test_another_indexer_endpoint_is_tested_without_a_key(monkeypatch, sent_url):
    _stored_indexers(monkeypatch, [{"name": "N", "url": "https://x.example", "api_key": "kA"}])
    recorder = _NewznabRecorder(monkeypatch)

    execute_action(
        "newznab_config",
        "test_newznab",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": sent_url, "api_key": ""}]},
    )

    assert [key for _, key in recorder.built] == [""]


@pytest.mark.parametrize("sent_url", BAD_INDEXER_URLS)
def test_an_unparseable_indexer_address_does_not_raise(monkeypatch, sent_url):
    """A cell the URL parser rejects is compared as text, never as an exception."""
    _stored_indexers(monkeypatch, [{"name": "N", "url": "https://ok.example", "api_key": "K"}])
    saved = _install_save_recorder(monkeypatch)

    result = update_settings(
        "newznab_config",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": sent_url, "api_key": ""}]},
    )

    assert result["success"] is True
    assert saved["newznab_config"]["NEWZNAB_INDEXERS"][0]["api_key"] == ""


def test_an_unparseable_indexer_address_returns_from_a_test(monkeypatch):
    _stored_indexers(monkeypatch, [{"name": "N", "url": "https://ok.example", "api_key": "K"}])
    recorder = _NewznabRecorder(monkeypatch)

    result = execute_action(
        "newznab_config",
        "test_newznab",
        {"NEWZNAB_INDEXERS": [{"name": "N", "url": BAD_INDEXER_URL, "api_key": ""}]},
    )

    assert isinstance(result, dict)
    assert result["success"] is False
    assert recorder.built == []


ENDPOINT_SPELLINGS = sorted(
    {url for stored_url, sent_url in ENDPOINT_KEPT for url in (stored_url, sent_url)}
    | set(ENDPOINT_NOT_KEPT)
)


def _prepared_client_endpoint(base_url):
    """The endpoint requests prepares for a Newznab client, as its parts."""
    request = PreparedRequest()
    request.prepare_url(NewznabClient(base_url, "")._api_url(), None)
    prepared = request.url
    assert prepared is not None
    split = urlsplit(prepared)
    default_port = {"http": 80, "https": 443}.get(split.scheme)
    return (
        split.scheme,
        split.netloc.rpartition("@")[0],
        split.hostname,
        split.port if split.port is not None else default_port,
        split.path,
        split.query,
    )


def test_the_address_is_the_url_requests_prepares():
    """Two spellings share an address exactly when they send the same request."""
    from shelfmark.core import table_secrets

    rule = _cells("NEWZNAB_INDEXERS").endpoint
    assert rule is not None
    addresses = {url: table_secrets._table_address(url, rule) for url in ENDPOINT_SPELLINGS}
    prepared_endpoints = {url: _prepared_client_endpoint(url) for url in ENDPOINT_SPELLINGS}

    for first in ENDPOINT_SPELLINGS:
        for second in ENDPOINT_SPELLINGS:
            same_address = addresses[first] == addresses[second]
            same_request = prepared_endpoints[first] == prepared_endpoints[second]
            assert same_address == same_request, (first, second)


# --------------------------------------------------------------------------- #
# s. A mapped table sent as null
# --------------------------------------------------------------------------- #


def test_a_null_indexer_table_comes_from_the_snapshot(monkeypatch):
    """null means absent, so the callback must see the snapshot, not config."""
    snapshot = [{"name": "S", "url": "https://x.example", "api_key": "kSnap"}]
    later = [{"name": "S", "url": "https://x.example", "api_key": "kLater"}]
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": snapshot})
    _install_config_get(monkeypatch, {"NEWZNAB_INDEXERS": later})
    recorder = _NewznabRecorder(monkeypatch)
    recorder.result = (False, "request with key kSnap failed")

    result = execute_action("newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": None})

    assert [key for _, key in recorder.built] == ["kSnap"]
    assert "kLater" not in str(result)
    assert "kSnap" not in str(result)
    assert "(removed)" in result["details"][0]


def test_a_null_route_table_comes_from_the_snapshot(monkeypatch):
    """A route table sent as null is the omitted case, so the snapshot is sent."""
    snapshot = [{"event": ["all"], "url": "discord://1111111111/TokenAAA"}]
    later = [{"event": ["all"], "url": "discord://2222222222/TokenBBB"}]
    _install_stored(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": snapshot})
    _install_config_get(monkeypatch, {"ADMIN_NOTIFICATION_ROUTES": later})
    sent = _install_route_sender(monkeypatch)

    result = execute_action(
        "notifications", "test_admin_notification", {"ADMIN_NOTIFICATION_ROUTES": None}
    )

    assert result["success"] is True
    assert sent == [["discord://1111111111/TokenAAA"]]


def test_an_empty_indexer_table_is_left_as_sent(monkeypatch):
    """An empty list means no indexers, not the snapshot, so no client is built."""
    snapshot = [{"name": "S", "url": "https://x.example", "api_key": "kSnap"}]
    _install_stored(monkeypatch, {"NEWZNAB_INDEXERS": snapshot})
    _install_config_get(monkeypatch, {"NEWZNAB_INDEXERS": snapshot})
    recorder = _NewznabRecorder(monkeypatch)

    result = execute_action("newznab_config", "test_newznab", {"NEWZNAB_INDEXERS": []})

    assert recorder.built == []
    assert "kSnap" not in str(result)


def test_mask_table_value_flags_only_rows_with_a_saved_secret():
    rows = [{"url": "https://a.example", "api_key": ""}]

    assert mask_table_value(_cells("NEWZNAB_INDEXERS"), rows) == rows


@pytest.mark.parametrize("flag", [{}, {"_hasSavedSecret": True}])
def test_a_null_secret_cell_removes_the_saved_one_and_drops_the_flag(flag):
    """Holds for an untouched table, where rows are otherwise matched by position."""
    row = {"name": "Geek", "url": "https://api.nzbgeek.info"}
    stored = [{**row, "api_key": "stored-key"}]

    restored, error = restore_table_value(
        _cells("NEWZNAB_INDEXERS"), [{**row, "api_key": None, **flag}], stored
    )

    assert error is None
    assert restored == [{**row, "api_key": ""}]


def test_removing_one_row_secret_keeps_the_others_in_a_reordered_table():
    first = {"name": "A", "url": "https://a.example"}
    second = {"name": "B", "url": "https://b.example"}
    stored = [{**first, "api_key": "key-a"}, {**second, "api_key": "key-b"}]
    incoming = [
        {**second, "api_key": "", "_hasSavedSecret": True},
        {**first, "api_key": None, "_hasSavedSecret": True},
    ]

    restored, error = restore_table_value(_cells("NEWZNAB_INDEXERS"), incoming, stored)

    assert error is None
    assert restored == [{**second, "api_key": "key-b"}, {**first, "api_key": ""}]
