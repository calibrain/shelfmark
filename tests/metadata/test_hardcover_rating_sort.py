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
    assert len(first_ids) == 25
    assert len(second_ids) == 25
    assert first_ids.isdisjoint(second_ids)
    assert len(first_ids | second_ids) == 50
    assert first.total_found == 50
    assert first.has_more is True
    assert second.total_found == 50
    assert second.has_more is False
