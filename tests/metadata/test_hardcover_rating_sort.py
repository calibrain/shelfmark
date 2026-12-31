import pytest

from shelfmark.metadata_providers import BookMetadata, MetadataSearchOptions, SortOrder
from shelfmark.metadata_providers.hardcover import HardcoverProvider, _weighted_rating_score


def test_weighted_rating_penalizes_single_review():
    single_review = _weighted_rating_score({"rating": 5.0, "ratings_count": 1})
    established = _weighted_rating_score({"rating": 4.6, "ratings_count": 500})

    assert established > single_review


def test_weighted_rating_improves_with_more_reviews():
    few = _weighted_rating_score({"rating": 4.8, "ratings_count": 2})
    many = _weighted_rating_score({"rating": 4.8, "ratings_count": 200})

    assert many > few


def test_weighted_rating_falls_back_to_users_count():
    without_ratings_count = _weighted_rating_score({"rating": 4.5, "users_count": 100})
    no_count = _weighted_rating_score({"rating": 4.5})

    assert without_ratings_count > no_count


def test_weighted_rating_ignores_missing_rating():
    assert _weighted_rating_score({"ratings_count": 500}) == 0.0


def test_weighted_rating_pages_are_stable_and_distinct(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    monkeypatch.setattr(
        "shelfmark.metadata_providers.hardcover.app_config.get",
        lambda key, default=None: default,
    )

    def make_hits(ids: range) -> list[dict[str, object]]:
        return [
            {
                "document": {
                    "id": book_id,
                    "title": f"Book {book_id}",
                    "rating": 5.0 if book_id <= 25 else 4.7,
                    "ratings_count": 1 if book_id <= 25 else 500,
                }
            }
            for book_id in ids
        ]

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        page = variables["page"]
        if variables["sort"] == "rating:desc":
            ids = range(1, 26) if page == 1 else range(26, 51)
        elif variables["sort"] == "users_count:desc":
            ids = range(26, 51) if page == 1 else range(1, 26)
        else:
            ids = range(0)
        return {"search": {"results": {"hits": make_hits(ids), "found": 50}}}

    monkeypatch.setattr(provider, "_execute_search_query", fake_execute)
    monkeypatch.setattr(
        provider,
        "_parse_search_result",
        lambda item, matched_title=None: BookMetadata(
            provider="hardcover",
            provider_id=str(item["id"]),
            title=str(item["title"]),
            authors=["Author"],
        ),
    )

    first = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=1, limit=25, sort=SortOrder.RATING)
    )
    second = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=2, limit=25, sort=SortOrder.RATING)
    )

    first_ids = {book.provider_id for book in first.books}
    second_ids = {book.provider_id for book in second.books}
    assert first_ids == {str(book_id) for book_id in range(26, 51)}
    assert second_ids == {str(book_id) for book_id in range(1, 26)}
    assert len(first.books) == 25
    assert len(second.books) == 25
    assert first_ids.isdisjoint(second_ids)
    assert len(first_ids | second_ids) == 50
    assert first.total_found == 50
    assert first.has_more is True
    assert second.total_found == 50
    assert second.has_more is False


def test_weighted_rating_pagination_reaches_books_beyond_the_initial_pool(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    monkeypatch.setattr(
        "shelfmark.metadata_providers.hardcover.app_config.get",
        lambda key, default=None: default,
    )

    def make_hits(ids: range) -> list[dict[str, object]]:
        return [
            {
                "document": {
                    "id": book_id,
                    "title": f"Book {book_id}",
                    "rating": 4.5,
                    "ratings_count": 100,
                }
            }
            for book_id in ids
        ]

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        page = int(str(variables["page"]))
        start = (page - 1) * 25 + 1
        return {"search": {"results": {"hits": make_hits(range(start, start + 25)), "found": 125}}}

    monkeypatch.setattr(provider, "_execute_search_query", fake_execute)
    monkeypatch.setattr(
        provider,
        "_parse_search_result",
        lambda item, matched_title=None: BookMetadata(
            provider="hardcover",
            provider_id=str(item["id"]),
            title=str(item["title"]),
            authors=["Author"],
        ),
    )

    first = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=1, limit=25, sort=SortOrder.RATING)
    )
    fourth = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=4, limit=25, sort=SortOrder.RATING)
    )
    fifth = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=5, limit=25, sort=SortOrder.RATING)
    )

    assert len(first.books) == 25
    assert len(fourth.books) == 25
    assert len(fifth.books) == 25
    assert {book.provider_id for book in fifth.books} == {
        str(book_id) for book_id in range(101, 126)
    }
    assert {book.provider_id for book in fourth.books}.isdisjoint(
        {book.provider_id for book in fifth.books}
    )
    assert fourth.total_found == 125
    assert fourth.has_more is True
    assert fifth.total_found == 125
    assert fifth.has_more is False


