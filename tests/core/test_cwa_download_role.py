"""CWA_REQUIRE_DOWNLOAD_ROLE limits Calibre-Web sign-in to accounts with the Download role.

Each way an account gets in is covered: the login route, a session that already exists
(HTTP and Socket.IO), and the user sync. Role values are Calibre-Web's: 1 is admin,
2 is download, 4 is upload.
"""

from __future__ import annotations

import importlib
import os
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

from shelfmark.core import admin_routes, cwa_user_sync
from shelfmark.core.config import config as app_config
from shelfmark.core.cwa_user_sync import sync_cwa_users_from_rows
from shelfmark.core.session_auth import revalidate_session
from shelfmark.core.user_db import UserDB

PASSWORD = "fake-password-1"
ACCOUNTS = {"opds": 0, "uploader": 4, "norole": None, "reader": 2, "boss": 1}
REFUSED = ["opds", "uploader", "norole"]
ALLOWED = ["reader", "boss"]


@pytest.fixture(scope="module")
def main_module():
    """Import `shelfmark.main` with background startup disabled."""
    with patch("shelfmark.download.orchestrator.start"):
        import shelfmark.main as main

        importlib.reload(main)
        return main


@pytest.fixture
def role_required(monkeypatch):
    """Turn the setting on; call the returned function to switch it."""
    state = {"on": True}
    real_get = app_config.get

    def fake_get(key, default=None, user_id=None):
        if key == "CWA_REQUIRE_DOWNLOAD_ROLE":
            return state["on"]
        return real_get(key, default, user_id)

    monkeypatch.setattr(app_config, "get", fake_get)
    monkeypatch.setattr(cwa_user_sync, "_may_sign_in_until", {})

    def switch(on):
        state["on"] = on

    return switch


@pytest.fixture
def cwa_db(tmp_path):
    path = tmp_path / "app.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE user (name TEXT, password TEXT, role INTEGER, email TEXT)")
        conn.executemany(
            "INSERT INTO user VALUES (?, ?, ?, ?)",
            [
                (name, generate_password_hash(PASSWORD), role, f"{name}@example.invalid")
                for name, role in ACCOUNTS.items()
            ],
        )
    return path


@pytest.fixture
def user_db(tmp_path):
    db = UserDB(str(tmp_path / "users.db"))
    db.initialize()
    return db


@pytest.fixture
def app(main_module, cwa_db, user_db, role_required, monkeypatch):
    monkeypatch.setattr(main_module, "get_auth_mode", lambda: "cwa")
    monkeypatch.setattr(main_module, "CWA_DB_PATH", cwa_db)
    monkeypatch.setattr(main_module, "user_db", user_db)
    main_module.failed_login_attempts.clear()
    yield main_module.app
    main_module.failed_login_attempts.clear()


def _login(client, username, password=PASSWORD):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def _signed_in(client):
    return client.get("/api/auth/check").get_json()["authenticated"]


def _set_role(cwa_db, name, role):
    with closing(sqlite3.connect(cwa_db)) as conn, conn:
        conn.execute("UPDATE user SET role = ? WHERE name = ?", (role, name))


class TestLogin:
    @pytest.mark.parametrize("name", REFUSED)
    def test_account_without_the_role_is_refused(self, app, main_module, user_db, name):
        client = app.test_client()
        response = _login(client, name)
        assert response.status_code == 403
        assert "Download role" in response.get_json()["error"]
        assert not _signed_in(client)
        assert user_db.list_users() == []
        assert name not in main_module.failed_login_attempts

    def test_wrong_password_does_not_reveal_the_missing_role(self, app, main_module):
        response = _login(app.test_client(), "opds", password="wrong")
        assert response.status_code == 401
        assert response.get_json() == {"error": "Invalid username or password."}
        assert main_module.failed_login_attempts["opds"]["count"] == 1

    @pytest.mark.parametrize("name", ALLOWED)
    def test_download_role_or_admin_signs_in(self, app, name):
        client = app.test_client()
        assert _login(client, name).status_code == 200
        assert _signed_in(client)

    @pytest.mark.parametrize("name", list(ACCOUNTS))
    def test_every_account_signs_in_while_the_setting_is_off(self, app, role_required, name):
        role_required(False)
        client = app.test_client()
        assert _login(client, name).status_code == 200
        assert _signed_in(client)


