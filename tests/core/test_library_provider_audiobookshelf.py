"""Tests for the Audiobookshelf library provider."""

from __future__ import annotations

from typing import Any

import pytest
import requests

from shelfmark.core import library_index
from shelfmark.core.library_providers import audiobookshelf
from shelfmark.metadata_providers import BookMetadata

pytestmark = pytest.mark.usefixtures("config")


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Settings the provider reads, starting empty."""
    values: dict[str, Any] = {}
    monkeypatch.setattr(
        audiobookshelf.app_config,
        "get",
        lambda key, default=None, user_id=None: values.get(key, default),
    )
    monkeypatch.setattr(library_index, "_cache", {})
    return values


def _item(title: str, author: str, rel_path: str = "", **meta: Any) -> dict[str, Any]:
    return {
        "relPath": rel_path,
        "media": {"metadata": {"title": title, "authorName": author, **meta}},
    }


def _searching(title: str, author: str = "James Patterson") -> BookMetadata:
    return BookMetadata(
        provider="hardcover",
        provider_id="1",
        title=title,
        authors=[author],
        search_title=title,
        search_author=author,
    )


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.payload


class _Session:
    def __init__(self, libraries: list[dict[str, Any]], pages: dict[int, dict[str, Any]]) -> None:
        self.libraries = libraries
        self.pages = pages
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: int = 0) -> _Response:
        self.calls.append((url, dict(params or {})))
        if url.endswith("/api/libraries"):
            return _Response({"libraries": self.libraries})
        return _Response(self.pages[int(self.calls[-1][1]["page"])])


def _install(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    monkeypatch.setattr(audiobookshelf, "_session", lambda url, token: session)
    monkeypatch.setattr(audiobookshelf, "_ITEMS_PAGE_LIMIT", 2)


def test_item_to_entry_tokenizes_title_author_and_path() -> None:
    item = _item(
        "Dungeon Crawler Carl",
        "Matt Dinniman",
        "Matt Dinniman/Dungeon Crawler Carl (2020)",
        isbn="978-0-593-82024-7",
        asin=" b08bkgyqxw ",
    )

    entry = audiobookshelf._item_to_entry(item)

    assert {"dungeon", "crawler", "carl", "matt", "dinniman", "2020"} <= entry.tokens
    assert entry.isbns == {"9780593820247"}
    assert entry.asins == {"B08BKGYQXW"}
    assert entry.external_ids == frozenset()


def test_item_to_entry_keeps_the_id_title_author_and_tags() -> None:
    item = {
        "id": "li_8gch9ve09orgn4fdz8",
        "relPath": "Terry Goodkind/Wizards First Rule",
        "media": {
            "metadata": {"title": "SOT 01: Wizards First Rule", "authorName": "Terry Goodkind"},
            "tags": ["fantasy", "", 3, "ebook-in-library"],
        },
    }

    entry = audiobookshelf._item_to_entry(item)

    assert entry.item_id == "li_8gch9ve09orgn4fdz8"
    assert entry.title == "SOT 01: Wizards First Rule"  # as Audiobookshelf shows it
    assert entry.author == "Terry Goodkind"
    assert entry.tags == {"fantasy", "ebook-in-library"}


def test_item_to_entry_indexes_both_forms_of_an_isbn10() -> None:
    entry = audiobookshelf._item_to_entry(_item("Carl", "Dinniman", isbn="059382024X"))

    assert entry.isbns == {"059382024X", "9780593820247"}


def test_item_to_entry_tolerates_missing_metadata() -> None:
    entry = audiobookshelf._item_to_entry({})

    assert (entry.tokens, entry.isbns, entry.asins) == (frozenset(), frozenset(), frozenset())


@pytest.mark.parametrize(
    ("shelf_title", "series", "author", "searching"),
    [
        ("Alex Cross 02: Kiss the Girls", "Alex Cross #2", "James Patterson", "Kiss the Girls"),
        ("Alex Cross 12: Cross", "Alex Cross #12", "James Patterson", "Cross"),
        ("Alex Cross 13: Double Cross", "Alex Cross #13", "James Patterson", "Double Cross"),
        (
            "DCC 2: Carl's Doomsday Scenario",
            "Dungeon Crawler Carl #2",
            "Matt Dinniman",
            "Carl's Doomsday Scenario",
        ),
        ("Reacher 19: Personal", "Jack Reacher #19", "Lee Child", "Personal"),
        ("Reacher 01: Killing Floor", "Jack Reacher #1", "Lee Child", "Killing Floor"),
    ],
)
def test_a_series_number_in_the_shelf_title_does_not_hide_the_book(
    shelf_title: str, series: str, author: str, searching: str
) -> None:
    entry = audiobookshelf._item_to_entry(_item(shelf_title, author, seriesName=series))

    assert library_index.match_entries(_searching(searching, author), [entry]) == "owned"


def test_a_search_title_that_carries_the_series_words_still_matches() -> None:
    """Metadata sources often title the same book "Kiss the Girls: Alex Cross"."""
    entry = audiobookshelf._item_to_entry(
        _item("Alex Cross 02: Kiss the Girls", "James Patterson", seriesName="Alex Cross #2")
    )

    assert library_index.match_entries(_searching("Kiss the Girls: Alex Cross"), [entry]) == "owned"


def test_a_numbered_shelf_title_still_does_not_match_a_different_book() -> None:
    entry = audiobookshelf._item_to_entry(
        _item("Alex Cross 02: Kiss the Girls", "James Patterson", seriesName="Alex Cross #2")
    )

    assert library_index.match_entries(_searching("Along Came a Spider"), [entry]) is None
    # A shorter search title is still a different book, as with "Dune" and "Dune Messiah".
    assert library_index.match_entries(_searching("Cross"), [entry]) is None


def test_a_number_before_a_colon_is_only_a_series_label_when_abs_reports_a_series() -> None:
    entry = audiobookshelf._item_to_entry(_item("Apollo 13: The Movie", "Someone"))

    assert library_index.match_entries(_searching("The Movie", "Someone"), [entry]) is None


def test_a_plain_shelf_title_is_unchanged_by_the_series_handling() -> None:
    entry = audiobookshelf._item_to_entry(
        _item("Kiss the Girls", "James Patterson", seriesName="Alex Cross #2")
    )

    assert library_index.match_entries(_searching("Kiss the Girls"), [entry]) == "owned"


@pytest.mark.parametrize(
    "shelf_title",
    [
        "Dungeon Crawler Carl (Full Cast Edition)",
        "Dungeon Crawler Carl (Audio Immersion Tunnel)",
        "Dungeon Crawler Carl (GraphicAudio)",
        "Dungeon Crawler Carl [Dramatized Adaptation]",
        "Dungeon Crawler Carl (Part 1 of 3) (Dramatized Adaptation)",
    ],
)
def test_an_alternate_edition_on_the_shelf_is_not_the_book(shelf_title: str) -> None:
    # A full-cast or dramatized recording shares the title and author of the
    # single-narrator original, but owning one is not owning the other. The bracketed
    # words stay in the title set, where the matcher reads them as naming another
    # edition.
    entry = audiobookshelf._item_to_entry(_item(shelf_title, "Matt Dinniman"))

    assert (
        library_index.match_entries(_searching("Dungeon Crawler Carl", "Matt Dinniman"), [entry])
        is None
    )


@pytest.mark.parametrize(
    ("shelf_title", "searching"),
    [
        ("Dungeon Crawler Carl (Unabridged)", "Dungeon Crawler Carl"),
        ("Dungeon Crawler Carl (Abridged)", "Dungeon Crawler Carl"),
        ("Dungeon Crawler Carl (Illustrated Edition)", "Dungeon Crawler Carl"),
        ("Dungeon Crawler Carl (Full Cast Edition)", "Dungeon Crawler Carl (Full Cast Edition)"),
    ],
)
def test_a_printing_word_or_the_same_edition_marker_is_still_the_book(
    shelf_title: str, searching: str
) -> None:
    # "(Unabridged)" is shelf noise, not an edition; and the edition asked for by its
    # own name is the one on the shelf.
    entry = audiobookshelf._item_to_entry(_item(shelf_title, "Matt Dinniman"))

    assert library_index.match_entries(_searching(searching, "Matt Dinniman"), [entry]) == "owned"


def test_a_marker_on_the_searched_title_alone_is_not_on_the_shelf() -> None:
    entry = audiobookshelf._item_to_entry(_item("Dungeon Crawler Carl", "Matt Dinniman"))

    assert (
        library_index.match_entries(
            _searching("Dungeon Crawler Carl (GraphicAudio)", "Matt Dinniman"), [entry]
        )
        is None
    )


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.payload


class _Session:
    def __init__(self, libraries: list[dict[str, Any]], pages: dict[int, dict[str, Any]]) -> None:
        self.libraries = libraries
        self.pages = pages
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: int = 0) -> _Response:
        self.calls.append((url, dict(params or {})))
        if url.endswith("/api/libraries"):
            return _Response({"libraries": self.libraries})
        return _Response(self.pages[int(self.calls[-1][1]["page"])])


def _install(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    monkeypatch.setattr(audiobookshelf, "_session", lambda url, token: session)
    monkeypatch.setattr(audiobookshelf, "_ITEMS_PAGE_LIMIT", 2)


def test_fetch_pages_through_book_libraries(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}, {"id": "pods", "mediaType": "podcast"}],
        pages={
            0: {"results": [_item("One", "A"), _item("Two", "B")], "total": 3},
            1: {"results": [_item("Three", "C")], "total": 3},
        },
    )
    _install(monkeypatch, session)

    entries = audiobookshelf._fetch_library_entries("http://abs", "token", [])

    assert [sorted(entry.tokens) for entry in entries] == [
        ["a", "one"],
        ["b", "two"],
        ["c", "three"],
    ]
    item_calls = [(url, params) for url, params in session.calls if url.endswith("/items")]
    assert [url for url, _ in item_calls] == ["http://abs/api/libraries/books/items"] * 2
    assert [params["page"] for _, params in item_calls] == [0, 1]
    assert all(params["limit"] == 2 for _, params in item_calls)


def test_fetch_honours_the_library_id_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}, {"id": "kids", "mediaType": "book"}],
        pages={0: {"results": [_item("One", "A")], "total": 1}},
    )
    _install(monkeypatch, session)

    entries = audiobookshelf._fetch_library_entries("http://abs", "token", ["kids"])

    assert len(entries) == 1
    assert [url for url, _ in session.calls if url.endswith("/items")] == [
        "http://abs/api/libraries/kids/items"
    ]


def test_a_library_that_reports_items_but_lists_none_is_an_error_not_an_empty_library(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={0: {"results": [], "total": 50}},
    )
    _install(monkeypatch, session)

    with pytest.raises(ValueError, match="reports 50 items"):
        audiobookshelf._fetch_library_entries("http://abs", "token", [])


@pytest.mark.parametrize("payload", [{"total": 3}, {"results": None, "total": 3}, [1, 2]])
def test_an_item_list_in_an_unexpected_shape_is_an_error(
    monkeypatch: pytest.MonkeyPatch, payload: Any
) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={0: payload},
    )
    _install(monkeypatch, session)

    with pytest.raises(TypeError, match="unexpected shape"):
        audiobookshelf._fetch_library_entries("http://abs", "token", [])


def test_a_really_empty_library_indexes_as_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={0: {"results": [], "total": 0}},
    )
    _install(monkeypatch, session)

    assert audiobookshelf._fetch_library_entries("http://abs", "token", []) == []


def test_fetch_stops_on_an_empty_later_page(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={
            0: {"results": [{"id": "1", "media": {"metadata": {"title": "One"}}}], "total": 50},
            1: {"results": [], "total": 50},
        },
    )
    _install(monkeypatch, session)

    assert len(audiobookshelf._fetch_library_entries("http://abs", "token", [])) == 1
    assert len([url for url, _ in session.calls if url.endswith("/items")]) == 2


@pytest.mark.parametrize(
    ("values", "enabled"),
    [
        (
            {
                "LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED": True,
                "AUDIOBOOKSHELF_URL": "http://abs/",
                "AUDIOBOOKSHELF_TOKEN": "t",
            },
            True,
        ),
        (
            {"LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED": True, "AUDIOBOOKSHELF_URL": "http://abs/"},
            False,
        ),
        (
            {
                "LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED": False,
                "AUDIOBOOKSHELF_URL": "http://abs/",
                "AUDIOBOOKSHELF_TOKEN": "t",
            },
            False,
        ),
    ],
    ids=["configured", "missing-token", "disabled"],
)
def test_provider_is_enabled_only_when_configured(
    config: dict[str, Any], values: dict[str, Any], enabled: bool
) -> None:
    config.update(values)
    provider = audiobookshelf.AudiobookshelfLibrary()

    assert provider.is_enabled() is enabled
    assert provider.describe() == "Audiobookshelf at http://abs"
    if not enabled:
        assert provider.fingerprint() is None


def test_fetch_entries_requires_url_and_token() -> None:
    provider = audiobookshelf.AudiobookshelfLibrary()

    assert provider.describe() == "Audiobookshelf"
    with pytest.raises(ValueError, match="URL and token"):
        provider.fetch_entries()


def test_fingerprint_tracks_library_count_and_scan_times(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book", "lastScan": 100, "lastUpdate": 200}],
        pages={0: {"results": [_item("One", "Someone")], "total": 1}},
    )
    _install(monkeypatch, session)
    config.update(
        {
            "LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED": True,
            "AUDIOBOOKSHELF_URL": "http://abs/",
            "AUDIOBOOKSHELF_TOKEN": "t",
        }
    )
    provider = audiobookshelf.AudiobookshelfLibrary()

    fingerprint = provider.fingerprint()

    assert fingerprint == (("books", 1, 100, 200),)
    session.pages[0]["total"] = 3
    assert provider.fingerprint() == (("books", 3, 100, 200),)
    session.libraries[0]["lastUpdate"] = 300
    assert provider.fingerprint() == (("books", 3, 100, 300),)


def test_fingerprint_tolerates_a_missing_item_count(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={0: {"results": []}},
    )
    _install(monkeypatch, session)
    config.update(
        {
            "LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED": True,
            "AUDIOBOOKSHELF_URL": "http://abs/",
            "AUDIOBOOKSHELF_TOKEN": "t",
        }
    )

    assert audiobookshelf.AudiobookshelfLibrary().fingerprint() == (("books", None, None, None),)


@pytest.mark.parametrize(
    ("mode", "url", "verify"),
    [
        ("disabled_local", "https://10.0.0.91:13378", False),
        ("disabled_local", "https://abs.example.com", True),
        ("enabled", "https://10.0.0.91:13378", True),
    ],
)
def test_session_honours_certificate_validation_for_the_server_url(
    config: dict[str, Any], sent_requests: Any, mode: str, url: str, verify: bool
) -> None:
    """Each request to the server is verified as Certificate Validation says for its URL."""
    config["CERTIFICATE_VALIDATION"] = mode

    audiobookshelf._session(url, "t").get(f"{url}/api/libraries")

    assert sent_requests.last()["verify"] is verify


def test_configured_url_is_normalized(config: dict[str, Any]) -> None:
    config.update(
        LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED=True,
        AUDIOBOOKSHELF_URL=' "abs.lan:13378/" ',
        AUDIOBOOKSHELF_TOKEN="t",
    )

    assert (
        audiobookshelf.AudiobookshelfLibrary().describe()
        == "Audiobookshelf at http://abs.lan:13378"
    )


def test_unsaved_form_values_override_the_saved_settings(config: dict[str, Any]) -> None:
    config.update(AUDIOBOOKSHELF_URL="http://saved:13378", AUDIOBOOKSHELF_TOKEN="saved")

    provider = audiobookshelf.AudiobookshelfLibrary({"AUDIOBOOKSHELF_URL": "http://form:13378"})

    assert provider.describe() == "Audiobookshelf at http://form:13378"


class _TagSession:
    """An Audiobookshelf that answers every item read with one status code."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code

    def get(self, url: str, timeout: int = 0) -> Any:
        status_code = self.status_code

        class _Answer:
            def __init__(self) -> None:
                self.status_code = status_code

            def raise_for_status(self) -> None:
                if status_code >= 400:
                    raise requests.HTTPError(f"{status_code} for {url}")

            def json(self) -> dict[str, Any]:
                return {"media": {"tags": ["favourite"]}}

        return _Answer()


