"""Tests for AlexandriaSource: availability, query building, hit mapping and errors."""

import base64
from unittest.mock import MagicMock, patch

import pytest
import requests

from shelfmark.core.search_plan import ReleaseSearchPlan, ReleaseSearchVariant
from shelfmark.metadata_providers import BookMetadata
from shelfmark.release_sources import (
    ColumnRenderType,
    LeadingCellType,
    ReleaseProtocol,
    ReleaseSource,
    SourceUnavailableError,
    get_source,
)
from shelfmark.release_sources.alexandria import source as alexandria_source
from shelfmark.release_sources.alexandria.source import (
    AlexandriaSource,
    _build_query_candidates,
)

_RECORD_ID = "473d40b9629d69b60a48e2fd0dd30b9b"
_OTHER_ID = "87c47a52024633560d2f1f7cf88c4c88"
_CONFIG = {
    "ALEXANDRIA_ENABLED": True,
    "ALEXANDRIA_URL": "http://192.168.1.7:8473/",
    "ALEXANDRIA_MAX_RESULTS": 25,
}


def _hit(record_id=_RECORD_ID, **overrides):
    hit = {
        "id": record_id,
        "filesize": 430183,
        "extension": "epub",
        "author": "J. R. R. Tolkien",
        "title": "The Hobbit",
        "year": "2012",
        "language": "en",
        "isbns": [],
        "archive_bytes": None,
        "large_piece": True,
        "downloadable": True,
    }
    hit.update(overrides)
    return hit


def _book(title="The Hobbit", cover_url=None):
    return BookMetadata(
        provider="test",
        provider_id="1",
        title=title,
        authors=["J. R. R. Tolkien"],
        cover_url=cover_url,
    )


def _plan(**overrides) -> ReleaseSearchPlan:
    defaults = {
        "languages": None,
        "isbn_candidates": [],
        "author": "J. R. R. Tolkien",
        "title_variants": [ReleaseSearchVariant(title="The Hobbit", author="J. R. R. Tolkien")],
        "grouped_title_variants": [],
    }
    defaults.update(overrides)
    return ReleaseSearchPlan(**defaults)


def _response(payload=None, *, status=200, text=""):
    response = MagicMock()
    response.status_code = status
    response.text = text
    if payload is not None:
        response.json.return_value = payload
    else:
        response.json.side_effect = ValueError("no json")
    return response


@pytest.fixture
def config_values():
    values = dict(_CONFIG)
    with patch.object(
        alexandria_source.config, "get", side_effect=lambda k, d=None: values.get(k, d)
    ):
        yield values


def _get_session(return_value=None, side_effect=None):
    session = MagicMock()
    session.get.return_value = return_value
    session.get.side_effect = side_effect
    return patch("shelfmark.download.network.get_session", return_value=session), session


def test_registered_under_alexandria():
    source = get_source("alexandria")
    assert source.display_name == "Alexandria"
    assert source.supported_content_types == ["ebook"]
    assert source.search_results_are_releases() is False


def test_get_record_override_returns_none():
    source = AlexandriaSource()
    assert AlexandriaSource.get_record is not ReleaseSource.get_record
    assert source.get_record(_RECORD_ID) is None
    assert source.get_record(f"alexandria:{_RECORD_ID}", fetch_download_count=False) is None


def test_get_base_url_normalizes_configured_url(config_values):
    config_values["ALEXANDRIA_URL"] = "192.168.1.7:8473/"
    assert alexandria_source.get_base_url() == "http://192.168.1.7:8473"


@pytest.mark.parametrize("bad_url", ["/foo", "ftp://192.168.1.7:8473", "file:///etc/passwd"])
def test_get_base_url_rejects_non_http_urls(config_values, bad_url):
    config_values["ALEXANDRIA_URL"] = bad_url
    assert alexandria_source.get_base_url() == ""


def test_is_available_checks_enabled_and_configured(config_values):
    patcher, session = _get_session(_response({"records": 10}))
    with patcher:
        assert AlexandriaSource().is_available() is True
    session.get.assert_not_called()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"ALEXANDRIA_ENABLED": False}, False),
        ({"ALEXANDRIA_ENABLED": "true"}, False),
        ({"ALEXANDRIA_URL": ""}, False),
        ({"ALEXANDRIA_URL": "/relative"}, False),
    ],
)
def test_is_available_rejects_disabled_or_unconfigured(config_values, overrides, expected):
    config_values.update(overrides)
    patcher, session = _get_session(_response({"records": 10}))
    with patcher:
        assert AlexandriaSource().is_available() is expected
    session.get.assert_not_called()


