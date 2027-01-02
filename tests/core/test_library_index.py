"""Tests for the library ownership facade: matcher, routing, caching and fail-open."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from shelfmark.core import library_index
from shelfmark.core.library_providers import LibraryEntry
from shelfmark.core.text_match import isbn_variants, tokens
from shelfmark.metadata_providers import BookMetadata


def _book(**overrides: Any) -> BookMetadata:
    fields: dict[str, Any] = {
        "provider": "hardcover",
        "provider_id": "446681",
        "title": "Dungeon Crawler Carl",
        "authors": ["Matt Dinniman"],
    }
    fields.update(overrides)
    return BookMetadata(**fields)


def _entry(
    *words: str,
    isbns: frozenset[str] = frozenset(),
    external_ids: frozenset[tuple[str, str]] = frozenset(),
) -> LibraryEntry:
    return LibraryEntry(frozenset(words), isbns, frozenset(), external_ids)


_DCC_ENTRY = _entry("dungeon", "crawler", "carl", "matt", "dinniman")


class _Provider:
    def __init__(
        self,
        name: str,
        content_types: set[str],
        entries: list[LibraryEntry] | None = None,
        *,
        enabled: bool = True,
        error: Exception | None = None,
        token: object | None = None,
    ) -> None:
        self.name = name
        self.display_name = name.title()
        self.content_types = frozenset(content_types)
        self.entries = entries or []
        self.enabled = enabled
        self.error = error
        self.token = token
        self.fetches = 0
        self.fingerprint_calls = 0
        self.fingerprint_cache_seconds = 0

    def is_enabled(self) -> bool:
        return self.enabled

    def describe(self) -> str:
        return f"{self.display_name} (test)"

    def fingerprint(self) -> object | None:
        self.fingerprint_calls += 1
        return self.token

    def fetch_entries(self) -> list[LibraryEntry]:
        self.fetches += 1
        if self.error is not None:
            raise self.error
        return list(self.entries)


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> list[_Provider]:
    registered: list[_Provider] = []
    monkeypatch.setattr(library_index, "all_providers", lambda overrides=None: list(registered))
    monkeypatch.setattr(library_index, "_cache", {})
    return registered


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(library_index.time, "monotonic", lambda: now[0])
    return now


def _warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    messages: list[str] = []
    monkeypatch.setattr(
        library_index.logger, "warning", lambda msg, *args: messages.append(msg % args)
    )
    return messages


# --------------------------------------------------------------------------- #
# ISBN forms
# --------------------------------------------------------------------------- #
def test_isbn_variants_add_the_isbn13_form_of_an_isbn10() -> None:
    assert isbn_variants("0-593-82024-X") == {"059382024X", "9780593820247"}
    assert isbn_variants("978-0-593-82024-7") == {"9780593820247"}
    assert isbn_variants(None) == frozenset()
    assert isbn_variants("n/a") == frozenset()


# --------------------------------------------------------------------------- #
# Pure matcher
# --------------------------------------------------------------------------- #
def test_no_entries_never_match() -> None:
    assert library_index.book_matches_entries(_book(), []) is False


def test_isbn13_exact_match() -> None:
    entries = [_entry("unrelated", isbns=frozenset({"9780593820247"}))]
    book = _book(title="Different Title", authors=["Someone Else"], isbn_13="978-0-593-82024-7")

    assert library_index.book_matches_entries(book, entries) is True


def test_isbn10_book_matches_isbn13_entry() -> None:
    entries = [_entry("unrelated", isbns=frozenset({"9780593820247"}))]
    book = _book(title="Different Title", authors=["Someone Else"], isbn_10="059382024X")

    assert library_index.book_matches_entries(book, entries) is True


def test_isbn13_book_matches_entry_indexed_from_an_isbn10() -> None:
    entries = [_entry("unrelated", isbns=isbn_variants("059382024X"))]
    book = _book(title="Different Title", authors=["Someone Else"], isbn_13="9780593820247")

    assert library_index.book_matches_entries(book, entries) is True


def test_external_id_match_requires_the_same_provider() -> None:
    entries = [_entry("unrelated", external_ids=frozenset({("hardcover", "446681")}))]
    book = _book(title="Different Title", authors=["Someone Else"])

    assert library_index.book_matches_entries(book, entries) is True
    assert library_index.book_matches_entries(book, [_entry("x")]) is False
    other_provider = _book(provider="googlebooks", title="Different", authors=["Else"])
    assert library_index.book_matches_entries(other_provider, entries) is False


def test_fuzzy_title_and_author_surname_match() -> None:
    assert library_index.book_matches_entries(_book(), [_DCC_ENTRY]) is True


def test_near_miss_title_fails() -> None:
    sequel = _book(title="Dungeon Crawler Carl 2: Carl's Doomsday Scenario")

    assert library_index.book_matches_entries(sequel, [_DCC_ENTRY]) is False


def test_right_title_wrong_author_fails() -> None:
    assert library_index.book_matches_entries(_book(authors=["Andy Weir"]), [_DCC_ENTRY]) is False


def test_search_fields_take_precedence_over_display_fields() -> None:
    book = _book(
        title="Dungeon Crawler Carl: A LitRPG Adventure", search_title="Dungeon Crawler Carl"
    )

    assert library_index.book_matches_entries(book, [_DCC_ENTRY]) is True


# --------------------------------------------------------------------------- #
# Routing
# --------------------------------------------------------------------------- #
def test_ebook_request_consults_only_the_ebook_provider(providers: list[_Provider]) -> None:
    audio = _Provider("audio", {"audiobook"}, [_DCC_ENTRY])
    ebook = _Provider("ebook", {"ebook"}, [])
    providers.extend([audio, ebook])

    assert library_index.is_in_library(_book(), "ebook") is False
    assert (audio.fetches, ebook.fetches) == (0, 1)

    assert library_index.is_in_library(_book(), "audiobook") is True
    assert (audio.fetches, ebook.fetches) == (1, 1)


def test_no_content_type_consults_every_enabled_provider(providers: list[_Provider]) -> None:
    audio = _Provider("audio", {"audiobook"}, [])
    ebook = _Provider("ebook", {"ebook"}, [_DCC_ENTRY])
    providers.extend([audio, ebook])

    assert library_index.is_in_library(_book()) is True
    assert (audio.fetches, ebook.fetches) == (1, 1)


def test_disabled_provider_is_not_consulted(providers: list[_Provider]) -> None:
    disabled = _Provider("ebook", {"ebook"}, [_DCC_ENTRY], enabled=False)
    providers.append(disabled)

    assert library_index.is_in_library(_book(), "ebook") is False
    assert disabled.fetches == 0


def test_any_provider_enabled(providers: list[_Provider]) -> None:
    assert library_index.any_provider_enabled() is False

    providers.append(_Provider("ebook", {"ebook"}, enabled=False))
    assert library_index.any_provider_enabled() is False

    providers.append(_Provider("audio", {"audiobook"}))
    assert library_index.any_provider_enabled() is True


# --------------------------------------------------------------------------- #
# Fail-open + cache
# --------------------------------------------------------------------------- #
def test_provider_error_fails_open_without_a_cache(
    providers: list[_Provider], monkeypatch: pytest.MonkeyPatch
) -> None:
    providers.append(_Provider("ebook", {"ebook"}, error=OSError("no such file")))
    warnings = _warnings(monkeypatch)

    assert library_index.is_in_library(_book(), "ebook") is False
    assert warnings == ["library check: Ebook (test) unavailable (no such file); failing open"]


def test_provider_error_keeps_answering_from_the_stale_cache(
    providers: list[_Provider], monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, [_DCC_ENTRY])
    providers.append(provider)
    assert library_index.is_in_library(_book(), "ebook") is True

    provider.error = RuntimeError("boom")
    clock[0] += library_index._CACHE_TTL_SECONDS + 1
    warnings = _warnings(monkeypatch)

    assert library_index.is_in_library(_book(), "ebook") is True
    assert provider.fetches == 2
    assert len(warnings) == 1


def test_a_failing_library_is_tried_once_per_search_not_once_per_result(
    providers: list[_Provider], monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, [_DCC_ENTRY])
    providers.append(provider)
    assert library_index.is_in_library(_book(), "ebook") is True

    provider.error = RuntimeError("boom")
    clock[0] += library_index._CACHE_TTL_SECONDS + 1
    warnings = _warnings(monkeypatch)

    for _ in range(40):  # one search page, every result asks
        assert library_index.is_in_library(_book(), "ebook") is True

    assert provider.fetches == 2  # the first index, then one failed attempt
    assert len(warnings) == 1


def test_a_failing_library_with_no_cache_is_not_retried_for_every_result(
    providers: list[_Provider], clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, error=OSError("no such file"))
    providers.append(provider)

    for _ in range(10):
        assert library_index.is_in_library(_book(), "ebook") is False

    assert provider.fetches == 1


def test_a_failing_library_is_retried_once_the_back_off_has_passed(
    providers: list[_Provider], clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, [_DCC_ENTRY], error=OSError("down"))
    providers.append(provider)
    assert library_index.is_in_library(_book(), "ebook") is False

    provider.error = None
    clock[0] += library_index._FAILURE_BACKOFF_SECONDS - 1
    assert library_index.is_in_library(_book(), "ebook") is False
    assert provider.fetches == 1

    clock[0] += 2
    assert library_index.is_in_library(_book(), "ebook") is True
    assert provider.fetches == 2


def test_entries_are_cached_until_the_ttl_expires(
    providers: list[_Provider], clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, [_DCC_ENTRY])
    providers.append(provider)

    library_index.is_in_library(_book(), "ebook")
    library_index.is_in_library(_book(), "ebook")
    assert provider.fetches == 1

    clock[0] += library_index._CACHE_TTL_SECONDS - 1
    library_index.is_in_library(_book(), "ebook")
    assert provider.fetches == 1

    clock[0] += 2
    library_index.is_in_library(_book(), "ebook")
    assert provider.fetches == 2


def test_fingerprint_change_refreshes_before_the_ttl(
    providers: list[_Provider], clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, [], token=1.0)
    providers.append(provider)

    assert library_index.is_in_library(_book(), "ebook") is False
    clock[0] += 5
    library_index.is_in_library(_book(), "ebook")
    assert provider.fetches == 1

    provider.entries = [_DCC_ENTRY]
    provider.token = 2.0
    assert library_index.is_in_library(_book(), "ebook") is True
    assert provider.fetches == 2


def test_network_fingerprint_is_checked_on_its_own_interval(
    providers: list[_Provider], clock: list[float]
) -> None:
    provider = _Provider("audio", {"audiobook"}, [], token=1.0)
    provider.fingerprint_cache_seconds = 5
    providers.append(provider)

    assert library_index.is_in_library(_book(), "audiobook") is False
    assert provider.fingerprint_calls == 1

    clock[0] += 4
    assert library_index.is_in_library(_book(), "audiobook") is False
    assert provider.fingerprint_calls == 1

    provider.entries = [_DCC_ENTRY]
    provider.token = 2.0
    assert library_index.is_in_library(_book(), "audiobook") is False
    assert provider.fingerprint_calls == 1

    clock[0] += 2
    assert library_index.is_in_library(_book(), "audiobook") is True
    assert provider.fingerprint_calls == 2
    assert provider.fetches == 2


def test_cache_is_kept_per_provider(providers: list[_Provider]) -> None:
    audio = _Provider("audio", {"audiobook"}, [])
    ebook = _Provider("ebook", {"ebook"}, [_DCC_ENTRY])
    providers.extend([audio, ebook])

    assert library_index.is_in_library(_book(), "audiobook") is False
    assert library_index.is_in_library(_book(), "ebook") is True
    assert library_index.is_in_library(_book(), "audiobook") is False
    assert (audio.fetches, ebook.fetches) == (1, 1)


# --------------------------------------------------------------------------- #
# Settings test button
# --------------------------------------------------------------------------- #
def test_connection_reports_the_count_and_primes_the_cache(providers: list[_Provider]) -> None:
    provider = _Provider("ebook", {"ebook"}, [_DCC_ENTRY, _entry("other")])
    providers.append(provider)

    result = library_index.test_connection("ebook", None)

    assert result == {"success": True, "message": "Ebook (test): indexed 2 item(s)."}
    assert library_index.is_in_library(_book(), "ebook") is True
    assert provider.fetches == 1


def test_connection_reports_the_formats_when_a_library_holds_more_than_one(
    providers: list[_Provider],
) -> None:
    provider = _Provider(
        "shelf",
        {"ebook", "audiobook"},
        [
            replace(_entry("dune"), content_types=frozenset({"ebook"})),
            replace(_entry("martian"), content_types=frozenset({"audiobook"})),
            replace(_entry("hailmary"), content_types=frozenset({"ebook", "audiobook"})),
        ],
    )
    providers.append(provider)

    result = library_index.test_connection("shelf", None)

    assert result == {
        "success": True,
        "message": "Shelf (test): indexed 3 item(s) (2 ebook, 2 audiobook).",
    }


def test_connection_reports_provider_errors(providers: list[_Provider]) -> None:
    providers.append(_Provider("ebook", {"ebook"}, error=OSError("no such file")))

    result = library_index.test_connection("ebook", None)

    assert result == {"success": False, "message": "Ebook (test): no such file"}


def test_connection_rejects_unknown_providers(providers: list[_Provider]) -> None:
    result = library_index.test_connection("nope", None)

    assert result == {"success": False, "message": "Unknown library provider: nope"}


def test_unsaved_form_values_override_saved_settings_for_test_connection(tmp_path):
    from shelfmark.core.library_providers import setting
    from shelfmark.core.library_providers.calibre import CalibreLibrary

    class _Saved:
        def get(self, key, default=None, user_id=None):
            return {"CALIBRE_LIBRARY_DB_PATH": "/saved/metadata.db"}.get(key, default)

    assert (
        setting(_Saved(), "CALIBRE_LIBRARY_DB_PATH", "", {"CALIBRE_LIBRARY_DB_PATH": "/form/x.db"})
        == "/form/x.db"
    )
    assert (
        setting(_Saved(), "CALIBRE_LIBRARY_DB_PATH", "", {"CALIBRE_LIBRARY_DB_PATH": ""})
        == "/saved/metadata.db"
    )
    assert setting(_Saved(), "CALIBRE_LIBRARY_DB_PATH", "", None) == "/saved/metadata.db"

    provider = CalibreLibrary({"CALIBRE_LIBRARY_DB_PATH": str(tmp_path / "form.db")})
    assert provider.describe().endswith("form.db")


def test_ownership_reports_only_formats_with_an_enabled_library(providers):
    owned = LibraryEntry(
        frozenset({"dungeon", "crawler", "carl"}),
        frozenset({"9780593820247"}),
        frozenset(),
        frozenset(),
    )
    providers.append(_Provider("calibre", {"ebook"}, [owned]))
    providers.append(_Provider("audiobooks", {"audiobook"}, [], enabled=False))

    assert library_index.ownership(_book(isbn_13="9780593820247")) == {"ebook": "owned"}
    assert library_index.ownership(_book(isbn_13="9999999999999", title="Something Else")) == {
        "ebook": None
    }


def test_ownership_is_none_when_no_library_check_is_enabled(providers):
    providers.append(_Provider("calibre", {"ebook"}, [], enabled=False))

    assert library_index.ownership(_book()) is None


def test_ownership_covers_both_formats_when_both_libraries_are_enabled(providers):
    entry = LibraryEntry(
        frozenset({"dungeon", "crawler", "carl"}),
        frozenset({"9780593820247"}),
        frozenset(),
        frozenset(),
    )
    providers.append(_Provider("calibre", {"ebook"}, []))
    providers.append(_Provider("audiobooks", {"audiobook"}, [entry]))

    assert library_index.ownership(_book(isbn_13="9780593820247")) == {
        "ebook": None,
        "audiobook": "owned",
    }


def test_an_entry_without_a_format_counts_for_every_format_its_library_answers_for(providers):
    untyped = _entry("dune", isbns=isbn_variants("9780441013593"))
    providers.append(_Provider("abs", {"ebook", "audiobook"}, [untyped]))

    assert library_index.ownership(_book(isbn_13="9780441013593")) == {
        "ebook": "owned",
        "audiobook": "owned",
    }


def test_an_ebook_counts_as_owned_when_either_library_has_it(providers):
    calibre_entry = replace(_entry("dune", isbns=isbn_variants("9780441013593")), item_id="1")
    abs_entry = replace(
        _entry("hailmary", isbns=isbn_variants("9780593135204")),
        item_id="li_1",
        content_types=frozenset({"ebook"}),
    )
    providers.append(_Provider("calibre", {"ebook"}, [calibre_entry]))
    providers.append(_Provider("abs", {"ebook", "audiobook"}, [abs_entry]))

    assert library_index.ownership(_book(isbn_13="9780441013593")) == {
        "ebook": "owned",
        "audiobook": None,
    }
    assert library_index.ownership(_book(isbn_13="9780593135204")) == {
        "ebook": "owned",
        "audiobook": None,
    }


def test_one_library_can_hold_both_formats_and_answers_each_by_its_own_entry(providers):
    ebook = replace(
        _entry("dune", isbns=isbn_variants("9780441013593")),
        item_id="dune",
        content_types=frozenset({"ebook"}),
    )
    audiobook = replace(
        _entry("martian", isbns=isbn_variants("9780553418026")),
        item_id="martian",
        content_types=frozenset({"audiobook"}),
    )
    both = replace(
        _entry("hailmary", isbns=isbn_variants("9780593135204")),
        item_id="hailmary",
        content_types=frozenset({"ebook", "audiobook"}),
    )
    providers.append(_Provider("abs", {"ebook", "audiobook"}, [ebook, audiobook, both]))

    assert library_index.enabled_content_types() == ["ebook", "audiobook"]
    assert library_index.ownership(_book(isbn_13="9780441013593")) == {
        "ebook": "owned",
        "audiobook": None,
    }
    assert library_index.ownership(_book(isbn_13="9780553418026")) == {
        "ebook": None,
        "audiobook": "owned",
    }
    assert library_index.ownership(_book(isbn_13="9780593135204")) == {
        "ebook": "owned",
        "audiobook": "owned",
    }
    assert library_index.is_in_library(_book(isbn_13="9780441013593"), "audiobook") is False
    assert {entry.item_id for entry in library_index.entries_for_content_type("ebook")} == {
        "hailmary",
        "dune",
    }


def _shelf_entry(title_tokens: set[str], context: set[str] | None = None) -> LibraryEntry:
    context = context or set()
    return LibraryEntry(
        frozenset(title_tokens | context),
        frozenset(),
        frozenset(),
        frozenset(),
        frozenset(title_tokens),
        frozenset(context),
    )


def test_a_longer_shelf_title_naming_another_work_is_not_a_match() -> None:
    # "Dune" is a subset of "Dune Messiah", which is a different book.
    shelf = [_shelf_entry({"dune", "messiah"}, {"frank", "herbert"})]
    book = _book(title="Dune", authors=["Frank Herbert"])

    assert library_index.match_entries(book, shelf) is None


def test_the_series_and_volume_a_shelf_title_repeats_do_not_block_a_match() -> None:
    # Calibre titles often carry the series and its number: "Alex Cross 25: Cross Kill".
    shelf = [_shelf_entry({"alex", "cross", "25", "kill"}, {"alex", "cross", "james", "patterson"})]
    book = _book(title="Cross Kill", authors=["James Patterson"])

    assert library_index.match_entries(book, shelf) == "owned"


def test_the_full_title_matches_when_the_search_title_is_only_the_series() -> None:
    # Hardcover searches "Mistborn: The Final Empire" as "Mistborn" when it cannot tell the
    # series prefix from a title prefix, and the shelf title then reads as a longer work.
    shelf = [_shelf_entry({"mistborn", "the", "final", "empire"}, {"brandon", "sanderson"})]
    book = _book(
        title="Mistborn: The Final Empire",
        search_title="Mistborn",
        authors=["Brandon Sanderson"],
    )

    assert library_index.match_entries(book, shelf) == "owned"


def test_the_full_title_does_not_match_another_book_in_the_series() -> None:
    shelf = [_shelf_entry({"mistborn", "the", "well", "of", "ascension"}, {"brandon", "sanderson"})]
    book = _book(
        title="Mistborn: The Final Empire",
        search_title="Mistborn",
        authors=["Brandon Sanderson"],
    )

    assert library_index.match_entries(book, shelf) is None


def test_an_edition_word_does_not_block_a_match() -> None:
    shelf = [_shelf_entry({"dune", "illustrated", "edition"}, {"frank", "herbert"})]

    assert (
        library_index.match_entries(_book(title="Dune", authors=["Frank Herbert"]), shelf)
        == "owned"
    )


def test_a_collection_reports_itself_as_a_collection() -> None:
    shelf = [_shelf_entry({"dungeon", "crawler", "carl", "books", "1", "6"}, {"matt", "dinniman"})]
    book = _book(title="Dungeon Crawler Carl", authors=["Matt Dinniman"])

    assert library_index.match_entries(book, shelf) == "collection"


def test_a_collection_is_reported_only_for_the_format_it_is_held_as(providers):
    collection = replace(
        _shelf_entry({"dungeon", "crawler", "carl", "books", "1", "6"}, {"matt", "dinniman"}),
        content_types=frozenset({"ebook"}),
    )
    providers.append(_Provider("abs", {"ebook", "audiobook"}, [collection]))

    assert library_index.ownership(_book()) == {"ebook": "collection", "audiobook": None}


def test_a_collection_word_the_search_title_carries_is_the_book_itself() -> None:
    shelf = [_shelf_entry({"the", "complete", "maus"}, {"art", "spiegelman"})]
    book = _book(title="The Complete Maus", authors=["Art Spiegelman"])

    assert library_index.match_entries(book, shelf) == "owned"


def test_a_megapack_reports_itself_as_a_collection() -> None:
    shelf = [_shelf_entry({"dungeon", "crawler", "carl", "megapack"}, {"matt", "dinniman"})]

    assert library_index.match_entries(_book(), shelf) == "collection"


def test_an_exact_shelf_title_outranks_a_collection_holding_the_same_book() -> None:
    collection = _shelf_entry({"dungeon", "crawler", "carl", "omnibus"}, {"matt", "dinniman"})
    single = _shelf_entry({"dungeon", "crawler", "carl"}, {"matt", "dinniman"})
    book = _book(title="Dungeon Crawler Carl", authors=["Matt Dinniman"])

    assert library_index.match_entries(book, [collection, single]) == "owned"


def _volume_entry(title: str, author: str, series: str | None, index: float | None) -> LibraryEntry:
    entry = _shelf_entry(set(tokens(title)), set(tokens(series)) | set(tokens(author)))
    return replace(entry, title=title, author=author, series_name=series, series_index=index)


@pytest.mark.parametrize(
    ("title", "author", "shelf_title", "series", "index"),
    [
        (
            "This Inevitable Ruin: Dungeon Crawler Carl, Book 7",
            "Matt Dinniman",
            "This Inevitable Ruin",
            "Dungeon Crawler Carl",
            7.0,
        ),
        ("Cross Kill: Alex Cross, Book 25", "James Patterson", "Cross Kill", "Alex Cross", 25.0),
        ("Cross Kill (Alex Cross, Vol. 25)", "James Patterson", "Cross Kill", "Alex Cross", 25.0),
        ("Cross Kill (Alex Cross Book 25)", "James Patterson", "Cross Kill", "Alex Cross", 25.0),
        ("Jack & Jill: Alex Cross Part Three", "James Patterson", "Jack & Jill", "Alex Cross", 3.0),
        ("Dune: Book One", "Frank Herbert", "Dune", "Dune", 1.0),
        ("Dawnshard: Stormlight, Book 3.5", "B. Sanderson", "Dawnshard", "Stormlight Series", 3.5),
        (
            "Dawnshard: Stormlight, Book 3.5",
            "B. Sanderson",
            "Dawnshard, Vol. 3.50",
            "Stormlight Series",
            3.5,
        ),
    ],
)
def test_a_series_and_volume_after_the_title_do_not_hide_an_owned_book(
    title: str, author: str, shelf_title: str, series: str, index: float
) -> None:
    shelf = [_volume_entry(shelf_title, author, series, index)]

    assert library_index.match_entries(_book(title=title, authors=[author]), shelf) == "owned"


@pytest.mark.parametrize(
    ("title", "shelf_title", "series", "index"),
    [
        # The first book is titled after the series, so only the number tells them apart.
        ("Dungeon Crawler Carl, Book 2", "Dungeon Crawler Carl", "Dungeon Crawler Carl", 1.0),
        ("Dungeon Crawler Carl, Book 2", "Dungeon Crawler Carl", "Dungeon Crawler Carl", None),
        ("Dungeon Crawler Carl, Book 2", "Dungeon Crawler Carl", None, None),
        ("Dungeon Crawler Carl, Book 2.5", "Dungeon Crawler Carl", "Dungeon Crawler Carl", 2.0),
        # The right position, under a title that names another work.
        ("Dungeon Crawler Carl, Book 2", "Carl's Doomsday Scenario", "Dungeon Crawler Carl", 2.0),
        # A number in the title itself is not a volume marker.
        ("The Jungle Book 2", "The Jungle Book", "The Jungle Book", 1.0),
        ("The Jungle Book 2", "The Jungle", "The Jungle", 2.0),
        # The number counts parts of the novel, not places in the publisher's series.
        ("War and Peace, Book 1", "War and Peace", "Penguin Classics", 1.0),
        # The shelf title's own number contradicts a position left at Calibre's default.
        ("Berserk, Vol. 1", "Berserk, Vol. 2", "Berserk", 1.0),
        ("Dune: Book One", "Dune 2", "Dune", 1.0),
        # A set filed at that position, however its title says so.
        ("One Piece, Vol. 2", "One Piece, Vol. 4-6", "One Piece", 2.0),
        ("One Piece, Vol. 2", "One Piece Omnibus", "One Piece", 2.0),
        # A spin-off or an omnibus whose long title is one word away from the main series.
        (
            "Re:ZERO -Starting Life in Another World-, Vol. 1",
            "Re:ZERO -Starting Life in Another World- Ex",
            "Re:ZERO -Starting Life in Another World-",
            1.0,
        ),
        (
            "Re:ZERO -Starting Life in Another World- Ex, Vol. 1",
            "Re:ZERO -Starting Life in Another World-",
            "Re:ZERO -Starting Life in Another World-",
            1.0,
        ),
        (
            "That Time I Got Reincarnated as a Slime Omnibus, Vol. 1",
            "That Time I Got Reincarnated as a Slime",
            "That Time I Got Reincarnated as a Slime",
            1.0,
        ),
    ],
)
def test_a_volume_marker_does_not_claim_another_book(
    title: str, shelf_title: str, series: str | None, index: float | None
) -> None:
    shelf = [_volume_entry(shelf_title, "Matt Dinniman", series, index)]

    assert library_index.match_entries(_book(title=title), shelf) is None


def test_a_volume_marker_still_needs_the_author() -> None:
    shelf = [_volume_entry("Dune", "Frank Herbert", "Dune", 1.0)]
    book = _book(title="Dune, Book 1", authors=["Someone Else"])

    assert library_index.match_entries(book, shelf) is None


# --------------------------------------------------------------------------- #
# Fail closed for callers that act on the answer
# --------------------------------------------------------------------------- #
def test_a_library_that_suddenly_lists_nothing_keeps_answering_from_the_earlier_index(
    providers: list[_Provider], monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    provider = _Provider("audio", {"audiobook"}, [_DCC_ENTRY])
    providers.append(provider)
    assert library_index.is_in_library(_book(), "audiobook") is True

    provider.entries = []  # the server's answer changed shape and every item vanished
    clock[0] += library_index._CACHE_TTL_SECONDS + 1
    warnings = _warnings(monkeypatch)

    assert library_index.is_in_library(_book(), "audiobook") is True
    assert library_index.is_in_library(_book(), "audiobook", strict=True) is True
    assert provider.fetches == 2  # the second answer came from the back-off, not a refetch
    assert len(warnings) == 1
    assert "listed no items" in warnings[0]


def test_a_library_that_was_never_indexed_may_be_empty(providers: list[_Provider]) -> None:
    providers.append(_Provider("audio", {"audiobook"}, []))

    assert library_index.is_in_library(_book(), "audiobook") is False
    assert library_index.is_in_library(_book(), "audiobook", strict=True) is False


def test_a_strict_check_still_refuses_during_the_back_off(
    providers: list[_Provider], clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, error=OSError("mount gone"))
    providers.append(provider)
    with pytest.raises(library_index.LibraryUnavailableError):
        library_index.is_in_library(_book(), "ebook", strict=True)

    # Inside the back-off nothing is fetched, and the answer must not fall back to "not owned".
    with pytest.raises(library_index.LibraryUnavailableError):
        library_index.is_in_library(_book(), "ebook", strict=True)
    assert provider.fetches == 1


def test_a_strict_check_refuses_to_guess_when_a_library_is_down_and_nothing_is_cached(
    providers: list[_Provider],
) -> None:
    providers.append(_Provider("ebook", {"ebook"}, error=OSError("mount gone")))

    with pytest.raises(library_index.LibraryUnavailableError, match=r"Ebook \(test\)"):
        library_index.is_in_library(_book(), "ebook", strict=True)


def test_a_strict_check_still_answers_from_a_stale_cache(
    providers: list[_Provider], clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, [_DCC_ENTRY])
    providers.append(provider)
    assert library_index.is_in_library(_book(), "ebook", strict=True) is True

    provider.error = RuntimeError("boom")
    clock[0] += library_index._CACHE_TTL_SECONDS + 1

    assert library_index.is_in_library(_book(), "ebook", strict=True) is True


def test_a_down_library_leaves_the_badges_fail_open(providers: list[_Provider]) -> None:
    providers.append(_Provider("ebook", {"ebook"}, error=OSError("mount gone")))

    # Fail-open is "not owned", but the format is omitted so the UI can tell it is unknown
    # rather than a confirmed deletion (which would unlock re-download).
    assert library_index.ownership(_book()) == {}


def test_a_down_library_does_not_hide_a_known_holding_from_another_provider(
    providers: list[_Provider],
) -> None:
    providers.append(_Provider("calibre", {"ebook"}, [_DCC_ENTRY]))
    providers.append(_Provider("abs", {"ebook"}, error=OSError("abs down")))

    assert library_index.ownership(_book()) == {"ebook": "owned"}


def test_a_stale_cache_still_answers_when_the_library_goes_down(
    providers: list[_Provider], clock: list[float]
) -> None:
    provider = _Provider("ebook", {"ebook"}, [_DCC_ENTRY])
    providers.append(provider)
    assert library_index.ownership(_book()) == {"ebook": "owned"}

    provider.error = OSError("mount gone")
    clock[0] += library_index._CACHE_TTL_SECONDS + 1

    assert library_index.ownership(_book()) == {"ebook": "owned"}


def test_a_fingerprint_error_does_not_freeze_the_first_index(
    providers: list[_Provider], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _Provider("ebook", {"ebook"}, [_DCC_ENTRY])

    def bad_fingerprint() -> object | None:
        raise RuntimeError("bad fingerprint")

    monkeypatch.setattr(provider, "fingerprint", bad_fingerprint)
    providers.append(provider)

    assert library_index.is_in_library(_book(), "ebook") is True
    assert provider.fetches == 1


def test_require_ready_names_the_library_that_cannot_be_read(providers: list[_Provider]) -> None:
    providers.append(_Provider("audiobook", {"audiobook"}, [_DCC_ENTRY]))
    providers.append(_Provider("ebook", {"ebook"}, error=OSError("mount gone")))

    with pytest.raises(library_index.LibraryUnavailableError, match=r"Ebook \(test\)"):
        library_index.require_ready()


def test_require_ready_passes_once_every_enabled_library_has_been_read(
    providers: list[_Provider],
) -> None:
    providers.append(_Provider("ebook", {"ebook"}, [_DCC_ENTRY]))
    providers.append(_Provider("audiobook", {"audiobook"}, [_DCC_ENTRY]))

    library_index.require_ready()  # does not raise


def test_require_ready_ignores_a_disabled_library(providers: list[_Provider]) -> None:
    providers.append(_Provider("ebook", {"ebook"}, enabled=False, error=OSError("mount gone")))

    library_index.require_ready()  # does not raise


def test_require_ready_only_checks_the_libraries_for_the_content_type(
    providers: list[_Provider],
) -> None:
    providers.append(_Provider("ebook", {"ebook"}, error=OSError("no such file")))
    providers.append(_Provider("audio", {"audiobook"}, [_entry("carl")]))

    library_index.require_ready("audiobook")

    with pytest.raises(library_index.LibraryUnavailableError, match="Ebook"):
        library_index.require_ready("ebook")


def test_matching_tokenises_the_title_once_for_all_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    """The title does not change between entries, so it is split into words once."""
    from shelfmark.core import text_match

    calls: list[str | None] = []
    real = text_match.significant_tokens

    def counting(text: str | None) -> list[str]:
        calls.append(text)
        return real(text)

    monkeypatch.setattr(text_match, "significant_tokens", counting)
    entries = [_entry("unrelated", f"word{i}", "someone") for i in range(50)]

    assert library_index.match_entries(_book(), entries) is None
    assert len(calls) <= 2


def test_a_number_word_in_the_title_does_not_stand_in_for_the_volume() -> None:
    """The shelf title says volume 2; its series position was left at 1."""
    book = BookMetadata(
        provider="hardcover", provider_id="1", title="Two Worlds, Vol. 1", authors=["Ann Author"]
    )
    entry = _volume_entry("Two Worlds, Vol. 2", "Ann Author", "Two Worlds", 1.0)
    assert library_index.match_entries(book, [entry]) is None