def _tag_client(monkeypatch: pytest.MonkeyPatch, status_code: int) -> Any:
    monkeypatch.setattr(audiobookshelf, "_config", lambda overrides: (True, "http://abs", "t", []))
    monkeypatch.setattr(audiobookshelf, "_session", lambda url, token: _TagSession(status_code))
    return audiobookshelf.AudiobookshelfTagClient()


def test_a_403_on_the_item_read_is_a_forbidden_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _tag_client(monkeypatch, 403)

    with pytest.raises(audiobookshelf.AudiobookshelfForbiddenError):
        client.tags("li_1")


def test_another_failed_item_read_stays_an_ordinary_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _tag_client(monkeypatch, 500)

    with pytest.raises(requests.HTTPError):
        client.tags("li_1")


def test_the_item_read_returns_the_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _tag_client(monkeypatch, 200).tags("li_1") == ["favourite"]


@pytest.mark.parametrize(
    ("series_name", "expected"),
    [
        ("Alex Cross #2", ("Alex Cross", 2.0)),
        ("Dungeon Crawler Carl #2.5", ("Dungeon Crawler Carl", 2.5)),
        ("Sword of Truth", ("Sword of Truth", None)),
        ("Jack Reacher #1-3", ("Jack Reacher", None)),
        ("Jack Reacher #Books 1-3", ("Jack Reacher", None)),
        ("Love, Death & Robots #1", ("Love, Death & Robots", 1.0)),
        ("Love, Death & Robots #1, Anthologies #2", ("Love, Death & Robots", 1.0)),
        ("The Expanse #4, Expanse Novellas #2", ("The Expanse", 4.0)),
        ("", (None, None)),
        (None, (None, None)),
    ],
)
def test_the_series_field_gives_the_first_series_name_and_its_position(
    series_name: str | None, expected: tuple[str | None, float | None]
) -> None:
    assert audiobookshelf._parse_series_name(series_name) == expected


