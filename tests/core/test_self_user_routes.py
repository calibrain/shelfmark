"""Tests for self-service account edit context and update endpoints."""

import os
import tempfile
from typing import Any
from unittest.mock import patch

import pytest
from flask import Flask
from werkzeug.security import check_password_hash, generate_password_hash

from shelfmark.core.self_user_routes import PasswordAttemptLimiter, register_self_user_routes
from shelfmark.core.user_db import UserDB


@pytest.fixture
def db_path():
    with tempfile.TemporaryDirectory() as tmpdir:
        yield os.path.join(tmpdir, "shelfmark.db")


@pytest.fixture
def user_db(db_path):
    db = UserDB(db_path)
    db.initialize()
    return db


@pytest.fixture
def app(user_db):
    test_app = Flask(__name__)
    test_app.config["SECRET_KEY"] = "test-secret"
    test_app.config["TESTING"] = True

    register_self_user_routes(test_app, user_db)
    return test_app


def _authed_client_for_user(app: Flask, user: dict) -> Any:
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = user["username"]
        sess["db_user_id"] = user["id"]
        sess["is_admin"] = False
    return client


def _visible_sections_config_get(
    visible_sections: object,
):
    def _get(key: str, default: object = None, user_id: int | None = None) -> object:
        del user_id
        if key == "VISIBLE_SELF_SETTINGS_SECTIONS":
            return visible_sections
        return default

    return _get


def test_users_me_edit_context_respects_visible_sections(app, user_db, monkeypatch):
    user = user_db.create_user(username="alice")
    user_db.set_user_settings(user["id"], {"DESTINATION": "/books/alice"})
    client = _authed_client_for_user(app, user)
    monkeypatch.delenv("INGEST_DIR", raising=False)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery"]),
        ):
            resp = client.get("/api/users/me/edit-context")

    assert resp.status_code == 200
    assert resp.json["visibleUserSettingsSections"] == ["delivery"]
    assert resp.json["deliveryPreferences"]["tab"] == "downloads"
    assert resp.json["deliveryPreferences"]["effective"]["DESTINATION"]["value"] == "/books/alice"
    assert resp.json["deliveryPreferences"]["effective"]["DESTINATION"]["source"] == "user_override"
    assert "DESTINATION" in resp.json["userOverridableKeys"]
    assert resp.json["notificationPreferences"] is None


def test_users_me_edit_context_includes_search_preferences_when_visible(app, user_db):
    user = user_db.create_user(username="alice")
    user_db.set_user_settings(
        user["id"],
        {
            "SEARCH_MODE": "universal",
            "METADATA_PROVIDER": "openlibrary",
            "BOOK_LANGUAGE": ["de", "en"],
        },
    )
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery", "search"]),
        ):
            resp = client.get("/api/users/me/edit-context")

    assert resp.status_code == 200
    assert resp.json["visibleUserSettingsSections"] == ["delivery", "search"]
    assert resp.json["deliveryPreferences"]["tab"] == "downloads"
    assert resp.json["searchPreferences"]["tab"] == "search_mode"
    assert resp.json["searchPreferences"]["effective"]["SEARCH_MODE"]["value"] == "universal"
    assert resp.json["searchPreferences"]["effective"]["SEARCH_MODE"]["source"] == "user_override"
    assert resp.json["searchPreferences"]["effective"]["BOOK_LANGUAGE"]["value"] == ["de", "en"]
    assert resp.json["searchPreferences"]["effective"]["BOOK_LANGUAGE"]["source"] == (
        "user_override"
    )
    assert "SEARCH_MODE" in resp.json["userOverridableKeys"]
    assert "METADATA_PROVIDER" in resp.json["userOverridableKeys"]
    assert "BOOK_LANGUAGE" in resp.json["userOverridableKeys"]
    assert resp.json["notificationPreferences"] is None
    assert resp.json["userOverridableKeys"] == sorted(resp.json["userOverridableKeys"])


def _admin_globals_config_get(
    visible_sections: object,
    admin_globals: dict[str, object],
):
    def _get(key: str, default: object = None, user_id: int | None = None) -> object:
        del user_id
        if key == "VISIBLE_SELF_SETTINGS_SECTIONS":
            return visible_sections
        return admin_globals.get(key, default)

    return _get


