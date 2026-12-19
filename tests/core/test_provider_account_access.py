"""Only an admin may use the metadata provider's own account (Hardcover lists and shelves)."""

from __future__ import annotations

import importlib
from unittest.mock import patch

import pytest

from shelfmark.metadata_providers.hardcover import HardcoverProvider
from tests.core.sessions import sign_in


@pytest.fixture(scope="module")
def main_module():
    """Import `shelfmark.main` with background startup disabled."""
    with patch("shelfmark.download.orchestrator.start"):
        import shelfmark.main as main

        importlib.reload(main)
        return main


@pytest.fixture
def provider(monkeypatch):
    instance = HardcoverProvider(api_key="test-token")
    calls: dict[str, list] = {"searched": [], "targets": [], "batch": [], "set": [], "options": []}

    def _search_paginated(options):
        from shelfmark.metadata_providers import SearchResult

        calls["searched"].append(options)
        return SearchResult(books=[], page=options.page, total_found=0, has_more=False)

    monkeypatch.setattr(instance, "search_paginated", _search_paginated)
    monkeypatch.setattr(instance, "is_available", lambda: True)
    monkeypatch.setattr(
        instance,
        "get_book_targets",
        lambda book_id: calls["targets"].append(book_id) or [{"value": "list:1", "label": "Mine"}],
    )
    monkeypatch.setattr(
        instance,
        "get_book_targets_batch",
        lambda ids: calls["batch"].append(ids) or {i: [{"value": "list:1"}] for i in ids},
    )
    monkeypatch.setattr(
        instance,
        "set_book_target_state",
        lambda book_id, target, *, selected: (
            calls["set"].append((book_id, target, selected)) or {"changed": True}
        ),
    )
    monkeypatch.setattr(
        instance,
        "get_search_field_options",
        lambda field_key, query=None: (
            calls["options"].append(field_key) or [{"value": "status:1", "label": "Want to Read"}]
        ),
    )
    instance.calls = calls  # type: ignore[attr-defined]
    return instance


@pytest.fixture
def client(main_module, provider):
    with (
        patch("shelfmark.metadata_providers.get_provider", return_value=provider),
        patch("shelfmark.metadata_providers.is_provider_registered", return_value=True),
        patch("shelfmark.metadata_providers.is_provider_enabled", return_value=True),
        patch("shelfmark.metadata_providers.get_provider_kwargs", return_value={}),
    ):
        yield main_module.app.test_client()


def _session(client, *, is_admin: bool) -> None:
    sign_in(client, user_id="someone", is_admin=is_admin)


def _as(main_module, client, *, is_admin: bool, auth_mode: str = "builtin"):
    _session(client, is_admin=is_admin)
    return patch.object(main_module, "get_auth_mode", return_value=auth_mode)


class TestTargets:
    def test_a_user_sees_no_targets_and_the_account_is_not_asked(
        self, main_module, client, provider
    ) -> None:
        with _as(main_module, client, is_admin=False):
            single = client.get("/api/metadata/book/hardcover/42/targets")
            batch = client.post(
                "/api/metadata/book/hardcover/targets/batch", json={"book_ids": [1, 2]}
            )

        assert single.json == {"options": []}
        assert batch.json == {"results": {"1": [], "2": []}}
        assert provider.calls["targets"] == []
        assert provider.calls["batch"] == []

    def test_a_user_cannot_change_a_list(self, main_module, client, provider) -> None:
        with _as(main_module, client, is_admin=False):
            resp = client.put(
                "/api/metadata/book/hardcover/42/targets",
                json={"target": "list:1", "selected": True},
            )

        assert resp.status_code == 403
        assert provider.calls["set"] == []

    def test_an_admin_keeps_targets(self, main_module, client, provider) -> None:
        with _as(main_module, client, is_admin=True):
            single = client.get("/api/metadata/book/hardcover/42/targets")
            put = client.put(
                "/api/metadata/book/hardcover/42/targets",
                json={"target": "list:1", "selected": True},
            )

        assert single.json == {"options": [{"value": "list:1", "label": "Mine"}]}
        assert put.status_code == 200
        assert provider.calls["set"] == [("42", "list:1", True)]

    def test_with_no_authentication_the_one_user_keeps_targets(
        self, main_module, client, provider
    ) -> None:
        with _as(main_module, client, is_admin=False, auth_mode="none"):
            single = client.get("/api/metadata/book/hardcover/42/targets")

        assert single.json == {"options": [{"value": "list:1", "label": "Mine"}]}


