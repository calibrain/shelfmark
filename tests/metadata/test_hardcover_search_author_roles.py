"""Search hits with ambiguous contribution roles use verified book credits."""

from typing import Any
from unittest.mock import patch

import pytest
import requests

from shelfmark.core.cache import get_metadata_cache
from shelfmark.metadata_providers import MetadataSearchOptions
from shelfmark.metadata_providers.hardcover import HardcoverProvider


def _hit(
    number: int, names: list[str | None], roles: list[str | None] | None = None
) -> dict[str, Any]:
    return {
        "document": {
            "id": number,
            "title": f"Book {number}",
            "author_names": names,
            "contribution_types": roles,
        }
    }


def _credits(number: int, *names: str) -> dict[str, Any]:
    return {"id": number, "contributions": [{"author": {"name": name}} for name in names]}


def _search(hits: list[dict[str, Any]], details: dict[str, Any] | None):
    get_metadata_cache().clear()
    provider = HardcoverProvider(api_key="test-token")
    payload = {"search": {"results": {"hits": hits, "found": len(hits)}}}
    with (
        patch.object(provider, "_execute_search_query", return_value=payload),
        patch.object(provider, "_execute_query", return_value=details) as lookup,
    ):
        result = provider.search_paginated(MetadataSearchOptions(query="Book"))
    return result, lookup


def test_ambiguous_search_credits_are_resolved_in_one_batch():
    result, lookup = _search(
        [
            _hit(12, ["A Reader", "R. A. Writer", "Another Reader"], ["Author", "Narrator"]),
            _hit(13, ["Wrong Person", "Coauthor"]),
            _hit(12, ["A Reader", "R. A. Writer"]),
            _hit(14, ["Writer One", "Reader", "Writer Two"], ["Author", "Narrator", "Author"]),
        ],
        {
            "books": [
                _credits(99, "Other Book"),
                _credits(13, "Coauthor"),
                _credits(12, "R. A.  Writer"),
            ]
        },
    )
    assert [book.authors for book in result.books] == [
        ["R. A. Writer"],
        ["Coauthor"],
        ["R. A. Writer"],
        ["Writer One", "Writer Two"],
    ]
    assert result.books[0].search_author == "Writer"
    lookup.assert_called_once()
    query, variables = lookup.call_args.args
    assert variables == {"ids": [12, 13]}
    assert 'contribution: {_eq: "Author"}' in query


@pytest.mark.parametrize("details", [None, {"books": []}, {"books": [_credits(1)]}])
def test_missing_verified_credits_preserve_search_result(details):
    result, lookup = _search([_hit(1, ["Narrator", "Another Narrator"], ["Author"])], details)
    assert len(result.books) == 1
    assert result.books[0].title == "Book 1"
    assert result.books[0].authors == []
    assert result.books[0].search_author is None
    assert result.total_found == 1
    lookup.assert_called_once()


def test_unusable_search_credits_do_not_hide_other_results():
    result, _ = _search(
        [_hit(1, ["Narrator"]), _hit(2, ["Unknown"]), _hit(3, ["Writer"], ["Author"])],
        {
            "books": [
                None,
                {"id": 1, "contributions": [None, {"author": None}]},
                _credits(2, "Author"),
            ]
        },
    )
    assert [book.authors for book in result.books] == [[], ["Author"], ["Writer"]]


def test_aligned_author_and_narrator_roles_need_no_lookup():
    result, lookup = _search(
        [
            _hit(1, ["Writer", "Narrator"], ["Author", "Narrator"]),
            _hit(2, ["Reader"], ["Narrator"]),
        ],
        None,
    )
    assert [book.authors for book in result.books] == [["Writer"], []]
    lookup.assert_not_called()


@pytest.mark.parametrize(
    ("names", "roles"),
    [
        (["R. A. Writer", "Reader"], ["Author", None]),
        ([None, "R. A. Writer"], ["Author", "Author"]),
    ],
)
def test_ambiguous_credit_preserves_other_verified_authors(names, roles):
    result, lookup = _search([_hit(1, names, roles)], None)
    assert result.books[0].authors == ["R. A. Writer"]
    assert result.books[0].search_author == "Writer"
    lookup.assert_called_once()


def test_verified_detail_can_replace_partial_index_credits():
    result, lookup = _search(
        [_hit(1, ["R. A. Writer", "Other Writer"], ["Author", None])],
        {"books": [_credits(1, "R. A. Writer", "Other Writer")]},
    )
    assert result.books[0].authors == ["R. A. Writer", "Other Writer"]
    lookup.assert_called_once()


def test_malformed_supplemental_response_preserves_page_and_can_be_retried():
    get_metadata_cache().clear()
    provider = HardcoverProvider(api_key="test-token")
    hits = [_hit(1, ["Unknown"]), _hit(2, ["Writer"], ["Author"])]
    payload = {"search": {"results": {"hits": hits, "found": 50}}}
    malformed = requests.Response()
    malformed.status_code = 200
    malformed._content = b"[]"
    recovered = requests.Response()
    recovered.status_code = 200
    recovered._content = (
        b'{"data":{"books":[{"id":1,"contributions":[{"author":{"name":"Author"}}]}]}}'
    )
    options = MetadataSearchOptions(query="Book", page=2)

    with (
        patch.object(provider, "_execute_search_query", return_value=payload) as search,
        patch.object(provider, "_post_with_backoff", side_effect=[malformed, recovered]) as details,
    ):
        first = provider.search_paginated(options)
        second = provider.search_paginated(options)
        third = provider.search_paginated(options)

    assert [book.authors for book in first.books] == [[], ["Writer"]]
    assert (first.page, first.total_found, first.has_more) == (2, 50, True)
    assert [book.authors for book in second.books] == [["Author"], ["Writer"]]
    assert third.books == second.books
    search.assert_called_once()
    assert details.call_count == 2