def test_users_me_edit_context_hides_admin_global_values(app, user_db):
    """A user only sees the values they set; the admin's globals stay masked."""
    user = user_db.create_user(username="alice")
    user_db.set_user_settings(user["id"], {"DESTINATION_AUDIOBOOK": "/audiobooks/alice"})
    client = _authed_client_for_user(app, user)
    admin_globals: dict[str, object] = {
        "BOOKS_OUTPUT_MODE": "email",
        "DESTINATION": "/srv/admin-private/books",
        "EMAIL_RECIPIENT": "admin-private@example.com",
        "BOOKLORE_LIBRARY_ID": "7",
        "BOOKLORE_PATH_ID": "11",
        "SEARCH_MODE": "universal",
        "USER_NOTIFICATION_ROUTES": [
            {"event": ["all"], "url": "discord://admin-webhook-id/admin-webhook-token"}
        ],
    }

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_admin_globals_config_get(
                ["delivery", "search", "notifications"], admin_globals
            ),
        ):
            resp = client.get("/api/users/me/edit-context")

    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    for leaked in (
        "/srv/admin-private/books",
        "admin-private@example.com",
        "admin-webhook-token",
        '"7"',
        '"11"',
    ):
        assert leaked not in body

    delivery = resp.json["deliveryPreferences"]
    assert delivery["globalValues"]["DESTINATION"] is None
    assert delivery["globalValues"]["EMAIL_RECIPIENT"] is None
    assert delivery["globalValues"]["BOOKLORE_LIBRARY_ID"] is None
    assert delivery["globalValues"]["BOOKLORE_PATH_ID"] is None
    assert delivery["effective"]["DESTINATION"]["value"] is None
    assert delivery["effective"]["DESTINATION"]["source"] != "user_override"
    # Mode switches are needed to render the form and reveal nothing private.
    assert delivery["globalValues"]["BOOKS_OUTPUT_MODE"] == "email"
    assert resp.json["searchPreferences"]["globalValues"]["SEARCH_MODE"] == "universal"
    # The user's own value is still served in full.
    assert delivery["userOverrides"] == {"DESTINATION_AUDIOBOOK": "/audiobooks/alice"}
    assert delivery["effective"]["DESTINATION_AUDIOBOOK"] == {
        "value": "/audiobooks/alice",
        "source": "user_override",
    }

    notifications = resp.json["notificationPreferences"]
    assert notifications["globalValues"]["USER_NOTIFICATION_ROUTES"] is None
    assert notifications["effective"]["USER_NOTIFICATION_ROUTES"]["value"] is None
    # That a default exists is served, so the page can say it applies. Its URL is not.
    assert notifications["adminDefaultRoutesSet"] is True


def test_users_me_edit_context_reports_no_admin_default_route_without_a_url(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)
    admin_globals: dict[str, object] = {
        "USER_NOTIFICATION_ROUTES": [{"event": ["all"], "url": ""}],
    }

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_admin_globals_config_get(
                ["delivery", "search", "notifications"], admin_globals
            ),
        ):
            resp = client.get("/api/users/me/edit-context")

    assert resp.status_code == 200
    assert resp.json["notificationPreferences"]["adminDefaultRoutesSet"] is False


def test_users_me_edit_context_falls_back_to_default_sections_for_invalid_config(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get("bogus"),
        ):
            resp = client.get("/api/users/me/edit-context")

    assert resp.status_code == 200
    assert resp.json["visibleUserSettingsSections"] == [
        "delivery",
        "search",
        "notifications",
    ]
    assert resp.json["deliveryPreferences"] is not None
    assert resp.json["searchPreferences"] is not None
    assert resp.json["notificationPreferences"] is not None


def test_users_me_update_rejects_hidden_section_settings(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery"]),
        ):
            resp = client.put(
                "/api/users/me",
                json={
                    "settings": {
                        "USER_NOTIFICATION_ROUTES": [
                            {"event": "all", "url": "ntfys://ntfy.sh/alice"}
                        ],
                    }
                },
            )

    assert resp.status_code == 400
    assert resp.json["error"] == "Some settings are admin-only"
    assert "Setting not user-overridable: USER_NOTIFICATION_ROUTES" in resp.json["details"]


