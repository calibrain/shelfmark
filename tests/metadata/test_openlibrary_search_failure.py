"""A failed Open Library search is an error, not an empty result (#1970)."""

import pytest
import requests

import shelfmark.metadata_providers.openlibrary as openlibrary_module
from shelfmark.core.cache import get_metadata_cache
from shelfmark.metadata_providers import (
    MetadataProviderUnavailableError,
    MetadataSearchOptions,
)
from shelfmark.metadata_providers.openlibrary import OpenLibraryProvider

OPTIONS = MetadataSearchOptions(query="language and power")
DOC = {"key": "/works/OL1W", "title": "Language and Power", "author_name": ["Norman Fairclough"]}


class _Response:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code), response=self)

    def json(self):
        if self._payload is None:
            raise ValueError("not JSON")
        return self._payload


class _Session:
    """Answer each request with the next response, or raise it."""

    def __init__(self, *answers):
        self.answers = list(answers)

    def get(self, *_args, **_kwargs):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(openlibrary_module._rate_limiter, "wait_if_needed", lambda: None)
    get_metadata_cache().clear()
    yield
    get_metadata_cache().clear()


def _provider(*answers):
    provider = OpenLibraryProvider()
    provider.session = _Session(*answers)
    return provider


@pytest.mark.parametrize(
    "failure",
    [
        _Response(503),
        _Response(500),
        _Response(200),
        requests.Timeout(),
        requests.ConnectionError(),
    ],
    ids=["503", "500", "not-json", "timeout", "connection"],
)
def test_failed_search_raises_and_the_next_one_asks_again(failure):
    provider = _provider(failure, _Response(payload={"docs": [DOC]}))

    with pytest.raises(MetadataProviderUnavailableError, match="Open Library search failed"):
        provider.search(OPTIONS)

    assert [book.title for book in provider.search(OPTIONS)] == ["Language and Power"]


def test_search_without_matches_is_still_empty():
    assert _provider(_Response(payload={"docs": []})).search(OPTIONS) == []
