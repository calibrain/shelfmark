"""Tests for ZLibrarySource: availability, query order, release mapping."""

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

    search.assert_called_once_with("9780000000002", extensions=["epub", "mobi"], limit=20)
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


@pytest.mark.parametrize(
    ("value", "limit"), [(0.5, 1), (0, 1), (-3, 1), (40, 40), (500, 100), (True, 25), (None, 25)]
)
def test_result_limit_is_kept_within_the_allowed_range(config_values, value, limit):
    config_values["ZLIB_SEARCH_MAX_RESULTS"] = value

    with patch.object(zlibrary_source.ZLibraryClient, "search", return_value=[_BOOK]) as search:
        zlibrary_source.ZLibrarySource().search(_book(), _plan())

    assert search.call_args.kwargs["limit"] == limit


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
        # The account is sent to these addresses, so never in clear text.
        (
            ["http://z-lib.example", "HTTP://zlib.example:8443/mirror/", "https://z-lib.example"],
            ["https://z-lib.example", "https://zlib.example:8443/mirror"],
        ),
        (["/eapi", "https://"], []),
        # An unbalanced bracket is not a URL; the domains around it still count.
        (
            ["https://z-lib.example]", "z-lib.example", "https://[zlib.example", "z-lib.example/"],
            ["https://z-lib.example"],
        ),
        (None, []),
    ],
)
def test_normalize_domains_keeps_only_usable_entries(value, expected):
    assert zlibrary_source.normalize_domains(value) == expected