def test_users_me_update_accepts_visible_section_settings(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery"]),
        ):
            resp = client.put(
                "/api/users/me",
                json={"settings": {"DESTINATION": "/books/alice"}},
            )

    assert resp.status_code == 200
    assert user_db.get_user_settings(user["id"]).get("DESTINATION") == "/books/alice"
    assert resp.json["settings"]["DESTINATION"] == "/books/alice"


def test_users_me_update_accepts_book_language_when_search_section_visible(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["search"]),
        ):
            resp = client.put(
                "/api/users/me",
                json={"settings": {"BOOK_LANGUAGE": ["German", "en"]}},
            )

    assert resp.status_code == 200
    assert user_db.get_user_settings(user["id"])["BOOK_LANGUAGE"] == ["de", "en"]


def test_users_me_update_rejects_book_language_when_search_section_hidden(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery"]),
        ):
            resp = client.put(
                "/api/users/me",
                json={"settings": {"BOOK_LANGUAGE": ["de"]}},
            )

    assert resp.status_code == 400
    assert resp.json["error"] == "Some settings are admin-only"
    assert user_db.get_user_settings(user["id"]) == {}


def test_users_me_update_rejects_non_object_settings_payload(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery"]),
        ):
            resp = client.put("/api/users/me", json={"settings": ["DESTINATION"]})

    assert resp.status_code == 400
    assert resp.json["error"] == "Settings must be an object"


def _config_get_with_values(values: dict[str, object]):
    def _get(key: str, default: object = None, user_id: int | None = None) -> object:
        del user_id
        return values.get(key, default)

    return _get


def _put_self_settings(
    app, user: dict, settings: dict, config_values: dict[str, object] | None = None
):
    values = {"VISIBLE_SELF_SETTINGS_SECTIONS": ["delivery"]}
    values.update(config_values or {})
    client = _authed_client_for_user(app, user)
    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_config_get_with_values(values),
        ):
            return client.put("/api/users/me", json={"settings": settings})


@pytest.mark.parametrize(
    ("global_destination", "override"),
    [
        ("/books", "/config"),
        ("/books", "/books/../config"),
        ("/books", "/books/{User}/../../config"),
        ("/books", "../config"),
        ("/books", "/booksmark"),
        ("/books/{User}", "/books/bob"),
        ("/books/{User}", "/books/{User}/../bob"),
    ],
)
def test_users_me_update_rejects_destination_outside_global(
    app, user_db, global_destination, override
):
    user = user_db.create_user(username="alice")

    resp = _put_self_settings(
        app, user, {"DESTINATION": override}, {"DESTINATION": global_destination}
    )

    assert resp.status_code == 400
    assert resp.json["error"] == "Invalid settings payload"
    assert any("DESTINATION" in detail for detail in resp.json["details"])
    assert "DESTINATION" in resp.json["message"]
    assert user_db.get_user_settings(user["id"]) == {}


@pytest.mark.parametrize(
    ("global_destination", "override"),
    [
        ("/books", "/books/alice"),
        ("/books", "/books"),
        ("/books", "/books/{User}/fiction"),
        ("/books", "fiction"),
        ("/books/{User}", "/books/alice/fiction"),
        ("/books/{User}", "/books/{User}/fiction"),
    ],
)
def test_users_me_update_accepts_destination_inside_global(
    app, user_db, global_destination, override
):
    user = user_db.create_user(username="alice")

    resp = _put_self_settings(
        app, user, {"DESTINATION": override}, {"DESTINATION": global_destination}
    )

    assert resp.status_code == 200
    assert user_db.get_user_settings(user["id"])["DESTINATION"] == override


def test_users_me_update_rejects_non_string_destination(app, user_db):
    user = user_db.create_user(username="alice")

    resp = _put_self_settings(
        app, user, {"DESTINATION": ["/books/alice"]}, {"DESTINATION": "/books"}
    )

    assert resp.status_code == 400
    assert user_db.get_user_settings(user["id"]) == {}


def test_users_me_update_audiobook_destination_falls_back_to_books_base(app, user_db):
    user = user_db.create_user(username="alice")
    config_values = {"DESTINATION": "/books", "DESTINATION_AUDIOBOOK": ""}

    rejected = _put_self_settings(
        app, user, {"DESTINATION_AUDIOBOOK": "/audio/alice"}, config_values
    )
    assert rejected.status_code == 400
    assert any("DESTINATION_AUDIOBOOK" in detail for detail in rejected.json["details"])
    assert user_db.get_user_settings(user["id"]) == {}

    accepted = _put_self_settings(
        app, user, {"DESTINATION_AUDIOBOOK": "/books/alice/audio"}, config_values
    )
    assert accepted.status_code == 200
    assert user_db.get_user_settings(user["id"])["DESTINATION_AUDIOBOOK"] == "/books/alice/audio"