def test_weighted_rating_pool_failure_is_retryable_and_not_cached(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    monkeypatch.setattr(
        "shelfmark.metadata_providers.hardcover.app_config.get",
        lambda key, default=None: default,
    )
    should_fail = True

    def make_hits(ids: range) -> list[dict[str, object]]:
        return [
            {
                "document": {
                    "id": book_id,
                    "title": f"Book {book_id}",
                    "rating": 4.5,
                    "ratings_count": 100,
                }
            }
            for book_id in ids
        ]

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object] | None:
        nonlocal should_fail
        page = int(str(variables["page"]))
        if should_fail and variables["sort"] == "users_count:desc" and page == 1:
            return None
        start = (page - 1) * 25 + 1
        return {"search": {"results": {"hits": make_hits(range(start, start + 25)), "found": 50}}}

    monkeypatch.setattr(provider, "_execute_search_query", fake_execute)
    monkeypatch.setattr(
        provider,
        "_parse_search_result",
        lambda item, matched_title=None: BookMetadata(
            provider="hardcover",
            provider_id=str(item["id"]),
            title=str(item["title"]),
            authors=["Author"],
        ),
    )

    with pytest.raises(RuntimeError, match="popularity pool page 1 fetch failed"):
        provider.search_paginated(
            MetadataSearchOptions(query="dune", page=1, limit=25, sort=SortOrder.RATING)
        )

    should_fail = False
    recovered = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=1, limit=25, sort=SortOrder.RATING)
    )
    assert len(recovered.books) == 25


def test_weighted_rating_pagination_continues_past_excluded_books(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    monkeypatch.setattr(
        "shelfmark.metadata_providers.hardcover.app_config.get",
        lambda key, default=None: True if key == "HARDCOVER_EXCLUDE_COMPILATIONS" else default,
    )

    def make_hits(ids: range) -> list[dict[str, object]]:
        return [
            {
                "document": {
                    "id": book_id,
                    "title": f"Book {book_id}",
                    "compilation": book_id <= 20,
                    "rating": 4.5,
                    "ratings_count": 100,
                }
            }
            for book_id in ids
        ]

    calls = 0

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        nonlocal calls
        calls += 1
        page = int(str(variables["page"]))
        start = (page - 1) * 25 + 1
        return {"search": {"results": {"hits": make_hits(range(start, start + 25)), "found": 125}}}

    monkeypatch.setattr(provider, "_execute_search_query", fake_execute)
    monkeypatch.setattr(
        provider,
        "_parse_search_result",
        lambda item, matched_title=None: BookMetadata(
            provider="hardcover",
            provider_id=str(item["id"]),
            title=str(item["title"]),
            authors=["Author"],
        ),
    )

    pages = [
        provider.search_paginated(
            MetadataSearchOptions(query="dune", page=page, limit=25, sort=SortOrder.RATING)
        )
        for page in range(1, 6)
    ]
    result_ids = [int(book.provider_id) for result in pages for book in result.books]

    assert [len(result.books) for result in pages] == [25, 25, 25, 25, 5]
    assert set(result_ids) == set(range(21, 126))
    assert len(result_ids) == 105
    assert len(result_ids) == len(set(result_ids))
    assert pages[3].has_more is True
    assert pages[4].has_more is False
    assert calls == 15


def test_weighted_rating_later_block_does_not_reorder_earlier_pages(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    monkeypatch.setattr(
        "shelfmark.metadata_providers.hardcover.app_config.get",
        lambda key, default=None: default,
    )

    def make_hits(ids: range) -> list[dict[str, object]]:
        return [
            {
                "document": {
                    "id": book_id,
                    "title": f"Book {book_id}",
                    "rating": 5.0 if book_id > 100 else 4.0,
                    "ratings_count": 1000 if book_id > 100 else 100,
                }
            }
            for book_id in ids
        ]

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        page = int(str(variables["page"]))
        start = (page - 1) * 25 + 1
        return {"search": {"results": {"hits": make_hits(range(start, start + 25)), "found": 125}}}

    monkeypatch.setattr(provider, "_execute_search_query", fake_execute)
    monkeypatch.setattr(
        provider,
        "_parse_search_result",
        lambda item, matched_title=None: BookMetadata(
            provider="hardcover",
            provider_id=str(item["id"]),
            title=str(item["title"]),
            authors=["Author"],
        ),
    )

    first = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=1, limit=25, sort=SortOrder.RATING)
    )
    fifth = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=5, limit=25, sort=SortOrder.RATING)
    )

    assert [int(book.provider_id) for book in first.books] == list(range(1, 26))
    assert [int(book.provider_id) for book in fifth.books] == list(range(101, 126))


def test_weighted_rating_exhaustion_detects_all_books_in_first_block(monkeypatch):
    provider = HardcoverProvider(api_key="test-token")
    monkeypatch.setattr(
        "shelfmark.metadata_providers.hardcover.app_config.get",
        lambda key, default=None: default,
    )
    popularity_order = list(range(26, 126)) + list(range(1, 26))

    def make_hits(ids: list[int]) -> list[dict[str, object]]:
        return [
            {
                "document": {
                    "id": book_id,
                    "title": f"Book {book_id}",
                    "rating": 4.5,
                    "ratings_count": 100,
                }
            }
            for book_id in ids
        ]

    def fake_execute(query: str, variables: dict[str, object]) -> dict[str, object]:
        page = int(str(variables["page"]))
        start = (page - 1) * 25
        order = popularity_order if variables["sort"] == "users_count:desc" else list(range(1, 126))
        return {"search": {"results": {"hits": make_hits(order[start : start + 25]), "found": 125}}}

    monkeypatch.setattr(provider, "_execute_search_query", fake_execute)
    monkeypatch.setattr(
        provider,
        "_parse_search_result",
        lambda item, matched_title=None: BookMetadata(
            provider="hardcover",
            provider_id=str(item["id"]),
            title=str(item["title"]),
            authors=["Author"],
        ),
    )

    fifth = provider.search_paginated(
        MetadataSearchOptions(query="dune", page=5, limit=25, sort=SortOrder.RATING)
    )

    assert [int(book.provider_id) for book in fifth.books] == list(range(101, 126))
    assert fifth.has_more is False
