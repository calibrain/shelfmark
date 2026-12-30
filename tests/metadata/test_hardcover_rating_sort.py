from shelfmark.metadata_providers.hardcover import _weighted_rating_score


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