def test_an_entry_carries_the_series_its_position_and_the_author() -> None:
    entry = audiobookshelf._item_to_entry(
        _item(
            "DCC 2: Carl's Doomsday Scenario", "Matt Dinniman", seriesName="Dungeon Crawler Carl #2"
        )
    )

    assert (entry.series_name, entry.series_index, entry.author) == (
        "Dungeon Crawler Carl",
        2.0,
        "Matt Dinniman",
    )


def test_the_title_label_number_stands_in_for_a_missing_sequence() -> None:
    entry = audiobookshelf._item_to_entry(
        _item("Reacher 19: Personal", "Lee Child", seriesName="Jack Reacher")
    )

    assert (entry.series_name, entry.series_index) == ("Jack Reacher", 19.0)


def test_an_entry_outside_any_series_has_no_series_fields() -> None:
    entry = audiobookshelf._item_to_entry(_item("The Martian", "Andy Weir"))

    assert (entry.series_name, entry.series_index, entry.author) == (None, None, "Andy Weir")


def test_a_series_and_volume_match_when_only_the_series_field_names_the_series() -> None:
    """A flat library: neither the title nor the folder says which series it is."""
    entry = audiobookshelf._item_to_entry(
        _item(
            "This Inevitable Ruin",
            "Matt Dinniman",
            rel_path="This Inevitable Ruin",
            seriesName="Dungeon Crawler Carl #7",
        )
    )
    searching = _searching("This Inevitable Ruin: Dungeon Crawler Carl, Book 7", "Matt Dinniman")

    assert library_index.match_entries(searching, [entry]) == "owned"


