"""Tests for ZLibrarySource: availability, query order, release mapping."""

from dataclasses import replace
from unittest.mock import patch

import pytest

from shelfmark.core.search_plan import ReleaseSearchPlan, ReleaseSearchVariant
from shelfmark.metadata_providers import BookMetadata
from shelfmark.release_sources import SourceUnavailableError, get_handler, get_source
from shelfmark.release_sources.zlibrary import source as zlibrary_source
from shelfmark.release_sources.zlibrary.api import ZLibraryBook, ZLibraryError

_CONFIG = {
    "ZLIB_SEARCH_ENABLED": True,
    "ZLIB_SEARCH_DOMAINS": ["z-lib.example", "https://z-lib.example/", "https://zlib.example"],
    "ZLIB_EMAIL": " me@example.com ",
    "ZLIB_PASSWORD": "pw",
    "ZLIB_SEARCH_MAX_RESULTS": 20,
    "SUPPORTED_FORMATS": ["epub", "mobi"],
}

_BOOK = ZLibraryBook(
    id="1000001",
    hash="a1b2c3",
    title="Example Book",
    author="Jane Example",
    year="2026",
    language="en",
    extension="epub",
    size_bytes=5242880,
    size="5.00 MB",
    info_url="https://z-lib.example/book/AbCdEf1234/example-book.html",
)


def _book():
    return BookMetadata(
        provider="test", provider_id="1", title="Example Book", authors=["J. Example"]
    )


def _plan(**kwargs):
    values = {
        "languages": None,
        "isbn_candidates": ["9780000000002"],
        "author": "Jane Example",
        "title_variants": [ReleaseSearchVariant(title="Example Book", author="Jane Example")],
        "grouped_title_variants": [],
    }
    values.update(kwargs)
    return ReleaseSearchPlan(**values)


@pytest.fixture
def config_values():
    values = dict(_CONFIG)
    with (
        patch.object(zlibrary_source.config, "get", side_effect=lambda k, d=None: values.get(k, d)),
        patch(
            "shelfmark.download.postprocess.policy.core_config.config.get",
            side_effect=lambda k, d=None: values.get(k, d),
        ),
    ):
        yield values


def test_registered_with_a_handler():
    assert get_source("zlibrary").display_name == "Z-Library"
    assert get_handler("zlibrary") is not None


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, True),
        ({"ZLIB_SEARCH_ENABLED": False}, False),
        ({"ZLIB_SEARCH_ENABLED": "true"}, False),
        ({"ZLIB_SEARCH_DOMAINS": []}, False),
        ({"ZLIB_PASSWORD": ""}, False),
        ({"ZLIB_EMAIL": "", "ZLIB_SESSION_USER_ID": "7", "ZLIB_SESSION_KEY": "K"}, True),
        ({"ZLIB_EMAIL": "", "ZLIB_SESSION_USER_ID": "7"}, False),
    ],
)
def test_is_available(config_values, overrides, expected):
    config_values.update(overrides)
    assert zlibrary_source.ZLibrarySource().is_available() is expected


def test_client_gets_normalized_domains_and_account(config_values):
    client = zlibrary_source.build_client()
    assert client.domains == ["https://z-lib.example", "https://zlib.example"]
    assert (client.email, client.password) == ("me@example.com", "pw")


def test_search_maps_release_and_filters_formats(config_values):
    with patch.object(zlibrary_source.ZLibraryClient, "search", return_value=[_BOOK]) as search:
        releases = zlibrary_source.ZLibrarySource().search(_book(), _plan())

    search.assert_any_call("9780000000002", extensions=["epub", "mobi"], limit=20)
    (release,) = releases
    assert release.source == "zlibrary"
    assert release.source_id == "zlibrary:1000001:a1b2c3"
    assert release.title == "Example Book"
    assert release.format == "epub"
    assert release.language == "en"
    assert (release.size, release.size_bytes) == ("5.00 MB", 5242880)
    assert release.info_url == _BOOK.info_url
    assert release.download_url is None
    assert release.content_type == "ebook"
    assert release.extra["author"] == "Jane Example"
    assert release.extra["year"] == "2026"


def test_isbn_miss_falls_back_to_title_queries(config_values):
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        return [_BOOK] if query == "Example Book" else []

    with patch.object(zlibrary_source.ZLibraryClient, "search", side_effect=search):
        releases = zlibrary_source.ZLibrarySource().search(_book(), _plan())

    assert calls == [
        "9780000000002",
        "Example Book Jane Example",
        "Example Book",
    ]
    assert len(releases) == 1


