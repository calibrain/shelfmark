from shelfmark.core.search_plan import build_release_search_plan
from shelfmark.metadata_providers import BookMetadata


def _book_language_config_get(
    global_languages: list[str],
    user_languages: list[str] | None = None,
):
    """Stand in for config.get(), answering BOOK_LANGUAGE per user."""

    def _get(key: str, default: object = None, user_id: int | None = None) -> object:
        if key != "BOOK_LANGUAGE":
            return default
        if user_id is not None and user_languages is not None:
            return user_languages
        return global_languages

    return _get


class TestReleaseSearchPlan:
    def test_uses_default_languages_when_none(self, monkeypatch):
        import shelfmark.core.search_plan as sp

        monkeypatch.setattr(sp.config, "get", _book_language_config_get(["en", "hu"]))

        book = BookMetadata(
            provider="hardcover",
            provider_id="123",
            title="Mistborn: The Final Empire",
            search_title="The Final Empire",
            search_author="Brandon Sanderson",
            authors=["Brandon Sanderson"],
            titles_by_language={
                "en": "Mistborn: The Final Empire",
                "hu": "A végső birodalom",
            },
            isbn_13="9780765311788",
        )

        plan = build_release_search_plan(book, languages=None)

        assert plan.languages == ["en", "hu"]
        assert plan.isbn_candidates == ["9780765311788"]
        assert [v.query for v in plan.title_variants] == [
            "The Final Empire Brandon Sanderson",
            "A végső birodalom Brandon Sanderson",
        ]

        # Title-only variants are used by some sources (e.g. Prowlarr).
        assert [v.title for v in plan.title_variants] == [
            "The Final Empire",
            "A végső birodalom",
        ]

        assert [(v.title, v.languages) for v in plan.grouped_title_variants] == [
            ("The Final Empire", ["en"]),
            ("A végső birodalom", ["hu"]),
        ]

    def test_all_language_disables_grouping(self, monkeypatch):
        import shelfmark.core.search_plan as sp

        monkeypatch.setattr(sp.config, "get", _book_language_config_get(["en"]))

        book = BookMetadata(
            provider="hardcover",
            provider_id="123",
            title="The Lightning Thief",
            authors=["Rick Riordan"],
            titles_by_language={"hu": "A villámtolvaj"},
        )

        plan = build_release_search_plan(book, languages=["all"])

        assert plan.languages is None
        assert [v.query for v in plan.title_variants] == [
            "The Lightning Thief Rick Riordan",
        ]
        assert [v.title for v in plan.title_variants] == [
            "The Lightning Thief",
        ]
        assert [(v.title, v.languages) for v in plan.grouped_title_variants] == [
            ("The Lightning Thief", None),
        ]

    def test_user_default_languages_beat_the_global_default(self, monkeypatch):
        import shelfmark.core.search_plan as sp

        monkeypatch.setattr(
            sp.config,
            "get",
            _book_language_config_get(["en"], user_languages=["de", "en"]),
        )

        book = BookMetadata(
            provider="hardcover",
            provider_id="123",
            title="The Final Empire",
            authors=["Brandon Sanderson"],
        )

        assert build_release_search_plan(book).languages == ["en"]
        assert build_release_search_plan(book, user_id=7).languages == ["de", "en"]

    def test_explicit_languages_beat_the_user_default(self, monkeypatch):
        import shelfmark.core.search_plan as sp

        monkeypatch.setattr(
            sp.config,
            "get",
            _book_language_config_get(["en"], user_languages=["de", "en"]),
        )

        book = BookMetadata(
            provider="hardcover",
            provider_id="123",
            title="The Final Empire",
            authors=["Brandon Sanderson"],
        )

        plan = build_release_search_plan(book, languages=["fr"], user_id=7)

        assert plan.languages == ["fr"]