class TestExistingSession:
    def test_turning_the_setting_on_signs_the_account_out(self, app, role_required):
        role_required(False)
        opds, reader = app.test_client(), app.test_client()
        _login(opds, "opds")
        _login(reader, "reader")

        role_required(True)

        assert not _signed_in(opds)
        assert opds.get("/api/status").status_code == 401
        assert _signed_in(reader)

    def test_losing_the_role_in_calibre_web_signs_the_account_out(self, app, cwa_db, monkeypatch):
        monkeypatch.setattr(cwa_user_sync, "_MAY_SIGN_IN_TTL_SECONDS", 0.0)
        client = app.test_client()
        _login(client, "reader")
        assert _signed_in(client)

        _set_role(cwa_db, "reader", 0)

        assert not _signed_in(client)

    def test_an_account_given_the_role_can_sign_in_at_once(self, app, cwa_db, role_required):
        role_required(False)
        client = app.test_client()
        _login(client, "opds")
        role_required(True)
        assert not _signed_in(client)

        _set_role(cwa_db, "opds", 2)

        assert _login(client, "opds").status_code == 200
        assert _signed_in(client)

    def test_the_role_is_not_read_again_for_every_request(self, app):
        client = app.test_client()
        _login(client, "reader")
        with patch.object(
            cwa_user_sync, "connect_cwa_db", wraps=cwa_user_sync.connect_cwa_db
        ) as connect:
            assert _signed_in(client)
            assert _signed_in(client)
        assert connect.call_count == 1

    def test_app_db_is_not_read_while_the_setting_is_off(self, app, role_required):
        role_required(False)
        client = app.test_client()
        _login(client, "opds")
        with patch.object(cwa_user_sync, "connect_cwa_db") as connect:
            assert _signed_in(client)
        connect.assert_not_called()

    def test_missing_app_db_refuses_the_request_but_keeps_the_session(
        self, app, main_module, cwa_db, monkeypatch
    ):
        client = app.test_client()
        _login(client, "reader")
        monkeypatch.setattr(main_module, "CWA_DB_PATH", None)
        assert client.get("/api/auth/check").status_code == 500

        monkeypatch.setattr(main_module, "CWA_DB_PATH", cwa_db)
        assert _signed_in(client)

    def test_socket_connection_is_refused_too(self, app, main_module, role_required):
        role_required(False)
        client = app.test_client()
        _login(client, "opds")
        role_required(True)
        with client.session_transaction() as sess:
            cookie = dict(sess)

        with app.test_request_context():
            from flask import session

            session.update(cookie)
            assert main_module._revalidate_socket_session() is False
            assert "user_id" not in session

    def test_applies_without_a_user_database(self, cwa_db, role_required):
        def check(name):
            sess = {"user_id": name, "is_admin": False}
            return revalidate_session(sess, user_db=None, auth_mode="cwa", cwa_db_path=cwa_db)

        assert check("reader") is True
        assert check("opds") is False

    def test_other_auth_modes_ignore_the_setting(self, user_db, role_required):
        user = user_db.create_user(username="alice", role="user")
        sess = {
            "user_id": "alice",
            "db_user_id": user["id"],
            "session_nonce": user["session_nonce"],
        }
        assert revalidate_session(sess, user_db=user_db, auth_mode="builtin") is True


class TestSync:
    ROWS = [(name, role, f"{name}@example.invalid") for name, role in ACCOUNTS.items()]

    def test_accounts_without_the_role_are_not_created(self, user_db, role_required):
        summary = sync_cwa_users_from_rows(user_db, self.ROWS)
        assert {u["username"] for u in user_db.list_users()} == set(ALLOWED)
        assert summary == {"created": 2, "updated": 0, "deleted": 0, "skipped": 3, "total": 2}

    def test_every_account_is_created_while_the_setting_is_off(self, user_db, role_required):
        role_required(False)
        summary = sync_cwa_users_from_rows(user_db, self.ROWS)
        assert {u["username"] for u in user_db.list_users()} == set(ACCOUNTS)
        assert summary["skipped"] == 0

    def test_an_existing_user_is_kept_without_its_admin_role(self, user_db, role_required):
        """Deleting it would take its settings and requests along."""
        opds = user_db.create_user(username="opds", auth_source="cwa", role="admin")
        alias = user_db.create_user(
            username="uploader__cwa", email="uploader@example.invalid", auth_source="cwa"
        )
        gone = user_db.create_user(username="gone", auth_source="cwa")

        summary = sync_cwa_users_from_rows(user_db, self.ROWS)

        assert user_db.get_user(user_id=opds["id"])["role"] == "user"
        assert user_db.get_user(user_id=alias["id"]) is not None
        assert user_db.get_user(user_id=gone["id"]) is None
        assert summary["deleted"] == 1

    def test_a_local_user_with_the_same_email_is_left_alone(self, user_db, role_required):
        local = user_db.create_user(
            username="me", email="opds@example.invalid", auth_source="builtin", role="admin"
        )
        sync_cwa_users_from_rows(user_db, self.ROWS)
        after = user_db.get_user(user_id=local["id"])
        assert (after["auth_source"], after["role"]) == ("builtin", "admin")


