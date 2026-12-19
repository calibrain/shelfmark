"""Tests for AlexandriaSource: availability, query building, hit mapping and errors."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from shelfmark.core.search_plan import ReleaseSearchPlan, ReleaseSearchVariant
from shelfmark.metadata_providers import BookMetadata
from shelfmark.release_sources import ReleaseProtocol, SourceUnavailableError, get_source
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


def _book(title="The Hobbit"):
    return BookMetadata(
        provider="test",
        provider_id="1",
        title=title,
        authors=["J. R. R. Tolkien"],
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
    assert source.search_results_are_releases() is True


def test_get_base_url_normalizes_configured_url(config_values):
    config_values["ALEXANDRIA_URL"] = "192.168.1.7:8473/"
    assert alexandria_source.get_base_url() == "http://192.168.1.7:8473"


def test_is_available_checks_enabled_and_health(config_values):
    patcher, session = _get_session(_response({"records": 10}))
    with patcher:
        assert AlexandriaSource().is_available() is True
    session.get.assert_called_once_with("http://192.168.1.7:8473/api/health", timeout=(2, 4))


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"ALEXANDRIA_ENABLED": False}, False),
        ({"ALEXANDRIA_ENABLED": "true"}, False),
        ({"ALEXANDRIA_URL": ""}, False),
    ],
)
def test_is_available_rejects_disabled_or_unconfigured(config_values, overrides, expected):
    config_values.update(overrides)
    patcher, session = _get_session(_response({"records": 10}))
    with patcher:
        assert AlexandriaSource().is_available() is expected
    if overrides.get("ALEXANDRIA_ENABLED") is False:
        session.get.assert_not_called()


def test_is_available_false_when_health_unreachable(config_values):
    patcher, _ = _get_session(side_effect=requests.ConnectionError("refused"))
    with patcher:
        assert AlexandriaSource().is_available() is False


def test_is_available_false_when_health_errors(config_values):
    patcher, _ = _get_session(_response(status=500))
    with patcher:
        assert AlexandriaSource().is_available() is False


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
    with patcher:
        releases = AlexandriaSource().search(_book(), _plan(isbn_candidates=["9780261102217"]))

    assert [r.source_id for r in releases] == [f"alexandria:{_RECORD_ID}"]
    assert calls == [
        {"q": "9780261102217", "limit": 25},
        {"q": "The Hobbit J. R. R. Tolkien", "limit": 25},
    ]
    assert session.get.call_count == 2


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


def test_search_omits_language_filter_for_multiple_languages(config_values):
    patcher, session = _get_session(_response([_hit()]))
    with patcher:
        AlexandriaSource().search(_book(), _plan(languages=["en", "de"]))
    assert "language" not in session.get.call_args.kwargs["params"]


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


def test_build_query_candidates_dedups_when_no_author():
    plan = _plan(title_variants=[ReleaseSearchVariant(title="Dune", author="")])
    assert _build_query_candidates(plan, _book()) == ["Dune"]


def test_build_query_candidates_falls_back_to_book_title():
    plan = _plan(title_variants=[])
    assert _build_query_candidates(plan, _book("Dune")) == ["Dune"]
