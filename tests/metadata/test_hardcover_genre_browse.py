import pytest

from shelfmark.metadata_providers import BookMetadata, MetadataSearchOptions, SortOrder
from shelfmark.metadata_providers.hardcover import (
    HARDCOVER_GENRE_BROWSE,
    HardcoverProvider,
    _resolve_hardcover_genre,
)


def test_genre_options_are_curated_editorial_order_and_hidden_from_search_by():
    provider = HardcoverProvider(api_key="test-token")

    options = provider.get_search_field_options("genre")

    assert options[0] == {"value": "fantasy", "label": "Fantasy"}
    assert [option["value"] for option in options[:6]] == [
        "fantasy",
        "science-fiction",
        "dystopian",
        "romance",
        "mystery",
        "thriller",
    ]
    assert len(options) == len(HARDCOVER_GENRE_BROWSE)
    assert len(options) == 36
    assert {option["label"] for option in options} >= {
        "Literary Fiction",
        "Children's",
        "Biography",
        "Memoir",
        "Cooking",
        "Travel",
        "Art",
        "Dystopian",
        "War",
        "Nonfiction",
        "Politics",
        "Crime",
        "Music",
        "Health & Fitness",
        "Nature",
    }
    assert "genre" not in {field.key for field in provider.search_fields}
    assert "genre" in provider.hidden_search_fields


def test_resolve_genre_accepts_label_slug_and_alias():
    assert _resolve_hardcover_genre("Science Fiction")[0] == "science-fiction"
    assert _resolve_hardcover_genre("science-fiction")[0] == "science-fiction"
    assert _resolve_hardcover_genre("sci-fi")[0] == "science-fiction"
    assert _resolve_hardcover_genre("not-a-genre") is None


def test_genre_browse_returns_parsed_books_with_pagination(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    captured: dict[str, object] = {}

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        captured["query"] = query
        captured["variables"] = variables
        return {
            "books": [
                {
                    "id": 42,
                    "title": "The Hobbit",
                    "slug": "the-hobbit",
                    "release_year": 1937,
                    "rating": 4.3,
                    "ratings_count": 1000,
                    "users_count": 2000,
                    "cached_contributors": [{"name": "J. R. R. Tolkien"}],
                }
            ],
            "books_aggregate": {"aggregate": {"count": 9}},
        }

    monkeypatch.setattr(provider, "_execute_query", fake_execute)

    result = provider.search_paginated(
        MetadataSearchOptions(query="", fields={"genre": "fantasy"}, page=1, limit=5)
    )

    assert captured["variables"] == {"tag_id": 2, "min_count": 15, "limit": 5, "offset": 0}
    assert "taggable_counts" in str(captured["query"])
    assert "users_count: desc" in str(captured["query"])
    assert [book.title for book in result.books] == ["The Hobbit"]
    assert result.total_found == 9
    assert result.has_more is True


def test_genre_relevance_orders_by_tag_strength(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    captured: dict[str, object] = {}

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        captured["query"] = query
        captured["variables"] = variables
        return {"books": [], "books_aggregate": {"aggregate": {"count": 0}}}

    monkeypatch.setattr(provider, "_execute_query", fake_execute)

    provider.search_paginated(
        MetadataSearchOptions(
            query="",
            fields={"genre": "fantasy"},
            page=1,
            limit=5,
            sort=SortOrder.RELEVANCE,
        )
    )

    assert "taggable_counts_aggregate: {max: {count: desc}}" in str(captured["query"])
    assert "users_count: desc" in str(captured["query"])


def test_genre_browse_rejects_unknown_genre(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")

    def fail_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        raise AssertionError("unknown genre must not query Hardcover")

    monkeypatch.setattr(provider, "_execute_query", fail_execute)

    result = provider.search_paginated(
        MetadataSearchOptions(query="", fields={"genre": "unknown"}, page=1, limit=5)
    )

    assert result.books == []
    assert result.has_more is False


def test_genre_query_applies_exclusions_before_paging(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        "shelfmark.metadata_providers.hardcover.app_config.get",
        lambda key, default=None: {
            "HARDCOVER_EXCLUDE_COMPILATIONS": True,
            "HARDCOVER_EXCLUDE_UNRELEASED": True,
        }.get(key, default),
    )

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        captured["query"] = query
        captured["variables"] = variables
        return {"books": [], "books_aggregate": {"aggregate": {"count": 0}}}

    monkeypatch.setattr(provider, "_execute_query", fake_execute)

    provider.search_paginated(
        MetadataSearchOptions(query="", fields={"genre": "fantasy"}, page=1, limit=5)
    )

    query = str(captured["query"])
    assert query.count("where: {_and: [") == 2
    assert query.count("compilation: {_eq: false}") == 2
    assert query.count("compilation: {_is_null: true}") == 2
    assert query.count("release_year: {_lte: $current_year}") == 2
    assert query.count("release_year: {_is_null: true}") == 2
    assert "$current_year: Int!" in query
    assert "__WHERE__" not in query
    assert "__YEAR_DECL__" not in query
    variables = captured["variables"]
    assert isinstance(variables, dict)
    assert isinstance(variables["current_year"], int)


def test_genre_query_failure_propagates_and_is_not_cached(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    should_fail = True
    calls = 0

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object] | None:
        nonlocal calls, should_fail
        del query, variables
        calls += 1
        if should_fail:
            return None
        return {"books": [], "books_aggregate": {"aggregate": {"count": 0}}}

    monkeypatch.setattr(provider, "_execute_query", fake_execute)

    with pytest.raises(RuntimeError, match="genre query failed"):
        provider.search_paginated(
            MetadataSearchOptions(query="", fields={"genre": "fantasy"}, page=1, limit=5)
        )

    should_fail = False
    result = provider.search_paginated(
        MetadataSearchOptions(query="", fields={"genre": "fantasy"}, page=1, limit=5)
    )
    assert result.books == []
    assert calls == 2


def test_genre_highest_rated_uses_weighted_score(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    rows = [
        {"id": 1, "title": "Single Review", "rating": 5.0, "ratings_count": 1},
        {"id": 2, "title": "Well Reviewed", "rating": 4.5, "ratings_count": 1000},
    ]
    monkeypatch.setattr(
        provider,
        "_fetch_genre_rating_block_cached",
        lambda *args: (rows, len(rows)),
    )
    monkeypatch.setattr(
        provider,
        "_parse_book",
        lambda data: BookMetadata(
            provider="hardcover",
            provider_id=str(data["id"]),
            title=str(data["title"]),
            authors=["Author"],
        ),
    )

    result = provider._fetch_genre_books_by_weighted_rating(
        "fantasy",
        1,
        10,
        exclude_compilations=False,
        exclude_unreleased=False,
    )

    assert [book.title for book in result.books] == ["Well Reviewed", "Single Review"]