def test_users_me_update_audiobook_destination_uses_global_audiobook_base(app, user_db):
    user = user_db.create_user(username="alice")
    config_values = {"DESTINATION": "/books", "DESTINATION_AUDIOBOOK": "/audio"}

    resp = _put_self_settings(app, user, {"DESTINATION_AUDIOBOOK": "/audio/alice"}, config_values)

    assert resp.status_code == 200
    assert user_db.get_user_settings(user["id"])["DESTINATION_AUDIOBOOK"] == "/audio/alice"


@pytest.mark.parametrize(
    ("settings", "expected_key"),
    [
        ({"BOOKS_OUTPUT_MODE": "ftp"}, "BOOKS_OUTPUT_MODE"),
        ({"BOOKS_OUTPUT_MODE": ["email"]}, "BOOKS_OUTPUT_MODE"),
        ({"EMAIL_RECIPIENT": "not-an-email"}, "EMAIL_RECIPIENT"),
        ({"EMAIL_RECIPIENT": "Alice <alice@example.com>"}, "EMAIL_RECIPIENT"),
        ({"EMAIL_RECIPIENT": ["alice@example.com"]}, "EMAIL_RECIPIENT"),
        ({"BOOKLORE_LIBRARY_ID": -1}, "BOOKLORE_LIBRARY_ID"),
        ({"BOOKLORE_LIBRARY_ID": "abc"}, "BOOKLORE_LIBRARY_ID"),
        ({"BOOKLORE_LIBRARY_ID": True}, "BOOKLORE_LIBRARY_ID"),
        ({"BOOKLORE_LIBRARY_ID": 2.5}, "BOOKLORE_LIBRARY_ID"),
        ({"BOOKLORE_PATH_ID": "-3"}, "BOOKLORE_PATH_ID"),
    ],
)
def test_users_me_update_rejects_invalid_delivery_values(app, user_db, settings, expected_key):
    user = user_db.create_user(username="alice")

    resp = _put_self_settings(app, user, settings)

    assert resp.status_code == 400
    assert resp.json["error"] == "Invalid settings payload"
    assert any(expected_key in detail for detail in resp.json["details"])
    assert user_db.get_user_settings(user["id"]) == {}


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"BOOKS_OUTPUT_MODE": "email"}, {"BOOKS_OUTPUT_MODE": "email"}),
        ({"EMAIL_RECIPIENT": " alice@example.com "}, {"EMAIL_RECIPIENT": "alice@example.com"}),
        ({"EMAIL_RECIPIENT": ""}, {"EMAIL_RECIPIENT": ""}),
        ({"BOOKLORE_LIBRARY_ID": "3"}, {"BOOKLORE_LIBRARY_ID": "3"}),
        ({"BOOKLORE_LIBRARY_ID": 3}, {"BOOKLORE_LIBRARY_ID": 3}),
        ({"BOOKLORE_PATH_ID": 0}, {"BOOKLORE_PATH_ID": 0}),
    ],
)
def test_users_me_update_accepts_valid_delivery_values(app, user_db, settings, expected):
    user = user_db.create_user(username="alice")

    resp = _put_self_settings(app, user, settings)

    assert resp.status_code == 200
    assert user_db.get_user_settings(user["id"]) == expected


def test_users_me_update_rejects_oidc_email_change(app, user_db):
    user = user_db.create_user(
        username="oidc-user",
        oidc_subject="oidc-sub-123",
        auth_source="oidc",
    )
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        resp = client.put("/api/users/me", json={"email": "new@example.com"})

    assert resp.status_code == 400
    assert resp.json["error"] == "Cannot change email for OIDC users"
    assert user_db.get_user(user_id=user["id"])["email"] is None