def test_search_maps_hits_and_filters_unqueueable_records(config_values):
    hits = [
        _hit(_RECORD_ID),
        _hit("no-download", downloadable=False),
        _hit(_OTHER_ID, archive_bytes=331100026880),
        _hit(
            "second",
            title="The Hobbit, or There and Back Again",
            author="Tolkien, J. R. R.",
            year="2009",
            language="en",
            large_piece=False,
            filesize=1942659,
        ),
    ]
    patcher, session = _get_session(_response(hits))
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan())

    assert [r.source_id for r in releases] == [
        f"alexandria:{_RECORD_ID}",
        "alexandria:second",
    ]
    session.get.assert_called_once_with(
        "http://192.168.1.7:8473/api/search",
        params={"q": "The Hobbit J. R. R. Tolkien", "limit": 25},
        timeout=(5, 15),
    )
    first = releases[0]
    assert first.source == "alexandria"
    assert first.title == "The Hobbit"
    assert first.format == "epub"
    assert first.language == "en"
    assert first.size == "420.1 KB"
    assert first.size_bytes == 430183
    assert first.protocol == ReleaseProtocol.TORRENT
    assert first.indexer == "Alexandria"
    assert first.content_type == "ebook"
    assert first.download_url is None
    assert first.info_url is None
    assert first.extra == {
        "author": "J. R. R. Tolkien",
        "year": "2012",
        "language": "en",
        "large_piece": True,
    }
    second = releases[1]
    assert second.size == "1.9 MB"
    assert second.extra["large_piece"] is False


def test_search_uses_isbn_candidate_before_title_query(config_values):
    calls = []

    def get(url, params=None, timeout=None):
        calls.append(params)
        if len(calls) == 1:
            return _response([])
        return _response([_hit()])

    patcher, session = _get_session(side_effect=get)
    source = AlexandriaSource()
    with patcher:
        releases = source.search(_book(), _plan(isbn_candidates=["9780261102217"]))

    assert [r.source_id for r in releases] == [f"alexandria:{_RECORD_ID}"]
    assert calls == [
        {"q": "9780261102217", "limit": 25},
        {"q": "The Hobbit J. R. R. Tolkien", "limit": 25},
    ]
    assert session.get.call_count == 2
    assert getattr(source, "last_search_type", None) == "title_author"


def test_search_marks_isbn_hit_as_isbn_search_type(config_values):
    patcher, _ = _get_session(_response([_hit()]))
    source = AlexandriaSource()
    with patcher:
        releases = source.search(_book(), _plan(isbn_candidates=["9780261102217"]))

    assert len(releases) == 1
    assert getattr(source, "last_search_type", None) == "isbn"


def test_search_skip_isbn_candidates_when_expanding(config_values):
    calls = []

    def get(url, params=None, timeout=None):
        assert params is not None
        calls.append(params["q"])
        return [_hit()]

    patcher, _ = _get_session(side_effect=lambda *a, **k: _response(get(*a, **k)))
    source = AlexandriaSource()
    with patcher:
        releases = source.search(
            _book(),
            _plan(isbn_candidates=["9780261102217"]),
            expand_search=True,
        )

    assert calls == ["The Hobbit J. R. R. Tolkien"]
    assert len(releases) == 1
    assert getattr(source, "last_search_type", None) == "title_author"


def test_search_stops_when_deadline_expired(config_values):
    patcher, session = _get_session(_response([_hit()]))
    with (
        patcher,
        patch.object(alexandria_source.search_deadline, "expired", return_value=True),
    ):
        assert AlexandriaSource().search(_book(), _plan()) == []
    session.get.assert_not_called()


def test_search_filters_unsupported_formats_and_requests_single_format(config_values):
    hits = [_hit("pdf-hit", extension="pdf"), _hit(_RECORD_ID, extension="epub")]
    patcher, session = _get_session(_response(hits))
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan())

    assert [r.source_id for r in releases] == [f"alexandria:{_RECORD_ID}"]
    assert "extension" not in session.get.call_args.kwargs["params"]

    config_values["SUPPORTED_FORMATS"] = ["epub"]
    patcher, session = _get_session(_response(hits))
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan())

    assert [r.source_id for r in releases] == [f"alexandria:{_RECORD_ID}"]
    assert session.get.call_args.kwargs["params"] == {
        "q": "The Hobbit J. R. R. Tolkien",
        "limit": 25,
        "extension": "epub",
    }


