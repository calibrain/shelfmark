"""What an account keeps when an external login takes it over."""

from __future__ import annotations

import pytest

from shelfmark.core.external_user_linking import upsert_external_user
from shelfmark.core.user_db import UserDB

PLANTED = {
    "EMAIL_RECIPIENT": "reader@example.net",
    "USER_NOTIFICATION_ROUTES": [{"event": ["all"], "url": "json://example.net/hook"}],
    "BOOK_LANGUAGE": ["en"],
}


@pytest.fixture
def user_db(tmp_path):
    db = UserDB(str(tmp_path / "users.db"))
    db.initialize()
    return db


def _sign_in(user_db):
    user, _ = upsert_external_user(
        user_db,
        auth_source="oidc",
        username="alice",
        role=None,
        sync_role=False,
        email="alice@example.org",
        subject_field="oidc_subject",
        subject="subject-alice",
        allow_email_link=True,
        collision_strategy="suffix",
    )
    return user


@pytest.mark.parametrize(
    ("role", "password_hash", "kept"),
    [
        ("user", "a-hash", {"BOOK_LANGUAGE"}),
        ("user", None, set(PLANTED)),
        ("admin", "a-hash", set(PLANTED)),
    ],
)
def test_delivery_settings_go_with_the_password(user_db, role, password_hash, kept):
    """Whoever held the password could have pointed deliveries at themselves."""
    local = user_db.create_user(
        username="mallory", email="alice@example.org", role=role, password_hash=password_hash
    )
    user_db.set_user_settings(local["id"], PLANTED)

    assert _sign_in(user_db)["id"] == local["id"]
    assert set(user_db.get_user_settings(local["id"])) == kept