def test_users_me_update_keeps_password_and_profile_when_settings_rejected(app, user_db):
    old_hash = generate_password_hash("oldpass99")
    user = user_db.create_user(
        username="alice",
        display_name="Alice Old",
        password_hash=old_hash,
    )
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery"]),
        ):
            resp = client.put(
                "/api/users/me",
                json={
                    "password": "newpass99",
                    "current_password": "oldpass99",
                    "display_name": "Alice New",
                    "settings": {
                        "USER_NOTIFICATION_ROUTES": [
                            {"event": "all", "url": "ntfys://ntfy.sh/alice"}
                        ],
                    },
                },
            )

    assert resp.status_code == 400
    assert resp.json["error"] == "Some settings are admin-only"

    stored = user_db.get_user(user_id=user["id"])
    assert stored["password_hash"] == old_hash
    assert stored["display_name"] == "Alice Old"


def test_users_me_update_applies_password_profile_and_settings_together(app, user_db):
    old_hash = generate_password_hash("oldpass99")
    user = user_db.create_user(
        username="alice",
        display_name="Alice Old",
        password_hash=old_hash,
    )
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery"]),
        ):
            resp = client.put(
                "/api/users/me",
                json={
                    "password": "newpass99",
                    "current_password": "oldpass99",
                    "display_name": "Alice New",
                    "settings": {"DESTINATION": "/books/alice"},
                },
            )

    assert resp.status_code == 200

    stored = user_db.get_user(user_id=user["id"])
    assert stored["password_hash"] != old_hash
    assert check_password_hash(stored["password_hash"], "newpass99")
    assert stored["display_name"] == "Alice New"
    assert user_db.get_user_settings(user["id"])["DESTINATION"] == "/books/alice"


def _put_password(client, payload):
    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        return client.put("/api/users/me", json=payload)


def _user_with_password(user_db, password="oldpass99"):
    return user_db.create_user(username="alice", password_hash=generate_password_hash(password))


def _stored_password_still(user_db, user, password):
    return check_password_hash(user_db.get_user(user_id=user["id"])["password_hash"], password)


def test_a_new_password_needs_the_current_one(app, user_db):
    user = _user_with_password(user_db)
    client = _authed_client_for_user(app, user)

    resp = _put_password(client, {"password": "newpass99"})

    assert resp.status_code == 400
    assert resp.json["error"] == "Current password is incorrect"
    assert _stored_password_still(user_db, user, "oldpass99")


def test_a_wrong_current_password_changes_nothing(app, user_db):
    user = _user_with_password(user_db)
    client = _authed_client_for_user(app, user)

    resp = _put_password(client, {"password": "newpass99", "current_password": "guess"})

    assert resp.status_code == 400
    assert _stored_password_still(user_db, user, "oldpass99")
    assert not _stored_password_still(user_db, user, "newpass99")


def test_the_right_current_password_sets_the_new_one(app, user_db):
    user = _user_with_password(user_db)
    client = _authed_client_for_user(app, user)

    resp = _put_password(client, {"password": "newpass99", "current_password": "oldpass99"})

    assert resp.status_code == 200
    assert _stored_password_still(user_db, user, "newpass99")
    assert not _stored_password_still(user_db, user, "oldpass99")


@pytest.mark.parametrize("password", [12345, ["newpass99"], {"a": 1}, True])
def test_a_password_that_is_not_a_string_is_refused(app, user_db, password):
    user = _user_with_password(user_db)
    client = _authed_client_for_user(app, user)

    resp = _put_password(client, {"password": password, "current_password": "oldpass99"})

    assert resp.status_code == 400
    assert _stored_password_still(user_db, user, "oldpass99")


@pytest.mark.parametrize("current", [12345, ["oldpass99"], None, ""])
def test_a_current_password_that_is_not_a_string_is_refused(app, user_db, current):
    user = _user_with_password(user_db)
    client = _authed_client_for_user(app, user)

    resp = _put_password(client, {"password": "newpass99", "current_password": current})

    assert resp.status_code == 400
    assert _stored_password_still(user_db, user, "oldpass99")


def test_a_profile_change_without_a_password_needs_no_current_password(app, user_db):
    user = _user_with_password(user_db)
    client = _authed_client_for_user(app, user)

    resp = _put_password(client, {"display_name": "Alice"})

    assert resp.status_code == 200
    assert _stored_password_still(user_db, user, "oldpass99")


class _Attempts:
    """Stands in for the login lockout and remembers what it was asked."""

    def __init__(self, locked=False):
        self.locked = locked
        self.failures = []
        self.cleared = []

    def limiter(self):
        return PasswordAttemptLimiter(
            is_locked=lambda username: self.locked,
            record_failure=lambda username: self.failures.append(username) or False,
            clear=self.cleared.append,
        )