def test_search_sets_book_cover_preview_when_caching_enabled(config_values):
    cover_url = "https://covers.openlibrary.org/b/id/1.jpg"
    patcher, _ = _get_session(_response([_hit()]))
    with (
        patcher,
        patch("shelfmark.config.env.is_covers_cache_enabled", return_value=True),
    ):
        releases = AlexandriaSource().search(_book(cover_url=cover_url), _plan())

    encoded = base64.urlsafe_b64encode(cover_url.encode()).decode()
    assert releases[0].extra["preview"] == f"/api/covers/test_1?url={encoded}"


def test_search_omits_external_preview_when_caching_disabled(config_values):
    cover_url = "https://covers.openlibrary.org/b/id/1.jpg"
    patcher, _ = _get_session(_response([_hit()]))
    with (
        patcher,
        patch("shelfmark.config.env.is_covers_cache_enabled", return_value=False),
    ):
        releases = AlexandriaSource().search(_book(cover_url=cover_url), _plan())

    assert releases[0].extra == {
        "author": "J. R. R. Tolkien",
        "year": "2012",
        "language": "en",
        "large_piece": True,
    }


def test_column_config_exposes_sortable_year_size_and_book_thumbnail():
    column_config = AlexandriaSource().get_column_config()
    columns = {column.key: column for column in column_config.columns}

    assert list(columns) == ["extra.language", "format", "extra.year", "size"]
    assert columns["format"].render_type is ColumnRenderType.BADGE
    assert columns["format"].sortable is True
    assert columns["extra.year"].sortable is True
    assert columns["extra.year"].hide_mobile is True
    assert columns["size"].sortable is True
    assert columns["size"].sort_key == "size_bytes"
    assert column_config.leading_cell is not None
    assert column_config.leading_cell.type is LeadingCellType.THUMBNAIL


def test_search_skips_isbn_candidate_when_manual_query(config_values):
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        releases = AlexandriaSource().search(
            _book(),
            _plan(
                manual_query="  hobbit tolkien  ",
                isbn_candidates=["9780261102217"],
                title_variants=[],
            ),
        )

    assert len(releases) == 1
    session.get.assert_called_once_with(
        "http://192.168.1.7:8473/api/search",
        params={"q": "hobbit tolkien", "limit": 25},
        timeout=(5, 15),
    )


def test_search_falls_back_to_title_only_query(config_values):
    calls = []

    def get(url, params=None, timeout=None):
        assert params is not None
        calls.append(params["q"])
        return [] if len(calls) == 1 else [_hit()]

    patcher, _ = _get_session(side_effect=lambda *a, **k: _response(get(*a, **k)))
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan())

    assert calls == ["The Hobbit J. R. R. Tolkien", "The Hobbit"]
    assert len(releases) == 1


def test_search_continues_past_filtered_results(config_values):
    calls = []

    def get(url, params=None, timeout=None):
        assert params is not None
        calls.append(params["q"])
        if len(calls) == 1:
            return [_hit(_OTHER_ID, archive_bytes=331100026880)]
        return [_hit()]

    patcher, _ = _get_session(side_effect=lambda *a, **k: _response(get(*a, **k)))
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan())

    assert calls == ["The Hobbit J. R. R. Tolkien", "The Hobbit"]
    assert [r.source_id for r in releases] == [f"alexandria:{_RECORD_ID}"]


def test_search_sends_single_language_filter(config_values):
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        AlexandriaSource().search(_book(), _plan(languages=["en"]))
    session.get.assert_called_once_with(
        "http://192.168.1.7:8473/api/search",
        params={"q": "The Hobbit J. R. R. Tolkien", "limit": 25, "language": "en"},
        timeout=(5, 15),
    )


def test_search_filters_hits_to_all_selected_languages(config_values):
    hits = [
        _hit("fr-hit", language="fr"),
        _hit("de-hit", language="de"),
        _hit(_RECORD_ID, language="en"),
    ]
    patcher, session = _get_session(_response(hits))
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan(languages=["en", "de"]))
    assert "language" not in session.get.call_args.kwargs["params"]
    assert [r.source_id for r in releases] == [
        "alexandria:de-hit",
        f"alexandria:{_RECORD_ID}",
    ]