@pytest.mark.parametrize("email", ["shared@example.invalid", "new@example.invalid", ""])
def test_sync_keeps_a_refused_user_stored_under_an_alias(user_db, role_required, email):
    """A local user holds the name and the email no longer points at one user."""
    user_db.create_user(username="opds", auth_source="builtin", email="shared@example.invalid")
    alias = user_db.create_user(
        username="opds__cwa", auth_source="cwa", email="shared@example.invalid"
    )

    summary = sync_cwa_users_from_rows(user_db, [("opds", 0, email)])

    assert summary["deleted"] == 0
    assert user_db.get_user(user_id=alias["id"]) is not None


def test_sync_keeps_a_refused_user_after_an_email_change_then_a_rename(user_db, role_required):
    user = user_db.create_user(username="opds", auth_source="cwa", email="old@example.invalid")

    sync_cwa_users_from_rows(user_db, [("opds", 0, "new@example.invalid")])
    summary = sync_cwa_users_from_rows(user_db, [("opds2", 0, "new@example.invalid")])

    assert summary["deleted"] == 0
    assert user_db.get_user(user_id=user["id"]) is not None


def test_logout_works_while_app_db_is_unreadable(app, main_module, cwa_db):
    """The role cannot be read, which must not keep anyone signed in."""
    client = app.test_client()
    assert _login(client, ALLOWED[0]).status_code == 200
    cwa_db.unlink()

    response = client.post("/api/auth/logout")

    assert response.status_code == 200
    with client.session_transaction() as sess:
        assert "user_id" not in sess


def test_sync_keeps_a_refused_user_after_a_rename_then_an_email_change(user_db, role_required):
    user = user_db.create_user(username="opds", auth_source="cwa", email="old@example.invalid")

    sync_cwa_users_from_rows(user_db, [("opds2", 0, "old@example.invalid")])
    summary = sync_cwa_users_from_rows(user_db, [("opds2", 0, "new@example.invalid")])

    assert summary["deleted"] == 0
    assert user_db.get_user(user_id=user["id"])["username"] == "opds2"


def test_sync_leaves_an_aliased_refused_user_under_its_alias(user_db, role_required):
    user_db.create_user(username="opds", auth_source="builtin")
    alias = user_db.create_user(username="opds__cwa", auth_source="cwa")

    sync_cwa_users_from_rows(user_db, [("opds", 0, "")])

    assert user_db.get_user(user_id=alias["id"])["username"] == "opds__cwa"


def test_sync_does_not_take_a_real_account_for_a_collision_alias(user_db, role_required):
    other = user_db.create_user(username="opds__cwa", auth_source="cwa")

    sync_cwa_users_from_rows(user_db, [("opds", 0, ""), ("opds__cwa", 2, "")])

    assert user_db.get_user(user_id=other["id"])["username"] == "opds__cwa"


@pytest.mark.parametrize(
    ("local_user", "stored_name"),
    [
        ({"username": "me", "email": "reader@example.invalid"}, "me"),
        ({"username": "reader", "email": "someone@example.invalid"}, "reader__cwa"),
    ],
)
def test_a_session_survives_when_the_local_name_differs(app, user_db, local_user, stored_name):
    """Linking by email or aliasing must not change the name looked up in app.db."""
    user_db.create_user(auth_source="builtin", **local_user)
    client = app.test_client()

    assert _login(client, "reader").status_code == 200
    assert user_db.get_user(username=stored_name)["auth_source"] == "cwa"
    assert _signed_in(client)