@pytest.fixture
def limited_app(user_db):
    def _make(attempts):
        test_app = Flask(__name__)
        test_app.config["SECRET_KEY"] = "test-secret"
        test_app.config["TESTING"] = True
        register_self_user_routes(test_app, user_db, password_attempts=attempts.limiter())
        return test_app

    return _make


def test_a_wrong_current_password_counts_toward_the_login_lockout(limited_app, user_db):
    attempts = _Attempts()
    user = _user_with_password(user_db)
    client = _authed_client_for_user(limited_app(attempts), user)

    _put_password(client, {"password": "newpass99", "current_password": "guess"})

    assert attempts.failures == ["alice"]
    assert attempts.cleared == []


def test_a_locked_account_cannot_try_a_current_password(limited_app, user_db):
    attempts = _Attempts(locked=True)
    user = _user_with_password(user_db)
    client = _authed_client_for_user(limited_app(attempts), user)

    resp = _put_password(client, {"password": "newpass99", "current_password": "oldpass99"})

    assert resp.status_code == 429
    assert _stored_password_still(user_db, user, "oldpass99")
    assert attempts.failures == []


def test_the_right_current_password_clears_the_failures(limited_app, user_db):
    attempts = _Attempts()
    user = _user_with_password(user_db)
    client = _authed_client_for_user(limited_app(attempts), user)

    resp = _put_password(client, {"password": "newpass99", "current_password": "oldpass99"})

    assert resp.status_code == 200
    assert attempts.cleared == ["alice"]


def _hardcover_config_get(
    global_token: str = "global-token-value",
    *,
    sync_enabled: bool = True,
    visible_sections: object = ("delivery",),
):
    """Config.get stand-in for the Hardcover section.

    Sync on or off, and the stored visible sections.
    """

    def _get(key: str, default: object = None, user_id: int | None = None) -> object:
        """Answer the keys the self routes read; anything else gets its default."""
        del user_id
        if key == "VISIBLE_SELF_SETTINGS_SECTIONS":
            return (
                list(visible_sections) if isinstance(visible_sections, tuple) else visible_sections
            )
        if key == "HARDCOVER_SYNC_ENABLED":
            return sync_enabled
        if key == "HARDCOVER_SYNC_TOKEN":
            return global_token
        return default

    return _get


@pytest.mark.parametrize(
    ("visible_sections", "sync_enabled", "expected"),
    [
        (("delivery",), True, ["delivery", "hardcover"]),
        (("delivery",), False, ["delivery"]),
        # Saved by a build that listed the section: ignored, never a reason to show it.
        (("delivery", "hardcover"), False, ["delivery"]),
        # Not an invalid list either, so it does not fall back to every section.
        (("hardcover",), False, []),
        ((), True, ["hardcover"]),
    ],
)
def test_the_hardcover_section_follows_hardcover_sync(
    app, user_db, visible_sections, sync_enabled, expected
):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(
                sync_enabled=sync_enabled, visible_sections=visible_sections
            ),
        ):
            resp = client.get("/api/users/me/edit-context")

    assert resp.status_code == 200
    assert resp.json["visibleUserSettingsSections"] == expected
    assert (resp.json["hardcoverPreferences"] is not None) == ("hardcover" in expected)


def test_with_hardcover_sync_off_a_saved_token_can_still_be_revealed_replaced_and_removed(
    app, user_db
):
    """The token keeps answering for the user's lists and shelves, so they can manage it."""
    user = user_db.create_user(username="alice")
    user_db.set_user_settings(user["id"], {"HARDCOVER_SYNC_TOKEN": "alice-token-value"})
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(sync_enabled=False, visible_sections=("delivery",)),
        ):
            context = client.get("/api/users/me/edit-context")
            revealed = client.get("/api/users/me/secrets/HARDCOVER_SYNC_TOKEN")
            replaced = client.put(
                "/api/users/me", json={"settings": {"HARDCOVER_SYNC_TOKEN": "other-token-value"}}
            )

    assert "hardcover" in context.json["visibleUserSettingsSections"]
    assert revealed.status_code == 200
    assert replaced.status_code == 200
    assert user_db.get_user_settings(user["id"])["HARDCOVER_SYNC_TOKEN"] == "other-token-value"