def test_search_drops_hits_without_language_when_filter_is_set(config_values):
    hits = [_hit("no-language", language=None), _hit("de-hit", language="de")]
    patcher, _ = _get_session(_response(hits))
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan(languages=["en", "de"]))
    assert [r.source_id for r in releases] == ["alexandria:de-hit"]


def test_search_clamps_max_results_and_uses_configured_value(config_values):
    config_values["ALEXANDRIA_MAX_RESULTS"] = 500
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        AlexandriaSource().search(_book(), _plan())
    assert session.get.call_args.kwargs["params"]["limit"] == 100

    config_values["ALEXANDRIA_MAX_RESULTS"] = 12
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        AlexandriaSource().search(_book(), _plan())
    assert session.get.call_args.kwargs["params"]["limit"] == 12


def test_search_empty_results_tries_all_queries(config_values):
    patcher, session = _get_session(_response([]))
    with patcher:
        assert AlexandriaSource().search(_book(), _plan()) == []
    assert session.get.call_count == 2


def test_search_skips_malformed_hits(config_values):
    hits = [{"title": "No id"}, "not a dict", _hit()]
    patcher, _ = _get_session(_response(hits))
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan())
    assert [r.source_id for r in releases] == [f"alexandria:{_RECORD_ID}"]


def test_search_error_marks_source_unavailable(config_values):
    patcher, _ = _get_session(_response({"error": "database is locked"}, status=500))
    with patcher, pytest.raises(SourceUnavailableError) as exc_info:
        AlexandriaSource().search(_book(), _plan())
    assert "Alexandria search failed: database is locked" in str(exc_info.value)


def test_search_connection_error_marks_source_unavailable(config_values):
    error = requests.ConnectionError(
        "failed for http://user:pass@alex.local:8473/api/search?apikey=secretvalue"
    )
    patcher, _ = _get_session(side_effect=error)
    with patcher, pytest.raises(SourceUnavailableError) as exc_info:
        AlexandriaSource().search(_book(), _plan())
    message = str(exc_info.value)
    assert "Alexandria search failed" in message
    assert "secretvalue" not in message
    assert "pass" not in message


def test_search_invalid_json_marks_source_unavailable(config_values):
    patcher, _ = _get_session(_response(status=200))
    with patcher, pytest.raises(SourceUnavailableError, match="invalid search response"):
        AlexandriaSource().search(_book(), _plan())


def test_search_unexpected_payload_marks_source_unavailable(config_values):
    patcher, _ = _get_session(_response({"hits": []}))
    with patcher, pytest.raises(SourceUnavailableError, match="unexpected search response"):
        AlexandriaSource().search(_book(), _plan())


def test_search_raises_when_enabled_without_url(config_values):
    config_values["ALEXANDRIA_URL"] = ""
    patcher, _ = _get_session(_response([_hit()]))
    with patcher, pytest.raises(SourceUnavailableError, match="URL is not configured"):
        AlexandriaSource().search(_book(), _plan())


def test_disabled_source_does_not_search(config_values):
    config_values["ALEXANDRIA_ENABLED"] = False
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        assert AlexandriaSource().search(_book(), _plan()) == []
    session.get.assert_not_called()


def test_audiobook_content_type_is_not_searched(config_values):
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        assert AlexandriaSource().search(_book(), _plan(), content_type="audiobook") == []
    session.get.assert_not_called()


def test_build_query_candidates_manual_query_wins():
    plan = _plan(manual_query="  attack on titan  ", title_variants=[])
    assert _build_query_candidates(plan, _book("ignored")) == ["attack on titan"]


def test_build_query_candidates_isbn_then_title_then_title_only():
    plan = _plan(
        isbn_candidates=["9780261102217", "0261102214"],
        title_variants=[ReleaseSearchVariant(title="The Hobbit", author="Tolkien")],
    )
    assert _build_query_candidates(plan, _book()) == [
        "9780261102217",
        "0261102214",
        "The Hobbit Tolkien",
        "The Hobbit",
    ]


def test_build_query_candidates_expand_search_skips_isbns():
    plan = _plan(
        isbn_candidates=["9780261102217", "0261102214"],
        title_variants=[ReleaseSearchVariant(title="The Hobbit", author="Tolkien")],
    )
    assert _build_query_candidates(plan, _book(), expand_search=True) == [
        "The Hobbit Tolkien",
        "The Hobbit",
    ]