@pytest.mark.parametrize("allowed_first", [True, False])
def test_a_refused_account_cannot_take_an_allowed_accounts_user(
    user_db, role_required, allowed_first
):
    rows = [("boss", 1, "x@example.invalid"), ("opds", 0, "x@example.invalid")]

    for _ in range(2):
        sync_cwa_users_from_rows(user_db, rows if allowed_first else rows[::-1])

    assert [(u["username"], u["role"]) for u in user_db.list_users()] == [("boss", "admin")]


def test_two_refused_accounts_sharing_an_email_keep_their_own_users(user_db, role_required):
    user_db.create_user(username="opds", auth_source="cwa", email="x@example.invalid")

    sync_cwa_users_from_rows(
        user_db, [("opds2", 0, "x@example.invalid"), ("opds", 0, "x@example.invalid")]
    )

    assert [u["username"] for u in user_db.list_users()] == ["opds"]


def test_sync_clears_a_refused_users_removed_email(user_db, role_required):
    user = user_db.create_user(username="opds", auth_source="cwa", email="old@example.invalid")

    sync_cwa_users_from_rows(user_db, [("opds", 0, "")])

    assert user_db.get_user(user_id=user["id"])["email"] is None


@pytest.mark.parametrize("allowed_first", [True, False])
@pytest.mark.parametrize("opds_role", [0, 2])
def test_a_moved_email_does_not_hand_one_accounts_user_to_another(
    user_db, role_required, opds_role, allowed_first
):
    opds = user_db.create_user(username="opds", auth_source="cwa", email="x@example.invalid")
    rows = [("reader", 2, "x@example.invalid"), ("opds", opds_role, "")]

    sync_cwa_users_from_rows(user_db, rows if allowed_first else rows[::-1])

    assert user_db.get_user(user_id=opds["id"])["username"] == "opds"
    assert user_db.get_user(user_id=opds["id"])["email"] is None
    assert user_db.get_user(username="reader")["id"] != opds["id"]


@pytest.mark.parametrize("allowed_first", [True, False])
@pytest.mark.parametrize("opds_role", [0, 2])
def test_a_moved_email_does_not_hand_over_an_aliased_user(
    user_db, role_required, opds_role, allowed_first
):
    """An account stored under an alias keeps its user when its old email moves on."""
    user_db.create_user(username="opds", auth_source="builtin")
    alias = user_db.create_user(username="opds__cwa", auth_source="cwa", email="x@example.invalid")
    rows = [("reader", 2, "x@example.invalid"), ("opds", opds_role, "new@example.invalid")]

    sync_cwa_users_from_rows(user_db, rows if allowed_first else rows[::-1])

    assert user_db.get_user(user_id=alias["id"])["username"] == "opds__cwa"
    assert user_db.get_user(user_id=alias["id"])["email"] == "new@example.invalid"
    assert user_db.get_user(username="reader")["id"] != alias["id"]


def test_a_refused_account_does_not_take_an_aliased_user_by_email(user_db, role_required):
    """A shared email does not link one refused account to another's alias."""
    user_db.create_user(username="opds", auth_source="builtin")
    alias = user_db.create_user(username="opds__cwa", auth_source="cwa", email="x@example.invalid")

    sync_cwa_users_from_rows(
        user_db, [("other", 0, "x@example.invalid"), ("opds", 0, "x@example.invalid")]
    )

    assert user_db.get_user(user_id=alias["id"])["username"] == "opds__cwa"


def test_login_does_not_take_an_aliased_user_by_email(app, user_db):
    """Sign-in does not rename another account's alias to follow an email."""
    user_db.create_user(username="opds", auth_source="builtin")
    alias = user_db.create_user(
        username="opds__cwa", auth_source="cwa", email="reader@example.invalid"
    )

    assert _login(app.test_client(), "reader").status_code == 200

    assert user_db.get_user(user_id=alias["id"])["username"] == "opds__cwa"
    assert user_db.get_user(username="reader")["id"] != alias["id"]


