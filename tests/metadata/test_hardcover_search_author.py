from shelfmark.metadata_providers import (
    BookMetadata,
    MetadataSearchOptions,
    SearchResult,
    SortOrder,
)
from shelfmark.metadata_providers.hardcover import HardcoverProvider, _simplify_author_for_search


class TestHardcoverSimplifyAuthorForSearch:
    def test_removes_middle_initial(self):
        assert _simplify_author_for_search("Robert R. McCammon") == "Robert McCammon"

    def test_keeps_suffix(self):
        assert _simplify_author_for_search("Martin L. King Jr.") == "Martin King Jr."

    def test_handles_comma_format(self):
        assert _simplify_author_for_search("McCammon, Robert R.") == "Robert McCammon"

    def test_returns_none_when_no_change(self):
        assert _simplify_author_for_search("Frank Herbert") is None


class TestHardcoverAuthorSearch:
    def test_author_text_search_uses_default_book_search_fields(self):
        provider = HardcoverProvider(api_key="test-token")

        assert provider._build_search_params("", "Stephen King", "", "") == (
            "Stephen King",
            None,
            None,
        )

    def test_search_paginated_uses_selected_author_id(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        expected = SearchResult(books=[], page=2, total_found=14, has_more=True)
        captured: dict[str, int] = {}

        monkeypatch.setattr(
            "shelfmark.metadata_providers.hardcover.app_config.get",
            lambda key, default=None: {
                "HARDCOVER_EXCLUDE_COMPILATIONS": True,
                "HARDCOVER_EXCLUDE_UNRELEASED": False,
            }.get(key, default),
        )

        def fake_fetch(
            author_id: int,
            page: int,
            limit: int,
            *,
            exclude_compilations: bool,
            exclude_unreleased: bool,
            sort: SortOrder = SortOrder.RELEVANCE,
        ) -> SearchResult:
            captured["author_id"] = author_id
            captured["page"] = page
            captured["limit"] = limit
            captured["exclude_compilations"] = int(exclude_compilations)
            captured["exclude_unreleased"] = int(exclude_unreleased)
            captured["sort"] = sort
            return expected

        monkeypatch.setattr(provider, "_fetch_author_books_by_id", fake_fetch)

        result = provider.search_paginated(
            MetadataSearchOptions(
                query="",
                page=2,
                limit=20,
                fields={"author": "id:42"},
                sort=SortOrder.NEWEST,
            )
        )

        assert result == expected
        assert captured == {
            "author_id": 42,
            "page": 2,
            "limit": 20,
            "exclude_compilations": 1,
            "exclude_unreleased": 0,
            "sort": SortOrder.NEWEST,
        }

    def test_fetch_author_books_by_id_returns_books(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        captured: dict[str, object] = {}

        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: (
                captured.update({"query": query, "variables": variables})
                or {
                    "authors": [
                        {
                            "name": "Stephen King",
                            "contributions": [
                                {
                                    "contribution": "Author, Narrator",
                                    "book": {
                                        "id": 1,
                                        "title": "The Shining",
                                        "subtitle": None,
                                        "slug": "the-shining",
                                        "release_date": "1977-01-28",
                                        "headline": None,
                                        "description": None,
                                        "pages": 447,
                                        "rating": 4.3,
                                        "ratings_count": 1000,
                                        "users_count": 2000,
                                        "compilation": False,
                                        "editions_count": 20,
                                        "cached_image": {},
                                        "cached_contributors": [{"name": "Stephen King"}],
                                        "contributions": [],
                                        "featured_book_series": None,
                                    },
                                }
                            ],
                            "contributions_aggregate": {"aggregate": {"count": 1}},
                        }
                    ]
                }
            ),
        )

        result = provider._fetch_author_books_by_id(
            42,
            page=1,
            limit=20,
            exclude_compilations=True,
            exclude_unreleased=True,
        )

        assert "contributions(" in str(captured["query"])
        assert (
            "contribution:"
            not in str(captured["query"]).split("contributions(", 1)[1].split(") {", 1)[0]
        )
        assert "canonical_id: {_is_null: true}" in str(captured["query"])
        assert captured["variables"] == {"authorId": 42, "limit": 20, "offset": 0}
        assert result.total_found == 1
        assert result.has_more is False
        assert [book.title for book in result.books] == ["The Shining"]
        assert result.books[0].authors == ["Stephen King"]

    def test_fetch_author_books_by_id_applies_requested_sort(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        queries: list[str] = []

        def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
            del variables
            queries.append(query)
            return {"authors": []}

        monkeypatch.setattr(provider, "_execute_query", fake_execute)

        provider._fetch_author_books_by_id(
            42,
            page=1,
            limit=20,
            exclude_compilations=False,
            exclude_unreleased=False,
            sort=SortOrder.RATING,
        )

        assert any("rating: desc_nulls_last" in query for query in queries)
        assert any("users_count: desc_nulls_last" in query for query in queries)

    def test_plain_author_field_resolves_to_author_books(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        expected = SearchResult(books=[], page=2, total_found=14, has_more=True)
        captured: dict[str, int] = {}

        monkeypatch.setattr(
            "shelfmark.metadata_providers.hardcover.app_config.get",
            lambda key, default=None: {
                "HARDCOVER_EXCLUDE_COMPILATIONS": True,
                "HARDCOVER_EXCLUDE_UNRELEASED": False,
            }.get(key, default),
        )
        monkeypatch.setattr(provider, "_resolve_author_search_value", lambda value: 42)

        def fake_fetch(
            author_id: int,
            page: int,
            limit: int,
            *,
            exclude_compilations: bool,
            exclude_unreleased: bool,
            sort: SortOrder = SortOrder.RELEVANCE,
        ) -> SearchResult:
            captured.update(
                author_id=author_id,
                page=page,
                limit=limit,
                exclude_compilations=int(exclude_compilations),
                exclude_unreleased=int(exclude_unreleased),
                sort=sort,
            )
            return expected

        monkeypatch.setattr(provider, "_fetch_author_books_by_id", fake_fetch)

        result = provider.search_paginated(
            MetadataSearchOptions(
                query="",
                page=2,
                limit=20,
                fields={"author": "Frank Herbert"},
                sort=SortOrder.OLDEST,
            )
        )

        assert result == expected
        assert captured == {
            "author_id": 42,
            "page": 2,
            "limit": 20,
            "exclude_compilations": 1,
            "exclude_unreleased": 0,
            "sort": SortOrder.OLDEST,
        }

    def test_resolving_author_prefers_exact_name_match(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        hits = [
            {"document": {"id": 43, "name": "Brian Herbert"}},
            {"document": {"id": 42, "name": "Frank Herbert"}},
        ]
        monkeypatch.setattr(
            provider,
            "_execute_search_query",
            lambda query, variables: {"search": {"results": {"hits": hits, "found": len(hits)}}},
        )

        assert provider._resolve_author_search_value("Frank Herbert") == 42

    def test_author_highest_rated_uses_weighted_score(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        rows = [
            {
                "contribution": "Author",
                "book": {
                    "id": 1,
                    "title": "Single Review",
                    "rating": 5.0,
                    "ratings_count": 1,
                },
            },
            {
                "contribution": "Author",
                "book": {
                    "id": 2,
                    "title": "Well Reviewed",
                    "rating": 4.5,
                    "ratings_count": 1000,
                },
            },
        ]
        monkeypatch.setattr(
            provider,
            "_fetch_author_rating_block_cached",
            lambda *args: (rows, len(rows)),
        )
        monkeypatch.setattr(
            provider,
            "_parse_book",
            lambda data: BookMetadata(
                provider="hardcover",
                provider_id=str(data["id"]),
                title=str(data["title"]),
                authors=["Frank Herbert"],
            ),
        )

        result = provider._fetch_author_books_by_id(
            42,
            1,
            10,
            exclude_compilations=False,
            exclude_unreleased=False,
            sort=SortOrder.RATING,
        )

        assert [book.title for book in result.books] == ["Well Reviewed", "Single Review"]
