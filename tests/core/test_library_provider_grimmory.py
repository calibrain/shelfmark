"""Tests for the Grimmory library provider."""

from __future__ import annotations

from typing import Any

import pytest

from shelfmark.core import library_index
from shelfmark.core.library_providers import all_providers, grimmory
from shelfmark.metadata_providers import BookMetadata

pytestmark = pytest.mark.usefixtures("config")


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Settings the provider reads, starting empty."""
    values: dict[str, Any] = {}
    monkeypatch.setattr(
        grimmory.app_config,
        "get",
        lambda key, default=None, user_id=None: values.get(key, default),
    )
    monkeypatch.setattr(library_index, "_cache", {})
    return values


def _book(title: str, authors: list[Any], library_id: int = 1, **meta: Any) -> dict[str, Any]:
    return {
        "id": 7,
        "libraryId": library_id,
        "primaryFile": {"bookType": "EPUB"},
        "metadata": {"title": title, "authors": authors, **meta},
    }


def _searching(title: str, author: str) -> BookMetadata:
    return BookMetadata(
        provider="hardcover",
        provider_id="1",
        title=title,
        authors=[author],
        search_title=title,
        search_author=author,
    )


def test_book_to_entry_reads_title_authors_isbns_and_ids() -> None:
    entry = grimmory._book_to_entry(
        _book("Solaris", ["Stanisław Lem"], isbn13="978-0-15-602760-1", isbn10="0156027607")
    )

    assert {"solaris", "stanislaw", "lem"} <= entry.tokens
    assert entry.title_tokens == {"solaris"}
    assert entry.isbns == {"9780156027601", "0156027607"}
    assert (entry.item_id, entry.title, entry.author) == ("7", "Solaris", "Stanisław Lem")


def test_authors_may_be_names_or_objects() -> None:
    entry = grimmory._book_to_entry(_book("Dune", [{"name": "Frank Herbert"}, "", None]))

    assert entry.author == "Frank Herbert"
    assert {"frank", "herbert"} <= entry.context_tokens


def test_book_to_entry_tolerates_missing_metadata() -> None:
    entry = grimmory._book_to_entry({})

    assert (entry.tokens, entry.isbns, entry.author) == (frozenset(), frozenset(), None)


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ({"seriesName": "Old Kingdom", "seriesNumber": 2.0}, 2.0),
        ({"seriesName": "Old Kingdom", "seriesNumber": 0}, 0.0),
        ({"seriesName": "Old Kingdom"}, None),
        ({"seriesNumber": 2.0}, None),
    ],
)
def test_book_to_entry_reads_the_series_position(
    meta: dict[str, Any], expected: float | None
) -> None:
    entry = grimmory._book_to_entry(_book("Lirael", ["Garth Nix"], **meta))

    assert entry.series_index == expected


@pytest.mark.parametrize(
    ("shelf_title", "author", "searching"),
    [
        ("The Lost Metal--A Mistborn Novel", "Brandon Sanderson", "The Lost Metal"),
        ("Frankenstein--The 1818 Text", "Mary Shelley", "Frankenstein"),
        ("Of Shadow and Sea (The Elder Empire: Shadow Book 1)", "Will Wight", "Of Shadow and Sea"),
        ("Old Kingdom 01 - Sabriel", "Garth Nix", "Sabriel"),
        ("Fire with Fire, Second Edition", "Charles E. Gannon", "Fire with Fire"),
    ],
)
def test_subtitle_series_and_edition_words_do_not_hide_the_book(
    shelf_title: str, author: str, searching: str
) -> None:
    entry = grimmory._book_to_entry(_book(shelf_title, [author]))

    assert library_index.match_entries(_searching(searching, author), [entry]) == "owned"


@pytest.mark.parametrize(
    ("shelf_title", "author", "searching"),
    [
        ("The Lost Metal--A Mistborn Novel", "Brandon Sanderson", "The Alloy of Law"),
        ("Old Kingdom 01 - Sabriel", "Garth Nix", "Lirael"),
        ("Perihelion Summer", "Greg Egan", "The Perihelion"),
        ("Dune", "Frank Herbert", "Dune Messiah"),
    ],
)
def test_a_different_book_is_still_not_owned(shelf_title: str, author: str, searching: str) -> None:
    entry = grimmory._book_to_entry(_book(shelf_title, [author]))

    assert library_index.match_entries(_searching(searching, author), [entry]) is None


def test_an_isbn_match_needs_no_title_match() -> None:
    entry = grimmory._book_to_entry(_book("Untitled scan", [], isbn13="9780156027601"))
    book = BookMetadata(
        provider="hardcover", provider_id="1", title="Solaris", isbn_13="9780156027601"
    )

    assert library_index.match_entries(book, [entry]) == "owned"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Dune", ("Dune", [])),
        ("1984", ("1984", [])),
        ("Catch-22", ("Catch-22", [])),
        ("Apollo 13 - The Movie", ("The Movie", ["Apollo 13"])),
        ("The Lost Metal--A Mistborn Novel", ("The Lost Metal", ["A Mistborn Novel"])),
    ],
)
def test_split_title(title: str, expected: tuple[str, list[str]]) -> None:
    assert grimmory._split_title(title) == expected


class _Response:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self.payload


class _Session:
    def __init__(self, books: Any, login: Any = None, login_status: int = 200) -> None:
        self.books = books
        self.login = {"accessToken": "tok"} if login is None else login
        self.login_status = login_status
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def post(self, url: str, json: dict[str, Any], timeout: int = 0) -> _Response:
        self.calls.append(("POST", url, json))
        return _Response(self.login, self.login_status)

    def get(self, url: str, headers: dict[str, str], timeout: int = 0) -> _Response:
        self.calls.append(("GET", url, headers))
        return _Response(self.books)


def _install(monkeypatch: pytest.MonkeyPatch, session: _Session) -> None:
    monkeypatch.setattr(grimmory, "_session", lambda url: session)


def test_fetch_signs_in_and_lists_books(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session([_book("One", ["A"]), _book("Two", ["B"], library_id=2), "junk"])
    _install(monkeypatch, session)

    entries = grimmory._fetch_entries("http://grimmory:6060", "reader", "pw", set())

    assert [entry.title for entry in entries] == ["One", "Two"]
    assert session.calls[0] == (
        "POST",
        "http://grimmory:6060/api/v1/auth/login",
        {"username": "reader", "password": "pw"},
    )
    assert session.calls[1] == (
        "GET",
        "http://grimmory:6060/api/v1/books",
        {"Authorization": "Bearer tok"},
    )


def test_fetch_honours_the_library_id_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _Session([_book("One", ["A"]), _book("Two", ["B"], library_id=2)]))

    entries = grimmory._fetch_entries("http://g", "u", "p", {2})

    assert [entry.title for entry in entries] == ["Two"]


@pytest.mark.parametrize(
    ("files", "kept"),
    [
        ({"primaryFile": {"bookType": "EPUB"}}, True),
        ({"primaryFile": {"bookType": "AUDIOBOOK"}}, False),
        (
            {
                "primaryFile": {"bookType": "AUDIOBOOK"},
                "alternativeFormats": [{"bookType": "PDF"}],
            },
            True,
        ),
        ({"isPhysical": True}, False),
    ],
    ids=["ebook", "audiobook-only", "audiobook-and-ebook", "physical-only"],
)
def test_fetch_keeps_only_books_with_an_ebook_file(
    monkeypatch: pytest.MonkeyPatch, files: dict[str, Any], kept: bool
) -> None:
    book = _book("One", ["A"])
    del book["primaryFile"]
    _install(monkeypatch, _Session([{**book, **files}]))

    entries = grimmory._fetch_entries("http://g", "u", "p", set())

    assert bool(entries) is kept


@pytest.mark.parametrize("shelf_title", ["(Dune Messiah 2)", "Dune Messiah 02 - (Book 2)"])
def test_a_title_that_is_all_brackets_does_not_match_a_shorter_one(shelf_title: str) -> None:
    entry = grimmory._book_to_entry(_book(shelf_title, ["Frank Herbert"]))

    assert library_index.match_entries(_searching("Dune", "Frank Herbert"), [entry]) is None
    assert (
        library_index.match_entries(_searching("Dune Messiah", "Frank Herbert"), [entry]) == "owned"
    )


@pytest.mark.parametrize("payload", [{"books": []}, None, "x"])
def test_a_book_list_in_an_unexpected_shape_is_an_error(
    monkeypatch: pytest.MonkeyPatch, payload: Any
) -> None:
    _install(monkeypatch, _Session(payload))

    with pytest.raises(TypeError, match="unexpected shape"):
        grimmory._fetch_entries("http://g", "u", "p", set())


def test_a_rejected_login_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _Session([], login={}, login_status=401))

    with pytest.raises(ValueError, match="rejected"):
        grimmory._fetch_entries("http://g", "u", "p", set())


def test_a_login_without_a_token_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _Session([], login={"nope": 1}))

    with pytest.raises(ValueError, match="access token"):
        grimmory._fetch_entries("http://g", "u", "p", set())


@pytest.mark.parametrize(
    ("values", "enabled"),
    [
        (
            {
                "LIBRARY_CHECK_GRIMMORY_ENABLED": True,
                "BOOKLORE_HOST": "http://g/",
                "BOOKLORE_USERNAME": "u",
                "BOOKLORE_PASSWORD": "p",
            },
            True,
        ),
        (
            {
                "LIBRARY_CHECK_GRIMMORY_ENABLED": True,
                "BOOKLORE_HOST": "http://g/",
                "BOOKLORE_USERNAME": "u",
            },
            False,
        ),
        (
            {
                "LIBRARY_CHECK_GRIMMORY_ENABLED": False,
                "BOOKLORE_HOST": "http://g/",
                "BOOKLORE_USERNAME": "u",
                "BOOKLORE_PASSWORD": "p",
            },
            False,
        ),
    ],
    ids=["configured", "missing-password", "disabled"],
)
def test_provider_is_enabled_only_when_configured(
    config: dict[str, Any], values: dict[str, Any], enabled: bool
) -> None:
    config.update(values)
    provider = grimmory.GrimmoryLibrary()

    assert provider.is_enabled() is enabled
    assert provider.describe() == "Grimmory at http://g"


def test_unsaved_form_values_never_change_the_login(config: dict[str, Any]) -> None:
    config.update({"LIBRARY_CHECK_GRIMMORY_ENABLED": True, "BOOKLORE_HOST": "http://saved"})
    provider = grimmory.GrimmoryLibrary(
        {"BOOKLORE_HOST": "http://elsewhere", "BOOKLORE_PASSWORD": "x"}
    )

    assert provider.describe() == "Grimmory at http://saved"
    assert provider.is_enabled() is False


_SAVED_LOGIN = {
    "LIBRARY_CHECK_GRIMMORY_ENABLED": True,
    "BOOKLORE_HOST": "http://g",
    "BOOKLORE_USERNAME": "u",
    "BOOKLORE_PASSWORD": "p",
}


def test_a_blank_library_id_field_on_the_form_means_every_library(config: dict[str, Any]) -> None:
    config.update({**_SAVED_LOGIN, "GRIMMORY_LIBRARY_IDS": "1"})

    def ids(overrides: dict[str, Any] | None) -> set[int]:
        return grimmory._library_ids(grimmory._config(overrides)[4])

    assert ids({"GRIMMORY_LIBRARY_IDS": ""}) == set()
    assert ids({"GRIMMORY_LIBRARY_IDS": "2, 3"}) == {2, 3}
    assert ids({}) == {1}
    assert ids(None) == {1}


@pytest.mark.parametrize("ids_raw", ["abc", "1, abc", "1;2", "-1"])
def test_library_ids_that_are_not_numbers_are_an_error(ids_raw: str) -> None:
    with pytest.raises(ValueError, match="must be numbers"):
        grimmory._library_ids(ids_raw)


def test_an_invalid_saved_library_id_does_not_widen_the_check_to_every_library(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    config.update({**_SAVED_LOGIN, "GRIMMORY_LIBRARY_IDS": "abc"})
    _install(monkeypatch, _Session([_book("One", ["A"])]))

    with pytest.raises(library_index.LibraryUnavailableError, match="must be numbers"):
        library_index.entries_for_provider(grimmory.GrimmoryLibrary(), strict=True)


def test_fingerprint_names_the_selection(config: dict[str, Any]) -> None:
    config.update({**_SAVED_LOGIN, "GRIMMORY_LIBRARY_IDS": "2,1"})

    saved = grimmory.GrimmoryLibrary().fingerprint()

    assert saved == ("http://g", "u", (1, 2))
    assert grimmory.GrimmoryLibrary({"GRIMMORY_LIBRARY_IDS": "1"}).fingerprint() != saved


def test_a_test_with_unsaved_library_ids_does_not_replace_the_saved_index(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    config.update({**_SAVED_LOGIN, "GRIMMORY_LIBRARY_IDS": "1"})
    _install(monkeypatch, _Session([_book("One", ["A"]), _book("Two", ["B"], library_id=2)]))

    result = library_index.test_connection("grimmory", {"GRIMMORY_LIBRARY_IDS": "2"})
    entries = library_index.entries_for_provider(grimmory.GrimmoryLibrary(), strict=True)

    assert result["success"] is True
    assert [sorted(entry.title_tokens) for entry in entries] == [["one"]]


def test_a_saved_library_that_cannot_be_read_never_answers_with_a_test_result(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    config.update({**_SAVED_LOGIN, "GRIMMORY_LIBRARY_IDS": "1"})
    _install(monkeypatch, _Session([_book("One", ["A"]), _book("Two", ["B"], library_id=2)]))
    library_index.test_connection("grimmory", {"GRIMMORY_LIBRARY_IDS": ""})

    def unreachable(url: str) -> _Session:
        raise ConnectionError("Grimmory is down")

    monkeypatch.setattr(grimmory, "_session", unreachable)

    with pytest.raises(library_index.LibraryUnavailableError, match="down"):
        library_index.entries_for_provider(grimmory.GrimmoryLibrary(), strict=True)


def test_an_empty_saved_library_never_answers_with_a_test_result(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    config.update({**_SAVED_LOGIN, "GRIMMORY_LIBRARY_IDS": "3"})
    _install(monkeypatch, _Session([_book("Two", ["B"], library_id=2)]))
    library_index.test_connection("grimmory", {"GRIMMORY_LIBRARY_IDS": "2"})

    assert library_index.entries_for_provider(grimmory.GrimmoryLibrary(), strict=True) == []


def test_fetch_entries_requires_a_login() -> None:
    with pytest.raises(ValueError, match="URL, username and password"):
        grimmory.GrimmoryLibrary().fetch_entries()


def test_grimmory_is_one_of_the_providers() -> None:
    assert "grimmory" in [provider.name for provider in all_providers()]