def test_build_query_candidates_dedups_when_no_author():
    plan = _plan(title_variants=[ReleaseSearchVariant(title="Dune", author="")])
    assert _build_query_candidates(plan, _book()) == ["Dune"]


def test_build_query_candidates_falls_back_to_book_title():
    plan = _plan(title_variants=[])
    assert _build_query_candidates(plan, _book("Dune")) == ["Dune"]


def test_build_query_candidates_includes_localized_title_variants():
    plan = _plan(
        isbn_candidates=["9780261102217"],
        title_variants=[
            ReleaseSearchVariant(title="The Hobbit", author="Tolkien"),
            ReleaseSearchVariant(title="Der Hobbit", author="Tolkien", languages=["de"]),
        ],
    )
    assert _build_query_candidates(plan, _book()) == [
        "9780261102217",
        "The Hobbit Tolkien",
        "The Hobbit",
        "Der Hobbit Tolkien",
        "Der Hobbit",
    ]


@pytest.mark.parametrize(
    "value",
    [float("inf"), float("-inf"), 0.5, 0],
)
def test_max_results_falls_back_to_default_for_unusable_values(config_values, value):
    config_values["ALEXANDRIA_MAX_RESULTS"] = value
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        AlexandriaSource().search(_book(), _plan())
    assert session.get.call_args.kwargs["params"]["limit"] == 25


def test_budget_bounded_timeout_caps_to_remaining_budget():
    deadline = MagicMock(remaining=3.0)

    assert alexandria_source._budget_bounded_timeout(deadline) == (3.0, 3.0)
    assert alexandria_source._budget_bounded_timeout(None) == (5, 15)


def test_search_caps_request_timeout_to_remaining_budget(config_values):
    patcher, session = _get_session(_response([_hit()]))
    with (
        patcher,
        alexandria_source.search_deadline.search_deadline(1.0),
    ):
        AlexandriaSource().search(_book(), _plan())
    timeout = session.get.call_args.kwargs["timeout"]
    assert timeout[0] <= 1.0
    assert timeout[1] <= 1.0


def test_search_budget_timeout_stops_without_error(config_values):
    patcher, session = _get_session(side_effect=requests.exceptions.ReadTimeout("budget spent"))
    with (
        patcher,
        patch.object(
            alexandria_source.search_deadline,
            "expired",
            side_effect=[False, True, True],
        ),
    ):
        assert AlexandriaSource().search(_book(), _plan()) == []
    assert session.get.call_count == 1


def test_max_results_caps_huge_positive_int(config_values):
    config_values["ALEXANDRIA_MAX_RESULTS"] = 10**400
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        AlexandriaSource().search(_book(), _plan())
    assert session.get.call_args.kwargs["params"]["limit"] == 100


def test_search_wrapped_body_read_timeout_stops_when_budget_expired(config_values):
    wrapped = requests.exceptions.ConnectionError("Read timed out")
    wrapped.__cause__ = TimeoutError("Read timed out")
    patcher, session = _get_session(side_effect=wrapped)
    with (
        patcher,
        patch.object(
            alexandria_source.search_deadline,
            "expired",
            side_effect=[False, True, True],
        ),
    ):
        assert AlexandriaSource().search(_book(), _plan()) == []
    assert session.get.call_count == 1


def test_search_json_body_read_timeout_stops_when_budget_expired(config_values):
    response = _response([_hit()])
    wrapped = requests.exceptions.ConnectionError("Read timed out")
    wrapped.__cause__ = TimeoutError("Read timed out")
    response.json.side_effect = wrapped
    patcher, _ = _get_session(response)
    with (
        patcher,
        patch.object(
            alexandria_source.search_deadline,
            "expired",
            side_effect=[False, True, True],
        ),
    ):
        assert AlexandriaSource().search(_book(), _plan()) == []


def test_search_connection_error_after_budget_expiry_still_raises(config_values):
    patcher, _ = _get_session(side_effect=requests.exceptions.ConnectionError("refused"))
    with (
        patcher,
        patch.object(
            alexandria_source.search_deadline,
            "expired",
            side_effect=[False, True, True],
        ),
        pytest.raises(SourceUnavailableError),
    ):
        AlexandriaSource().search(_book(), _plan())