def test_with_hardcover_sync_off_a_user_without_a_token_cannot_save_one(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(sync_enabled=False, visible_sections=("delivery",)),
        ):
            saved = client.put(
                "/api/users/me", json={"settings": {"HARDCOVER_SYNC_TOKEN": "new-token-value"}}
            )
            revealed = client.get("/api/users/me/secrets/HARDCOVER_SYNC_TOKEN")

    assert saved.status_code == 400
    assert revealed.status_code == 404
    assert "HARDCOVER_SYNC_TOKEN" not in user_db.get_user_settings(user["id"])


@pytest.mark.parametrize("bad", [12345, ["a"], {"token": "a"}, True])
def test_a_secret_that_is_not_a_string_is_refused(app, user_db, bad):
    user = user_db.create_user(username="alice")
    user_db.set_user_settings(user["id"], {"HARDCOVER_SYNC_TOKEN": "alice-token-value"})
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(),
        ):
            saved = client.put("/api/users/me", json={"settings": {"HARDCOVER_SYNC_TOKEN": bad}})

    assert saved.status_code == 400
    assert user_db.get_user_settings(user["id"])["HARDCOVER_SYNC_TOKEN"] == "alice-token-value"


def test_an_admin_save_of_a_secret_that_is_not_a_string_is_refused():
    from shelfmark.core.admin_settings_routes import validate_user_settings

    valid, errors = validate_user_settings({"HARDCOVER_SYNC_TOKEN": 12345})

    assert valid == {}
    assert errors == ["Invalid value for HARDCOVER_SYNC_TOKEN: must be a string"]


def test_users_me_edit_context_masks_secret_settings(app, user_db, monkeypatch):
    from shelfmark.core.user_settings_overrides import SECRET_PLACEHOLDER

    monkeypatch.delenv("HARDCOVER_SYNC_TOKEN", raising=False)
    user = user_db.create_user(username="alice")
    user_db.set_user_settings(user["id"], {"HARDCOVER_SYNC_TOKEN": "alice-token-value"})
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(),
        ):
            resp = client.get("/api/users/me/edit-context")

    assert resp.status_code == 200
    assert resp.json["user"]["settings"]["HARDCOVER_SYNC_TOKEN"] == SECRET_PLACEHOLDER
    hardcover = resp.json["hardcoverPreferences"]
    assert hardcover["userOverrides"]["HARDCOVER_SYNC_TOKEN"] == SECRET_PLACEHOLDER
    assert hardcover["globalValues"]["HARDCOVER_SYNC_TOKEN"] is None
    assert hardcover["effective"]["HARDCOVER_SYNC_TOKEN"] == {
        "value": SECRET_PLACEHOLDER,
        "source": "user_override",
    }
    body = resp.get_data(as_text=True)
    assert "alice-token-value" not in body
    assert "global-token-value" not in body


def test_users_me_update_keeps_the_stored_secret_when_the_placeholder_comes_back(app, user_db):
    from shelfmark.core.user_settings_overrides import SECRET_PLACEHOLDER

    user = user_db.create_user(username="alice")
    user_db.set_user_settings(user["id"], {"HARDCOVER_SYNC_TOKEN": "alice-token-value"})
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(),
        ):
            resp = client.put(
                "/api/users/me",
                json={
                    "settings": {
                        "HARDCOVER_SYNC_TOKEN": SECRET_PLACEHOLDER,
                        "DESTINATION": "/books/alice",
                    }
                },
            )

    assert resp.status_code == 200
    stored = user_db.get_user_settings(user["id"])
    assert stored["HARDCOVER_SYNC_TOKEN"] == "alice-token-value"
    assert stored["DESTINATION"] == "/books/alice"
    assert resp.json["settings"]["HARDCOVER_SYNC_TOKEN"] == SECRET_PLACEHOLDER
    assert "alice-token-value" not in resp.get_data(as_text=True)


