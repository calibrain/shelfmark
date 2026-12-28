"""The endpoint that serves a user's avatar picture."""

from __future__ import annotations

from typing import Any

import pytest
from flask import Flask

from shelfmark.core import avatar_routes
from shelfmark.core.user_db import UserDB

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
URL = "https://img.example.com/a.png"


class FakeCache:
    """Stands in for the image cache; records what was fetched."""

    def __init__(self) -> None:
        self.data: bytes | None = PNG
        self.failed = False
        self.recorded: list[str] = []
        self.fetched: list[str] = []
        self.keys: list[str] = []
        self.trusted: list[str | None] = []

    def get(self, _key: str) -> None:
        return None

    def has_failed(self, _key: str) -> bool:
        return self.failed

    def put_negative(self, key: str, *, transient: bool = False) -> None:
        """Remember which keys the route marked as failed."""
        assert transient
        self.recorded.append(key)

    def fetch_and_cache(
        self, key: str, url: str, *, trusted_url: str | None = None
    ) -> tuple[bytes, str] | None:
        """Record the request and answer with ``data``."""
        self.keys.append(key)
        self.trusted.append(trusted_url)
        self.fetched.append(url)
        return None if self.data is None else (self.data, "image/svg+xml")


@pytest.fixture
def cache(monkeypatch):
    fake = FakeCache()
    monkeypatch.setattr(avatar_routes, "get_image_cache", lambda: fake)
    return fake


@pytest.fixture
def user_db(tmp_path):
    db = UserDB(str(tmp_path / "users.db"))
    db.initialize()
    return db


@pytest.fixture
def user(user_db):
    return user_db.create_user(username="alice", avatar_url=URL)


def _get(user_db: UserDB, user_id: int, **session_values: Any):
    app = Flask(__name__)
    app.secret_key = "test"
    avatar_routes.register_avatar_routes(app, user_db, login_required=lambda f: f)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(session_values)
    return client.get(f"/api/users/{user_id}/avatar")


def test_a_user_gets_their_own_picture(user_db, user, cache):
    response = _get(user_db, user["id"], db_user_id=user["id"])

    assert response.status_code == 200
    assert response.data == PNG
    assert response.mimetype == "image/png"
    assert cache.fetched == [URL]


def test_an_admin_gets_another_users_picture(user_db, user, cache):
    assert _get(user_db, user["id"], db_user_id=user["id"] + 1, is_admin=True).status_code == 200


def test_another_user_does_not(user_db, user, cache):
    assert _get(user_db, user["id"], db_user_id=user["id"] + 1).status_code == 404
    assert cache.fetched == []


@pytest.mark.parametrize("data", [None, b"<svg xmlns='http://www.w3.org/2000/svg'/>"])
def test_only_a_raster_image_is_served(user_db, user, cache, data):
    cache.data = data

    assert _get(user_db, user["id"], db_user_id=user["id"]).status_code == 404


def test_a_picture_that_just_failed_is_not_fetched_again(user_db, user, cache):
    cache.failed = True

    assert _get(user_db, user["id"], db_user_id=user["id"]).status_code == 404
    assert cache.fetched == []


def test_a_fetch_that_records_nothing_is_remembered(user_db, user, cache):
    cache.data = None

    assert _get(user_db, user["id"], db_user_id=user["id"]).status_code == 404
    assert cache.recorded == cache.keys


def test_changing_the_provider_drops_the_cached_picture(user_db, user, cache, monkeypatch):
    for issuer in ("http://old.lan", "http://new.lan"):
        monkeypatch.setattr(
            avatar_routes.app_config, "get", lambda _key, _default=None, value=issuer: value
        )
        _get(user_db, user["id"], db_user_id=user["id"])

    assert cache.keys[0] != cache.keys[1]


def test_the_provider_is_trusted_and_kept_apart_from_covers(user_db, user, cache, monkeypatch):
    monkeypatch.setattr(
        avatar_routes.app_config, "get", lambda _key, _default=None: "http://idp.lan/discovery"
    )

    _get(user_db, user["id"], db_user_id=user["id"])

    assert cache.trusted == ["http://idp.lan/discovery"]
    assert cache.keys[0] != avatar_routes.cover_cache_key(URL)


def test_no_picture_is_not_fetched(user_db, cache):
    plain = user_db.create_user(username="bob")

    assert _get(user_db, plain["id"], db_user_id=plain["id"]).status_code == 404
    assert cache.fetched == []


def test_the_path_changes_with_the_picture():
    first = avatar_routes.avatar_path({"id": 3, "avatar_url": URL})
    second = avatar_routes.avatar_path({"id": 3, "avatar_url": URL + "?v=2"})

    assert first != second
    assert first.startswith("/api/users/3/avatar?v=")
    assert avatar_routes.avatar_path({"id": 3, "avatar_url": None}) is None