def test_title_query_adds_the_other_languages_to_an_isbn_match(config_values):
    french = replace(_BOOK, id="1000002", language="fr", rating=4.5)
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        return [_BOOK] if query == "9780000000002" else [_BOOK, french]

    with patch.object(zlibrary_source.ZLibraryClient, "search", side_effect=search):
        releases = zlibrary_source.ZLibrarySource().search(_book(), _plan())

    assert calls == ["9780000000002", "Example Book Jane Example"]
    assert [release.language for release in releases] == ["en", "fr"]
    assert [release.extra["rating_display"] for release in releases] == [None, "★ 4.5"]
    assert releases[1].extra["rating"] == 4.5
    assert releases[0].extra["domain"] == "z-lib.example"


def test_title_alone_is_tried_when_title_and_author_add_nothing_to_an_isbn_match(config_values):
    french = replace(_BOOK, id="1000002", language="fr")
    answers = {"9780000000002": [_BOOK], "Example Book": [french]}

    with patch.object(
        zlibrary_source.ZLibraryClient, "search", side_effect=lambda q, **k: answers.get(q, [])
    ):
        releases = zlibrary_source.ZLibrarySource().search(_book(), _plan())

    assert [release.language for release in releases] == ["en", "fr"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [(25, 25), (0.5, 1), (500, 100), (0, 20), (-3, 20), (True, 20), ("x", 20)],
)
def test_result_limit_stays_within_1_to_100(config_values, monkeypatch, value, expected):
    monkeypatch.setattr(zlibrary_source, "_DEFAULT_MAX_RESULTS", 20)
    config_values["ZLIB_SEARCH_MAX_RESULTS"] = value
    assert zlibrary_source._max_results() == expected


def test_isbn_match_survives_a_failed_title_query(config_values):
    with patch.object(
        zlibrary_source.ZLibraryClient, "search", side_effect=[[_BOOK], ZLibraryError("down")]
    ):
        assert len(zlibrary_source.ZLibrarySource().search(_book(), _plan())) == 1


def test_every_column_has_a_width():
    config = zlibrary_source.ZLibrarySource().get_column_config()
    assert config.grid_template.split()[1:] == [column.width for column in config.columns]


def test_expanded_search_skips_the_isbn(config_values):
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        return [_BOOK]

    with patch.object(zlibrary_source.ZLibraryClient, "search", side_effect=search):
        zlibrary_source.ZLibrarySource().search(_book(), _plan(), expand_search=True)

    assert calls == ["Example Book Jane Example"]


def test_manual_query_is_used_verbatim(config_values):
    with patch.object(zlibrary_source.ZLibraryClient, "search", return_value=[]) as search:
        zlibrary_source.ZLibrarySource().search(_book(), _plan(manual_query="  example jane "))
    search.assert_called_once_with("example jane", extensions=["epub", "mobi"], limit=20)


def test_search_error_marks_source_unavailable(config_values):
    with (
        patch.object(
            zlibrary_source.ZLibraryClient,
            "search",
            side_effect=ZLibraryError("No Z-Library domain answered"),
        ),
        pytest.raises(SourceUnavailableError, match="No Z-Library domain answered"),
    ):
        zlibrary_source.ZLibrarySource().search(_book(), _plan())


@pytest.mark.parametrize(
    ("overrides", "content_type"),
    [({"ZLIB_SEARCH_ENABLED": False}, "ebook"), ({}, "audiobook")],
)
def test_disabled_or_audiobook_search_does_not_query(config_values, overrides, content_type):
    config_values.update(overrides)
    with patch.object(zlibrary_source.ZLibraryClient, "search") as search:
        releases = zlibrary_source.ZLibrarySource().search(
            _book(), _plan(), content_type=content_type
        )
    assert releases == []
    search.assert_not_called()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            [None, 1, "z-lib.example", " https://zlib.example/ "],
            ["https://z-lib.example", "https://zlib.example"],
        ),
        ("z-lib.example, https://zlib.example", ["https://z-lib.example", "https://zlib.example"]),
        (["https://[", "z-lib.example"], ["https://z-lib.example"]),
        (
            ["http://z-lib.example", "HTTP://zlib.example/"],
            ["https://z-lib.example", "https://zlib.example"],
        ),
        (None, []),
    ],
)
def test_normalize_domains_keeps_only_text_entries(value, expected):
    assert zlibrary_source.normalize_domains(value) == expected
