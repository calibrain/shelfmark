"""A throttled Hardcover lookup in the auto-download pass is an error, not a skip."""

import pytest

from shelfmark.core import auto_download
from shelfmark.core.cache import get_metadata_cache
from shelfmark.core.config import config as app_config
from shelfmark.core.user_db import UserDB
from shelfmark.metadata_providers import BookMetadata
from shelfmark.metadata_providers.hardcover import HardcoverProvider, HardcoverRateLimitError

INSTANCE_TOKEN = "hc_pat_" + "i" * 32
FIRST_TOKEN = "hc_pat_" + "c" * 32
SECOND_TOKEN = "hc_pat_" + "d" * 32


def test_a_throttled_lookup_is_an_error_not_a_skip(monkeypatch):
    """'skipped: book not found in provider' hid every 429 in the cycle summary."""

    def throttled_query(self, query, variables, *, raise_on_error=False):
        if raise_on_error:
            raise HardcoverRateLimitError("Hardcover rate limit still hit after 3 attempts")
        return None

    monkeypatch.setattr(HardcoverProvider, "_execute_query", throttled_query)
    get_metadata_cache().clear()  # get_book is cached by id
    monkeypatch.setattr(
        "shelfmark.metadata_providers.get_provider",
        lambda *a, **k: HardcoverProvider(api_key="hc_pat_" + "a" * 32),
    )
    monkeypatch.setattr("shelfmark.metadata_providers.get_provider_kwargs", lambda *a, **k: {})
    monkeypatch.setattr("shelfmark.metadata_providers.is_provider_registered", lambda *a: True)

    outcome = auto_download.auto_download_request(
        None,  # type: ignore[arg-type]
        {"id": 5, "book_data": {"provider": "hardcover", "provider_id": "7"}},
        sources=[],
        content_type="ebook",
        min_seeders=1,
        queue_release=lambda *a, **k: (True, None),
        admin_user_id=1,
    )

    assert outcome.status == "error"


def test_the_lookup_uses_the_sync_token_when_no_metadata_key_is_set(monkeypatch):
    """Sync works with only the sync token, so the lookup it triggers must too."""
    token = "hc_pat_" + "b" * 32

    class _Config:
        def get(self, key, default=None, user_id=None):
            return {"HARDCOVER_SYNC_TOKEN": token}.get(key, default)

    seen = {}

    def fake_get_book(self, book_id):
        seen["key"] = self.api_key
        return None

    monkeypatch.setattr("shelfmark.metadata_providers.hardcover.app_config", _Config())
    monkeypatch.setattr(HardcoverProvider, "get_book", fake_get_book)

    auto_download.auto_download_request(
        None,  # type: ignore[arg-type]
        {"id": 5, "book_data": {"provider": "hardcover", "provider_id": "7"}},
        sources=[],
        content_type="ebook",
        min_seeders=1,
        queue_release=lambda *a, **k: (True, None),
        admin_user_id=1,
    )

    assert seen["key"] == token


@pytest.fixture
def user_db(tmp_path, monkeypatch):
    """A user database the real config reads per-user settings from, with no instance token."""
    db = UserDB(str(tmp_path / "users.db"))
    db.initialize()
    app_config._ensure_loaded()
    monkeypatch.setattr(app_config, "_user_db", db)
    monkeypatch.setattr(app_config, "_user_settings_cache", {})
    monkeypatch.setitem(app_config._cache, "HARDCOVER_API_KEY", "")
    monkeypatch.setitem(app_config._cache, "HARDCOVER_SYNC_TOKEN", "")
    return db


@pytest.fixture
def lookups(monkeypatch):
    """The (token, own_account) of each lookup; the book is found only with a token."""
    seen = []

    def fake_get_book(self, book_id):
        seen.append((self.api_key, self._own_account))
        if not self.api_key:
            return None
        return BookMetadata(provider="hardcover", provider_id=book_id, title="Dune")

    monkeypatch.setattr(HardcoverProvider, "get_book", fake_get_book)
    return seen


def _request_from(user_db, username, token):
    user = user_db.create_user(username=username)
    if token:
        user_db.set_user_settings(user["id"], {"HARDCOVER_SYNC_TOKEN": token})
    return user_db.create_request(
        user_id=user["id"],
        content_type="ebook",
        request_level="book",
        policy_mode="request_book",
        book_data={"title": "Dune", "author": "A", "provider": "hardcover", "provider_id": "7"},
    )


def _download(user_db, row, providers):
    return auto_download.auto_download_request(
        user_db,
        row,
        sources=[],
        content_type="ebook",
        min_seeders=1,
        queue_release=lambda *a, **k: (True, None),
        admin_user_id=1,
        providers=providers,
    )


def _library_check(user_db, row, providers):
    return auto_download.close_awaiting_request_in_library(
        user_db, row, "ebook", admin_user_id=1, providers=providers
    )


@pytest.mark.parametrize("lookup", [_download, _library_check])
def test_each_user_is_looked_up_with_their_own_token(user_db, lookups, lookup):
    """Sync creates requests with a user's token, so their lookups must use it too."""
    first = _request_from(user_db, "first", FIRST_TOKEN)
    second = _request_from(user_db, "second", SECOND_TOKEN)
    providers: dict = {}

    outcomes = [lookup(user_db, row, providers) for row in (first, second, first)]

    assert lookups == [(FIRST_TOKEN, True), (SECOND_TOKEN, True), (FIRST_TOKEN, True)]
    assert len(providers) == 2
    assert all(o is None or o.detail != "book not found in provider" for o in outcomes)


def test_a_user_without_a_token_does_not_get_another_users_provider(user_db, lookups):
    first = _request_from(user_db, "first", FIRST_TOKEN)
    other = _request_from(user_db, "other", None)
    providers: dict = {}

    _download(user_db, first, providers)
    outcome = _download(user_db, other, providers)

    assert lookups == [(FIRST_TOKEN, True), ("", False)]
    assert outcome.detail == "book not found in provider"


@pytest.mark.parametrize("setting", ["HARDCOVER_API_KEY", "HARDCOVER_SYNC_TOKEN"])
def test_an_instance_token_wins_over_the_users_own(user_db, lookups, monkeypatch, setting):
    monkeypatch.setitem(app_config._cache, setting, INSTANCE_TOKEN)
    row = _request_from(user_db, "first", FIRST_TOKEN)

    _download(user_db, row, {})

    assert lookups == [(INSTANCE_TOKEN, False)]


@pytest.mark.parametrize("setting", ["HARDCOVER_API_KEY", "HARDCOVER_SYNC_TOKEN"])
def test_a_blank_instance_token_leaves_the_users_own(user_db, lookups, monkeypatch, setting):
    monkeypatch.setitem(app_config._cache, setting, "   ")
    row = _request_from(user_db, "first", FIRST_TOKEN)

    _download(user_db, row, {})

    assert lookups == [(FIRST_TOKEN, True)]