class TestSearchAuthorNormalization:
    """A credit list must not reach the query, whichever field carries it.

    Anna's Archive answers "Blindness Jose Saramago, Giovanni Pontiero, ..." with
    nothing, so a book whose author string lists translators alongside the author
    finds no releases at all.
    """

    MULTI = "Jose Saramago, Giovanni Pontiero, Zohreh Eftekhari"

    def test_search_author_is_trimmed_to_the_first_name(self):
        book = BookMetadata(
            provider="manual",
            provider_id="1",
            title="Blindness",
            authors=[self.MULTI],
            search_author=self.MULTI,
        )

        assert build_release_search_plan(book).primary_query == "Blindness Jose Saramago"

    def test_search_author_matches_the_authors_list(self):
        """Same credit list, two fields, one query."""
        via_authors = BookMetadata(
            provider="manual", provider_id="1", title="Blindness", authors=[self.MULTI]
        )
        via_search_author = BookMetadata(
            provider="manual",
            provider_id="1",
            title="Blindness",
            authors=[self.MULTI],
            search_author=self.MULTI,
        )

        assert (
            build_release_search_plan(via_search_author).primary_query
            == build_release_search_plan(via_authors).primary_query
        )

    def test_single_author_is_untouched(self):
        book = BookMetadata(
            provider="manual",
            provider_id="1",
            title="Elantris",
            authors=["Brandon Sanderson"],
            search_author="Brandon Sanderson",
        )

        assert build_release_search_plan(book).primary_query == "Elantris Brandon Sanderson"


def test_edition_aliases_stay_off_regular_variants_and_respect_all_languages():
    book = BookMetadata(
        provider="hardcover",
        provider_id="editions",
        title="Primary",
        edition_titles={
            "ebook": {"en": ["Shared", "English only"], "fr": ["shared", "French only"]},
            "audiobook": {"en": ["Audio only"]},
        },
    )

    plan = build_release_search_plan(book, languages=["en", "fr"])
    assert [v.title for v in plan.title_variants] == ["Primary"]
    assert [(v.title, v.languages) for v in plan.grouped_title_variants] == [
        ("Primary", ["en", "fr"]),
    ]
    assert [(v.title, v.edition_alias) for v in plan.edition_alias_variants] == [
        ("Shared", True),
        ("French only", True),
        ("English only", True),
    ]
    unfiltered = build_release_search_plan(book, languages=["all"])
    assert [v.title for v in unfiltered.title_variants] == ["Primary"]
    assert unfiltered.edition_alias_variants == []


def test_edition_aliases_share_a_small_query_budget_across_languages():
    book = BookMetadata(
        provider="hardcover",
        provider_id="many-editions",
        title="Primary",
        edition_titles={
            "ebook": {
                "en": ["Primary", "Shared", "shared", *(f"English {i}" for i in range(200))],
                "fr": ["French first", "SHARED", *(f"French {i}" for i in range(200))],
            },
            "audiobook": {"en": ["Audio only"]},
        },
    )

    plan = build_release_search_plan(book, languages=["en", "fr"])

    assert [(v.title, v.edition_alias) for v in plan.title_variants] == [
        ("Primary", False),
    ]
    assert [(v.title, v.edition_alias) for v in plan.edition_alias_variants] == [
        ("Shared", True),
        ("French first", True),
        ("English 0", True),
        ("French 0", True),
    ]
    assert [(v.title, v.languages) for v in plan.grouped_title_variants] == [
        ("Primary", ["en", "fr"]),
    ]


def test_repeated_editions_do_not_cost_other_titles_a_round_robin_turn():
    book = BookMetadata(
        provider="hardcover",
        provider_id="duplicate-editions",
        title="Primary",
        edition_titles={
            "ebook": {
                "en": [
                    "Primary",
                    "Primary.",
                    "First English",
                    " first english ",
                    "First-English.",
                    "FIRST ENGLISH",
                    "Next English",
                ],
                "fr": ["French one", "French two", "French three"],
            }
        },
    )

    plan = build_release_search_plan(book, languages=["en", "fr"])

    assert [variant.title for variant in plan.title_variants] == ["Primary"]
    assert [variant.title for variant in plan.edition_alias_variants] == [
        "First English",
        "French one",
        "Next English",
        "French two",
    ]
