import pytest
from flask import Flask

from shelfmark.core.metadata_routes import register_metadata_routes
from shelfmark.metadata_providers import get_provider, get_provider_kwargs
from shelfmark.providers import ProviderState, get_statuses, load_providers
from tests.providers.conftest import write_provider

CODE = """
from shelfmark.plugin_api import (
    BookMetadata,
    MetadataProvider,
    register_provider,
    register_provider_kwargs,
)

@register_provider("boom_meta")
class Provider(MetadataProvider):
    name = "boom_meta"
    display_name = "Boom"
    requires_auth = False

    def __init__(self, **kwargs):
        if kwargs.get("fail_init"):
            raise KeyError("init")

    def search(self, options):
        return {{}}["missing"]

    def get_book(self, book_id):
        if book_id == "value":
            raise ValueError("no such book")
        return None.attribute

    def search_by_isbn(self, isbn):
        return {{}}["missing"]

    def is_available(self):
        raise AttributeError("availability")

@register_provider_kwargs("boom_meta")
def _kwargs():
    {kwargs_body}
"""

MANIFEST = {
    "id": "boom_meta",
    "name": "Boom",
    "version": "1",
    "provides": ["metadata_provider"],
}


@pytest.fixture
def loaded(providers_dir):
    def load(kwargs_body: str = "return {}"):
        write_provider(
            providers_dir, "boom_meta", CODE.format(kwargs_body=kwargs_body), manifest=MANIFEST
        )
        load_providers(providers_dir)
        assert get_statuses()[0].state is ProviderState.LOADED

    return load


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("shelfmark.metadata_providers.is_provider_enabled", lambda _name: True)
    app = Flask(__name__)
    register_metadata_routes(
        app,
        login_required=lambda f: f,
        resolve_auth_mode=lambda: "none",
        attach_library_ownership=lambda _book, _data: None,
    )
    return app.test_client()


@pytest.mark.parametrize(
    "call",
    [
        lambda p: p.search(None),
        lambda p: p.search_paginated(None),
        lambda p: p.get_book("1"),
        lambda p: p.search_by_isbn("9"),
        lambda p: p.is_available(),
    ],
)
def test_an_unexpected_error_becomes_a_runtime_error(loaded, call):
    loaded()

    with pytest.raises(
        RuntimeError,
        match=r"Metadata provider boom_meta failed \((KeyError|AttributeError|TypeError)\)",
    ):
        call(get_provider("boom_meta"))


def test_an_error_in_the_constructor_is_guarded_too(loaded):
    loaded()

    with pytest.raises(RuntimeError, match="boom_meta failed"):
        get_provider("boom_meta", fail_init=True)


def test_an_error_building_the_arguments_is_guarded_too(loaded):
    loaded(kwargs_body='raise KeyError("settings")')

    with pytest.raises(RuntimeError, match="boom_meta failed"):
        get_provider_kwargs("boom_meta")


def test_errors_the_routes_understand_pass_through_unchanged(loaded):
    loaded()

    with pytest.raises(ValueError, match="no such book"):
        get_provider("boom_meta").get_book("value")
    with pytest.raises(NotImplementedError):
        get_provider("boom_meta").get_book_targets("1")


def test_the_message_does_not_carry_the_original_error_text(loaded):
    loaded()

    with pytest.raises(RuntimeError) as caught:
        get_provider("boom_meta").search(None)

    assert "missing" not in str(caught.value)


def test_the_search_route_reports_a_failed_search_instead_of_crashing(client, loaded):
    loaded()

    response = client.get("/api/metadata/search?query=dune&provider=boom_meta")

    assert response.status_code == 500
    assert response.get_json() == {"error": "Metadata search failed"}


def test_the_book_route_reports_the_provider_failure(client, loaded):
    loaded()

    response = client.get("/api/metadata/book/boom_meta/1")

    assert response.status_code == 503
    assert "boom_meta failed" in response.get_json()["error"]


def test_the_provider_list_survives_a_provider_that_fails_to_report(client, loaded):
    loaded()

    response = client.get("/api/metadata/providers")

    assert response.status_code == 200
    listed = {p["name"]: p for p in response.get_json()["providers"]}
    assert listed["boom_meta"]["available"] is False
    assert "openlibrary" in listed