def test_users_me_update_stores_a_new_secret_and_clears_it_on_null(app, user_db):
    user = user_db.create_user(username="alice")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(),
        ):
            saved = client.put(
                "/api/users/me", json={"settings": {"HARDCOVER_SYNC_TOKEN": "new-token-value"}}
            )
            assert saved.status_code == 200
            assert user_db.get_user_settings(user["id"])["HARDCOVER_SYNC_TOKEN"] == (
                "new-token-value"
            )
            assert "new-token-value" not in saved.get_data(as_text=True)

            cleared = client.put("/api/users/me", json={"settings": {"HARDCOVER_SYNC_TOKEN": None}})

    assert cleared.status_code == 200
    assert "HARDCOVER_SYNC_TOKEN" not in user_db.get_user_settings(user["id"])


def test_users_me_secret_returns_only_the_callers_own_override(app, user_db):
    alice = user_db.create_user(username="alice")
    user_db.set_user_settings(alice["id"], {"HARDCOVER_SYNC_TOKEN": "alice-token-value"})
    bob = user_db.create_user(username="bob")

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(),
        ):
            alice_resp = _authed_client_for_user(app, alice).get(
                "/api/users/me/secrets/HARDCOVER_SYNC_TOKEN"
            )
            bob_resp = _authed_client_for_user(app, bob).get(
                "/api/users/me/secrets/HARDCOVER_SYNC_TOKEN"
            )

    assert alice_resp.status_code == 200
    assert alice_resp.json == {"key": "HARDCOVER_SYNC_TOKEN", "value": "alice-token-value"}
    assert alice_resp.headers["Cache-Control"] == "no-store"
    assert bob_resp.status_code == 200
    assert bob_resp.json == {"key": "HARDCOVER_SYNC_TOKEN", "value": ""}


def test_users_me_secret_rejects_anything_but_a_visible_password_field(app, user_db):
    """The reveal route only returns a visible PasswordField, never another setting."""
    user = user_db.create_user(username="alice")
    user_db.set_user_settings(
        user["id"], {"HARDCOVER_SYNC_TOKEN": "alice-token-value", "DESTINATION": "/books/alice"}
    )
    client = _authed_client_for_user(app, user)
    # Sync is off in the hidden-section case and bob has no token, so the section is hidden.
    bob_client = _authed_client_for_user(app, user_db.create_user(username="bob"))

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_hardcover_config_get(),
        ):
            plain_field = client.get("/api/users/me/secrets/DESTINATION")
            unknown = client.get("/api/users/me/secrets/NO_SUCH_SETTING")
        with patch(
            "shelfmark.core.self_user_routes.app_config.get",
            side_effect=_visible_sections_config_get(["delivery"]),
        ):
            hidden_section = bob_client.get("/api/users/me/secrets/HARDCOVER_SYNC_TOKEN")
        anonymous = app.test_client().get("/api/users/me/secrets/HARDCOVER_SYNC_TOKEN")

    assert plain_field.status_code == 404
    assert unknown.status_code == 404
    assert hidden_section.status_code == 404
    assert anonymous.status_code == 401
    for resp in (plain_field, unknown, hidden_section, anonymous):
        assert "alice-token-value" not in resp.get_data(as_text=True)
        assert "/books/alice" not in resp.get_data(as_text=True)


def test_users_me_leaves_out_the_avatar_url(app, user_db):
    user = user_db.create_user(username="alice", avatar_url="https://img.example.com/a.png")
    client = _authed_client_for_user(app, user)

    with patch("shelfmark.core.self_user_routes.load_active_auth_mode", return_value="builtin"):
        resp = client.get("/api/users/me/edit-context")

    assert resp.status_code == 200
    assert resp.json["user"]["username"] == "alice"
    assert "avatar_url" not in resp.json["user"]


@pytest.mark.parametrize(
    ("auth_mode", "role", "status"),
    [
        ("oidc", "user", 400),
        ("cwa", "user", 400),
        ("oidc", "admin", 200),
        ("builtin", "user", 200),
    ],
)
def test_users_me_update_email_is_admin_only_while_logins_link_by_it(
    app, user_db, monkeypatch, auth_mode, role, status
):
    """An address a user typed themselves must not be able to claim a login."""
    monkeypatch.setattr("shelfmark.core.self_user_routes.load_active_auth_mode", lambda: auth_mode)
    user = user_db.create_user(username="mallory", role=role)
    client = _authed_client_for_user(app, user)

    resp = client.put("/api/users/me", json={"email": "alice@example.org"})

    assert resp.status_code == status
    saved = user_db.get_user(user_id=user["id"])["email"]
    assert saved == ("alice@example.org" if status == 200 else None)