@pytest.mark.parametrize("sync", [True, False])
def test_an_alias_lookup_skips_a_real_account_with_that_name(
    app, user_db, cwa_db, role_required, sync
):
    """A real `reader__cwa` account is not reused as the alias of `reader`."""
    with closing(sqlite3.connect(cwa_db)) as conn, conn:
        conn.execute(
            "INSERT INTO user VALUES (?, ?, ?, ?)",
            ("reader__cwa", "", 2, "real@example.invalid"),
        )
    user_db.create_user(username="reader", auth_source="builtin")
    real = user_db.create_user(
        username="reader__cwa", auth_source="cwa", email="real@example.invalid"
    )

    if sync:
        sync_cwa_users_from_rows(
            user_db,
            [("reader", 2, "reader@example.invalid"), ("reader__cwa", 2, "real@example.invalid")],
        )
    else:
        assert _login(app.test_client(), "reader").status_code == 200

    assert user_db.get_user(user_id=real["id"])["email"] == "real@example.invalid"
    assert user_db.get_user(username="reader__cwa_1")["email"] == "reader@example.invalid"


def test_login_does_not_take_another_accounts_user_by_email(app, user_db):
    other = user_db.create_user(username="opds", auth_source="cwa", email="reader@example.invalid")

    assert _login(app.test_client(), "reader").status_code == 200

    assert user_db.get_user(user_id=other["id"])["username"] == "opds"
    assert user_db.get_user(username="reader")["id"] != other["id"]


@pytest.mark.parametrize("reader_first", [True, False])
@pytest.mark.parametrize("name", ["opds", "opds__cwa"])
def test_sync_leaves_a_local_user_named_after_another_account(
    user_db, role_required, name, reader_first
):
    """A matching email does not link a local user whose name is another account's."""
    local = user_db.create_user(
        username=name, auth_source="builtin", email="reader@example.invalid"
    )
    rows = [("reader", 2, "reader@example.invalid"), ("opds", 2, "opds@example.invalid")]

    summaries = [
        sync_cwa_users_from_rows(user_db, rows if reader_first else rows[::-1]) for _ in range(3)
    ]

    assert [summary["deleted"] for summary in summaries] == [0, 0, 0]
    after = user_db.get_user(user_id=local["id"])
    assert (after["username"], after["auth_source"]) == (name, "builtin")
    cwa_emails = [u["email"] for u in user_db.list_users() if u["auth_source"] == "cwa"]
    assert sorted(cwa_emails) == ["opds@example.invalid", "reader@example.invalid"]


@pytest.mark.parametrize("name", ["opds", "opds__cwa"])
def test_login_leaves_a_local_user_named_after_another_account(app, user_db, name):
    local = user_db.create_user(
        username=name, auth_source="builtin", email="reader@example.invalid"
    )

    assert _login(app.test_client(), "reader").status_code == 200

    after = user_db.get_user(user_id=local["id"])
    assert (after["username"], after["auth_source"]) == (name, "builtin")
    assert user_db.get_user(username="reader")["id"] != local["id"]


def test_login_still_follows_a_renamed_account_by_email(app, user_db):
    old = user_db.create_user(username="oldname", auth_source="cwa", email="reader@example.invalid")

    assert _login(app.test_client(), "reader").status_code == 200

    assert user_db.get_user(username="reader")["id"] == old["id"]


@pytest.fixture
def unreadable_wal(tmp_path):
    """An app.db where 'reader' lost the Download role in a WAL that cannot be read."""
    if os.geteuid() == 0:
        pytest.skip("root is not bound by file permissions")
    path = tmp_path / "app.db"
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE user (name TEXT, role INTEGER, email TEXT)")
        writer.execute("INSERT INTO user VALUES ('reader', 2, NULL)")
        writer.commit()
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("UPDATE user SET role = 0")
        writer.commit()
        wal = tmp_path / "app.db-wal"
        wal.chmod(0)
        try:
            yield path
        finally:
            wal.chmod(0o600)


def test_an_unreadable_wal_does_not_keep_a_removed_role(unreadable_wal, role_required):
    with pytest.raises(sqlite3.OperationalError):
        cwa_user_sync.cwa_session_may_continue(unreadable_wal, "reader")


def test_sync_does_not_create_a_user_from_a_stale_role(
    unreadable_wal, user_db, role_required, monkeypatch
):
    monkeypatch.setattr(admin_routes, "CWA_DB_PATH", unreadable_wal)

    with pytest.raises(sqlite3.OperationalError):
        admin_routes._sync_all_cwa_users(user_db)

    assert user_db.get_user(username="reader") is None

    role_required(False)
    admin_routes._sync_all_cwa_users(user_db)

    assert user_db.get_user(username="reader") is not None