class TestListField:
    def test_a_user_gets_no_list_options(self, main_module, client, provider) -> None:
        with _as(main_module, client, is_admin=False):
            resp = client.get("/api/metadata/field-options?provider=hardcover&field=hardcover_list")

        assert resp.json == {"options": []}
        assert provider.calls["options"] == []

    def test_a_user_still_gets_public_suggestions(self, main_module, client, provider) -> None:
        with _as(main_module, client, is_admin=False):
            resp = client.get("/api/metadata/field-options?provider=hardcover&field=author&query=x")

        assert resp.json["options"]
        assert provider.calls["options"] == ["author"]

    def test_an_admin_gets_the_list_options(self, main_module, client, provider) -> None:
        with _as(main_module, client, is_admin=True):
            resp = client.get("/api/metadata/field-options?provider=hardcover&field=hardcover_list")

        assert resp.json["options"]

    def test_a_user_cannot_browse_a_list_by_asking_for_it(
        self, main_module, client, provider
    ) -> None:
        with _as(main_module, client, is_admin=False):
            client.get("/api/metadata/search?provider=hardcover&hardcover_list=status:1&query=dune")

        (options,) = provider.calls["searched"]
        assert "hardcover_list" not in options.fields

    def test_a_user_can_still_search_with_public_fields(
        self, main_module, client, provider
    ) -> None:
        with _as(main_module, client, is_admin=False):
            client.get("/api/metadata/search?provider=hardcover&author=id:1&query=dune")

        (options,) = provider.calls["searched"]
        assert options.fields == {"author": "id:1"}

    def test_an_admin_can_browse_a_list(self, main_module, client, provider) -> None:
        with _as(main_module, client, is_admin=True):
            client.get("/api/metadata/search?provider=hardcover&hardcover_list=status:1&query=dune")

        (options,) = provider.calls["searched"]
        assert options.fields["hardcover_list"] == "status:1"


class TestOwnAccount:
    """A user who connected their own Hardcover account uses it for lists and shelves."""

    def _own(self, main_module, client, provider, *, is_admin: bool, token="hc_pat_own"):
        sign_in(client, user_id="someone", is_admin=is_admin)
        created: list[dict] = []

        def _get_provider(name, **kwargs):
            created.append({"name": name, **kwargs})
            return provider

        return created, [
            patch.object(main_module, "get_auth_mode", return_value="builtin"),
            patch.object(main_module.app_config, "get_user_override", return_value=token),
            patch("shelfmark.metadata_providers.get_provider", side_effect=_get_provider),
        ]

    def _enter(self, patches):
        for item in patches:
            item.start()

    def _exit(self, patches):
        for item in patches:
            item.stop()

    def test_a_user_with_their_own_account_gets_their_targets(
        self, main_module, client, provider
    ) -> None:
        created, patches = self._own(main_module, client, provider, is_admin=False)
        self._enter(patches)
        try:
            resp = client.get("/api/metadata/book/hardcover/42/targets")
        finally:
            self._exit(patches)

        assert resp.json == {"options": [{"value": "list:1", "label": "Mine"}]}
        assert created == [{"name": "hardcover", "api_key": "hc_pat_own", "own_account": True}]

    def test_a_user_with_their_own_account_can_change_their_list(
        self, main_module, client, provider
    ) -> None:
        _created, patches = self._own(main_module, client, provider, is_admin=False)
        self._enter(patches)
        try:
            resp = client.put(
                "/api/metadata/book/hardcover/42/targets",
                json={"target": "list:1", "selected": True},
            )
        finally:
            self._exit(patches)

        assert resp.status_code == 200
        assert provider.calls["set"] == [("42", "list:1", True)]

    def test_a_user_with_their_own_account_gets_their_list_options_and_search(
        self, main_module, client, provider
    ) -> None:
        created, patches = self._own(main_module, client, provider, is_admin=False)
        self._enter(patches)
        try:
            options = client.get(
                "/api/metadata/field-options?provider=hardcover&field=hardcover_list"
            )
            client.get("/api/metadata/search?provider=hardcover&hardcover_list=status:1&query=dune")
        finally:
            self._exit(patches)

        assert options.json["options"]
        (searched,) = provider.calls["searched"]
        assert searched.fields["hardcover_list"] == "status:1"
        assert {"name": "hardcover", "api_key": "hc_pat_own", "own_account": True} in created

    def test_a_pasted_list_url_is_searched_on_the_users_own_account(
        self, main_module, client, provider
    ) -> None:
        """A private list's URL is only visible to its owner's token."""
        from shelfmark.metadata_providers import SearchResult

        sign_in(client, user_id="someone", is_admin=False)
        own_searches: list[str] = []
        own = HardcoverProvider(api_key="hc_pat_own", own_account=True)
        monkey = [
            patch.object(
                own,
                "search_paginated",
                side_effect=lambda options: (
                    own_searches.append(options.query)
                    or SearchResult(books=[], page=1, total_found=0, has_more=False)
                ),
            ),
            patch.object(own, "is_available", return_value=True),
        ]

        def _get_provider(name, **kwargs):
            return own if kwargs.get("own_account") else provider

        patches = [
            patch.object(main_module, "get_auth_mode", return_value="builtin"),
            patch.object(main_module.app_config, "get_user_override", return_value="hc_pat_own"),
            patch("shelfmark.metadata_providers.get_provider", side_effect=_get_provider),
            *monkey,
        ]
        self._enter(patches)
        try:
            url = "https://hardcover.app/@reader/lists/to-read"
            client.get(f"/api/metadata/search?provider=hardcover&query={url}")
            client.get("/api/metadata/search?provider=hardcover&query=dune")
        finally:
            self._exit(patches)

        assert own_searches == ["https://hardcover.app/@reader/lists/to-read"]
        assert [options.query for options in provider.calls["searched"]] == ["dune"]

    def test_a_user_with_no_account_of_their_own_still_gets_nothing(
        self, main_module, client, provider
    ) -> None:
        _created, patches = self._own(main_module, client, provider, is_admin=False, token="")
        self._enter(patches)
        try:
            targets = client.get("/api/metadata/book/hardcover/42/targets")
            put = client.put(
                "/api/metadata/book/hardcover/42/targets",
                json={"target": "list:1", "selected": True},
            )
        finally:
            self._exit(patches)

        assert targets.json == {"options": []}
        assert put.status_code == 403
        assert provider.calls["set"] == []

    def test_an_admin_without_an_account_of_their_own_uses_the_instance_account(
        self, main_module, client, provider
    ) -> None:
        created, patches = self._own(main_module, client, provider, is_admin=True, token="")
        self._enter(patches)
        try:
            resp = client.get("/api/metadata/book/hardcover/42/targets")
        finally:
            self._exit(patches)

        assert resp.json == {"options": [{"value": "list:1", "label": "Mine"}]}
        assert all("own_account" not in call for call in created)