def _held_item(title: str, author: str, **media: Any) -> dict[str, Any]:
    return {
        "id": f"li_{title.lower().replace(' ', '_')}",
        "relPath": f"{author}/{title}",
        "media": {"metadata": {"title": title, "authorName": author}, **media},
    }


@pytest.mark.parametrize(
    ("media", "expected"),
    [
        ({"numAudioFiles": 3}, frozenset({"audiobook"})),
        ({"numTracks": 2}, frozenset({"audiobook"})),
        ({"numAudioFiles": "2"}, frozenset({"audiobook"})),
        ({"numAudioFiles": 0, "ebookFormat": "epub"}, frozenset({"ebook"})),
        ({"numAudioFiles": 2, "ebookFormat": "pdf"}, frozenset({"audiobook", "ebook"})),
        ({"audioFiles": [{"ino": 1}]}, frozenset({"audiobook"})),
        ({"ebookFile": {"ino": 1}}, frozenset({"ebook"})),
        ({"numEbooks": 1}, frozenset({"ebook"})),
        ({"numAudioFiles": 0}, frozenset({"ebook"})),
        ({"numTracks": 0, "ebookFormat": ""}, frozenset({"ebook"})),
        ({"numAudioFiles": True}, frozenset({"ebook"})),
        ({"numAudioFiles": None}, frozenset({"ebook"})),
        ({"audioFiles": []}, frozenset({"ebook"})),
        ({}, frozenset({"audiobook"})),
    ],
    ids=[
        "audio-count",
        "track-count",
        "numeric-string",
        "ebook-format",
        "both",
        "audio-files",
        "ebook-file",
        "ebook-count",
        "no-audio",
        "no-audio-no-format",
        "bool-is-not-a-count",
        "null-count",
        "empty-audio-list",
        "no-marker",
    ],
)
def test_an_item_is_held_as_the_formats_it_carries(
    media: dict[str, Any], expected: frozenset[str]
) -> None:
    entry = audiobookshelf._item_to_entry(_held_item("Dune", "Frank Herbert", **media))

    assert entry.content_types == expected


