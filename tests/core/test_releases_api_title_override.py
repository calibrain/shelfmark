"""GET /api/releases searches for the title the user picked, not the provider's original.

A search result can carry a translated title the provider's own book record does not
use: Hardcover lists "Kinder des Nebels" only as an alternative title of "Mistborn:
The Final Empire", and its `get_book()` derives `search_title="The Final Empire"`
from the original. The release modal sends the title it shows; that title has to win
over the provider's `search_title`, or a German search looks for English releases.
"""

from __future__ import annotations

import importlib
from unittest.mock import patch

import pytest

from shelfmark.core.cache import get_metadata_cache
from shelfmark.metadata_providers import BookMetadata
from shelfmark.metadata_providers.hardcover import HardcoverProvider


@pytest.fixture(scope="module")
def main_module():
    with patch("shelfmark.download.orchestrator.start"):
        import shelfmark.main as main

        importlib.reload(main)
        return main


@pytest.fixture
def client(main_module):
    return main_module.app.test_client()


def _authenticate(client) -> None:
    with client.session_transaction() as sess:
        sess["user_id"] = "alice"
        sess["is_admin"] = False
        sess["db_user_id"] = 7


class _Provider:
    def get_book(self, book_id: str) -> BookMetadata:
        return BookMetadata(
            provider="hardcover",
            provider_id=book_id,
            provider_display_name="Hardcover",
            title="Mistborn: The Final Empire",
            search_title="The Final Empire",
            authors=["Brandon Sanderson"],
        )


def _searched_titles(
    client, main_module, title: str, *, provider=None, **query_params: str
) -> list[str]:
    """Return the title variants the release source was asked to search for."""
    searched: list[str] = []

    class _Source:
        def search(self, book, plan, *, expand_search=False, content_type="ebook"):
            searched.extend(
                variant.title for variant in [*plan.title_variants, *plan.edition_alias_variants]
            )
            return []

        def get_column_config(self):
            from shelfmark.release_sources import _default_column_config

            return _default_column_config()

    with (
        patch.object(main_module, "get_auth_mode", return_value="none"),
        patch("shelfmark.metadata_providers.is_provider_registered", return_value=True),
        patch("shelfmark.metadata_providers.get_provider_kwargs", return_value={}),
        patch("shelfmark.metadata_providers.get_provider", return_value=provider or _Provider()),
        patch(
            "shelfmark.release_sources.list_available_sources",
            return_value=[{"name": "direct_download", "enabled": True}],
        ),
        patch("shelfmark.release_sources.get_source", return_value=_Source()),
        patch("shelfmark.release_sources.source_results_are_releases", return_value=False),
    ):
        resp = client.get(
            "/api/releases",
            query_string={"provider": "hardcover", "book_id": "369692", "title": title}
            | query_params,
        )
    assert resp.status_code == 200
    return searched


def test_searches_the_translated_title_the_user_picked(client, main_module):
    _authenticate(client)

    searched = _searched_titles(client, main_module, "Kinder des Nebels")

    assert searched[0] == "Kinder des Nebels"
    assert "The Final Empire" not in searched


def test_keeps_the_provider_search_title_for_the_original_title(client, main_module):
    _authenticate(client)

    searched = _searched_titles(client, main_module, "Mistborn: The Final Empire")

    assert searched[0] == "The Final Empire"