def test_a_list_fetched_for_one_account_is_not_served_to_another(monkeypatch):
    """Cached list answers are kept per account, since a list can be private to its owner."""
    from shelfmark.core.cache import get_metadata_cache

    get_metadata_cache().clear()
    monkeypatch.setattr("shelfmark.metadata_providers.hardcover._OWN_ACCOUNT_IDENTITIES", {})
    queried: list[str] = []

    def _execute_query(self, query, variables):
        del variables
        if "me {" in query:
            return {"me": {"id": self.api_key.upper(), "username": "reader"}}
        queried.append(self.api_key)
        return {}

    monkeypatch.setattr(HardcoverProvider, "_execute_query", _execute_query)

    def _fetch(token: str, *, own: bool) -> None:
        HardcoverProvider(api_key=token, own_account=own)._fetch_list_books_by_id(7, 1, 10)

    _fetch("token-a", own=True)
    _fetch("token-a", own=True)
    _fetch("token-b", own=True)
    _fetch("token-a", own=False)
    _fetch("token-c", own=False)

    # Same account twice is one fetch; another account, and the instance account, each fetch.
    assert queried == ["token-a", "token-b", "token-a"]


def test_a_list_is_not_cached_when_the_account_cannot_be_identified(monkeypatch):
    """With no identity to key on, two accounts must not share an answer."""
    from shelfmark.core.cache import get_metadata_cache

    get_metadata_cache().clear()
    monkeypatch.setattr("shelfmark.metadata_providers.hardcover._OWN_ACCOUNT_IDENTITIES", {})
    queried: list[str] = []

    def _execute_query(self, query, variables):
        del variables
        if "me {" in query:
            return {}
        queried.append(self.api_key)
        return {}

    monkeypatch.setattr(HardcoverProvider, "_execute_query", _execute_query)

    for token in ("token-a", "token-a", "token-b"):
        HardcoverProvider(api_key=token, own_account=True)._fetch_list_books_by_id(7, 1, 10)

    assert queried == ["token-a", "token-a", "token-b"]


def test_changing_a_list_clears_that_accounts_cached_list(monkeypatch):
    """The cached list answer is keyed by account, so the clearing has to be too."""
    from shelfmark.core.cache import get_metadata_cache

    get_metadata_cache().clear()
    monkeypatch.setattr("shelfmark.metadata_providers.hardcover._OWN_ACCOUNT_IDENTITIES", {})
    queried: list[str] = []

    def _execute_query(self, query, variables):
        del variables
        if "me {" in query:
            return {"me": {"id": "7", "username": "reader"}}
        queried.append(query)
        return {}

    monkeypatch.setattr(HardcoverProvider, "_execute_query", _execute_query)
    own = HardcoverProvider(api_key="token-a", own_account=True)

    own._fetch_list_books_by_id(42, 1, 10)
    own._fetch_list_books_by_id(42, 1, 10)
    assert len(queried) == 1

    own._invalidate_book_target_caches(connected_user_id="7", status_ids=set(), list_ids={42})
    own._fetch_list_books_by_id(42, 1, 10)

    assert len(queried) == 2