def test_audiobookshelf_answers_for_both_formats(config: dict[str, Any]) -> None:
    assert audiobookshelf.AudiobookshelfLibrary().content_types == {"audiobook", "ebook"}


def test_fetch_keeps_each_items_formats_across_libraries(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    config.update(
        LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED=True,
        AUDIOBOOKSHELF_URL="http://abs",
        AUDIOBOOKSHELF_TOKEN="t",
    )

    class _TwoLibraries(_Session):
        def get(
            self, url: str, params: dict[str, Any] | None = None, timeout: int = 0
        ) -> _Response:
            self.calls.append((url, dict(params or {})))
            if url.endswith("/api/libraries"):
                return _Response(
                    {
                        "libraries": [
                            {
                                "id": "audio",
                                "mediaType": "book",
                                "settings": {"audiobooksOnly": True},
                            },
                            {"id": "ebooks", "mediaType": "book"},
                        ]
                    }
                )
            if "/libraries/audio/items" in url:
                return _Response(
                    {
                        "results": [_held_item("Dune", "Frank Herbert", numAudioFiles=1)],
                        "total": 1,
                    }
                )
            return _Response(
                {
                    "results": [
                        _held_item("The Martian", "Andy Weir", numAudioFiles=0, ebookFormat="epub")
                    ],
                    "total": 1,
                }
            )

    monkeypatch.setattr(audiobookshelf, "_session", lambda url, token: _TwoLibraries([], {}))

    entries = audiobookshelf._fetch_library_entries("http://abs", "token", [])

    assert {entry.title: entry.content_types for entry in entries} == {
        "Dune": frozenset({"audiobook"}),
        "The Martian": frozenset({"ebook"}),
    }


def test_the_ownership_check_reports_each_format_the_shelf_holds(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    config.update(
        LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED=True,
        AUDIOBOOKSHELF_URL="http://abs",
        AUDIOBOOKSHELF_TOKEN="t",
    )
    entries = [
        audiobookshelf._item_to_entry(_held_item("Dune", "Frank Herbert", numAudioFiles=1)),
        audiobookshelf._item_to_entry(
            _held_item("The Martian", "Andy Weir", numAudioFiles=0, ebookFormat="epub")
        ),
        audiobookshelf._item_to_entry(
            _held_item("Project Hail Mary", "Andy Weir", numAudioFiles=1, ebookFormat="epub")
        ),
    ]
    provider = audiobookshelf.AudiobookshelfLibrary()
    monkeypatch.setattr(provider, "fetch_entries", lambda: list(entries))
    monkeypatch.setattr(provider, "fingerprint", lambda: "fingerprint")
    monkeypatch.setattr(library_index, "all_providers", lambda overrides=None: [provider])

    assert library_index.enabled_content_types() == ["ebook", "audiobook"]
    assert library_index.ownership(_searching("Dune", "Frank Herbert")) == {
        "ebook": None,
        "audiobook": "owned",
    }
    assert library_index.ownership(_searching("The Martian", "Andy Weir")) == {
        "ebook": "owned",
        "audiobook": None,
    }
    assert library_index.ownership(_searching("Project Hail Mary", "Andy Weir")) == {
        "ebook": "owned",
        "audiobook": "owned",
    }
    assert [entry.title for entry in library_index.entries_for_content_type("ebook")] == [
        "The Martian",
        "Project Hail Mary",
    ]
    assert library_index.is_in_library(_searching("Dune", "Frank Herbert"), "ebook") is False


def test_the_test_button_message_reports_each_format_count(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    config.update(
        LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED=True,
        AUDIOBOOKSHELF_URL="http://abs",
        AUDIOBOOKSHELF_TOKEN="t",
    )
    entries = [
        audiobookshelf._item_to_entry(_held_item("Dune", "Frank Herbert", numAudioFiles=1)),
        audiobookshelf._item_to_entry(
            _held_item("The Martian", "Andy Weir", numAudioFiles=0, ebookFormat="epub")
        ),
    ]
    provider = audiobookshelf.AudiobookshelfLibrary()
    monkeypatch.setattr(provider, "fetch_entries", lambda: list(entries))
    monkeypatch.setattr(provider, "fingerprint", lambda: "fingerprint")
    monkeypatch.setattr(library_index, "all_providers", lambda overrides=None: [provider])

    result = library_index.test_connection("audiobookshelf", None)

    assert result == {
        "success": True,
        "message": "Audiobookshelf at http://abs: indexed 2 item(s) (1 ebook, 1 audiobook).",
    }


def test_a_subtitle_is_found_by_a_search_that_carries_it() -> None:
    entry = audiobookshelf._item_to_entry(
        _item(
            "The End of Craving",
            "Mark Schatzker",
            subtitle="Recovering the Lost Wisdom of Eating Well",
        )
    )

    with_subtitle = _searching(
        "The End of Craving: Recovering the Lost Wisdom of Eating Well", "Mark Schatzker"
    )
    assert library_index.match_entries(with_subtitle, [entry]) == "owned"
    assert (
        library_index.match_entries(_searching("The End of Craving", "Mark Schatzker"), [entry])
        == "owned"
    )
    # The subtitle is context, not title words: it must not read as another work.
    assert {"recovering", "wisdom", "eating"} <= entry.context_tokens
    assert "recovering" not in entry.title_tokens


def test_an_item_the_server_flags_missing_is_not_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={
            0: {
                "results": [
                    {**_item("Here", "A"), "id": "1"},
                    {**_item("Gone", "B"), "id": "2", "isMissing": True},
                ],
                "total": 2,
            }
        },
    )
    _install(monkeypatch, session)

    entries = audiobookshelf._fetch_library_entries("http://abs", "token", [])

    assert [entry.title for entry in entries] == ["Here"]


def test_an_all_missing_library_clears_the_previous_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={0: {"results": [{**_item("Here", "A"), "id": "1"}], "total": 1}},
    )
    _install(monkeypatch, session)
    overrides = {
        "LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED": True,
        "AUDIOBOOKSHELF_URL": "http://abs",
        "AUDIOBOOKSHELF_TOKEN": "token",
    }
    provider = audiobookshelf.AudiobookshelfLibrary(overrides)

    assert [entry.title for entry in library_index.entries_for_provider(provider)] == ["Here"]

    session.pages = {
        0: {
            "results": [{**_item("Gone", "B"), "id": "2", "isMissing": True}],
            "total": 1,
        }
    }
    monkeypatch.setattr(library_index, "_CACHE_TTL_SECONDS", 0)

    assert library_index.entries_for_provider(provider) == []
    assert library_index.entries_for_provider(provider, strict=True) == []

    checked = library_index.test_connection("audiobookshelf", overrides)
    assert checked["success"] is True
    assert "indexed 0 item(s)" in checked["message"]


def test_a_podcast_library_listed_by_id_is_not_indexed(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(
        libraries=[
            {"id": "books", "mediaType": "book"},
            {"id": "pods", "mediaType": "podcast"},
        ],
        pages={0: {"results": [_item("One", "A")], "total": 1}},
    )
    _install(monkeypatch, session)

    assert audiobookshelf._fetch_library_entries("http://abs", "token", ["pods"]) == []
    assert [url for url, _ in session.calls if url.endswith("/items")] == []


def test_deleting_the_last_book_clears_the_previous_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={0: {"results": [{**_item("Here", "A"), "id": "1"}], "total": 1}},
    )
    _install(monkeypatch, session)
    overrides = {
        "LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED": True,
        "AUDIOBOOKSHELF_URL": "http://abs",
        "AUDIOBOOKSHELF_TOKEN": "token",
    }
    provider = audiobookshelf.AudiobookshelfLibrary(overrides)

    assert [entry.title for entry in library_index.entries_for_provider(provider)] == ["Here"]

    session.pages = {0: {"results": [], "total": 0}}
    monkeypatch.setattr(library_index, "_CACHE_TTL_SECONDS", 0)

    assert library_index.entries_for_provider(provider) == []
    assert library_index.entries_for_provider(provider, strict=True) == []


def test_paging_continues_when_the_server_omits_a_total(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(
        libraries=[{"id": "books", "mediaType": "book"}],
        pages={
            0: {"results": [_item("One", "A"), _item("Two", "B")]},
            1: {"results": [_item("Three", "C"), _item("Four", "D")]},
            2: {"results": [_item("Five", "E")]},
        },
    )
    _install(monkeypatch, session)

    entries = audiobookshelf._fetch_library_entries("http://abs", "token", [])

    assert [entry.title for entry in entries] == ["One", "Two", "Three", "Four", "Five"]