def test_searches_distinct_editions_for_the_requested_language_and_format(
    client, main_module, monkeypatch
):
    _authenticate(client)
    provider = HardcoverProvider(api_key="fixture-token")
    english = {"language": "English", "code3": "eng"}
    german = {"language": "German", "code2": "de"}
    book = {"id": 369697, "title": "The House Witch and When the Cat Spells War"}

    def execute_query(query, variables, **kwargs):
        assert variables == {"id": 369697}
        if "release_editions:" in query:
            book["release_editions"] = [
                {"title": "When the Cat Spells War", "reading_format_id": 2, "language": english},
                {
                    "title": "The House Witch 3",
                    "reading_format_id": 2,
                    "language": english,
                    "users_count": 20,
                },
                {"title": "  the House Witch 3  ", "reading_format_id": 2, "language": english},
                {
                    "title": "The House Witch, Book Three",
                    "reading_format_id": 4,
                    "language": english,
                },
                {"title": "Die Haushexe 3", "reading_format_id": 2, "language": german},
                {"title": "Unknown Language", "reading_format_id": 2, "language": None},
            ]
        return {"books": [book]}

    monkeypatch.setattr(provider, "_execute_query", execute_query)
    query_params = {
        "book_id": "369697",
        "languages": "English",
        "content_type": "audiobook",
    }

    assert _searched_titles(
        client, main_module, book["title"], provider=provider, **query_params
    ) == [
        book["title"],
        "The House Witch 3",
        "When the Cat Spells War",
    ]

    assert _searched_titles(
        client,
        main_module,
        book["title"],
        provider=provider,
        **(query_params | {"content_type": "ebook"}),
    ) == [book["title"], "The House Witch, Book Three"]
    assert _searched_titles(
        client,
        main_module,
        book["title"],
        provider=provider,
        **(query_params | {"manual_query": "exact search"}),
    ) == ["exact search"]


def test_pages_release_editions_beyond_initial_200_row_limit(client, main_module, monkeypatch):
    get_metadata_cache().clear()
    _authenticate(client)
    provider = HardcoverProvider(api_key="fixture-token")
    french = {"language": "French", "code2": "fr"}
    english = {"language": "English", "code2": "en"}
    first_page = [
        {
            "title": f"Edition {i}",
            "reading_format_id": 2,
            "language": english,
            "users_count": 1,
        }
        for i in range(200)
    ]
    second_page = [
        {
            "title": "Titre Francais",
            "reading_format_id": 4,
            "language": french,
            "users_count": 50,
        }
    ]
    seen_offsets = []

    def execute_query(query, variables, **kwargs):
        if "GetBookReleaseEditions" in query:
            seen_offsets.append(variables["offset"])
            return {"books": [{"release_editions": second_page}]}
        return {
            "books": [
                {
                    "id": 369698,
                    "title": "Primary Title",
                    "release_editions": list(first_page),
                }
            ]
        }

    monkeypatch.setattr(provider, "_execute_query", execute_query)
    searched = _searched_titles(
        client,
        main_module,
        "Primary Title",
        provider=provider,
        book_id="369698",
        languages="French",
        content_type="ebook",
    )
    assert seen_offsets == [200]
    assert searched == ["Primary Title", "Titre Francais"]


def test_keeps_initial_release_editions_when_pagination_times_out(client, main_module, monkeypatch):
    get_metadata_cache().clear()
    _authenticate(client)
    provider = HardcoverProvider(api_key="fixture-token")
    french = {"language": "French", "code2": "fr"}
    first_page = [
        {
            "title": "Titre Francais" if i == 0 else f"Edition {i}",
            "reading_format_id": 4 if i == 0 else 2,
            "language": french,
            "users_count": 50 if i == 0 else 1,
        }
        for i in range(200)
    ]

    seen_offsets = []

    def execute_query(query, variables, **kwargs):
        if "GetBookReleaseEditions" in query:
            seen_offsets.append(variables["offset"])
            raise RuntimeError("Hardcover API request timed out")
        return {
            "books": [
                {
                    "id": 369698,
                    "title": "Primary Title",
                    "release_editions": list(first_page),
                }
            ]
        }

    monkeypatch.setattr(provider, "_execute_query", execute_query)
    searched = _searched_titles(
        client,
        main_module,
        "Primary Title",
        provider=provider,
        book_id="369698",
        languages="French",
        content_type="ebook",
    )
    assert seen_offsets == [200]
    assert searched == ["Primary Title", "Titre Francais"]
