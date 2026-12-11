"""AA search results carry list and reported-issue counts, and sort by size and downloads.

The inline_info lookup that already supplies each result's download count also says how
many AA lists hold the file and how many file issues users reported, so both are kept on
the release for the release list. Sizes arrive as display text ("1.0MB"), so the release
also carries them in bytes for the Size sort.
"""

from unittest.mock import MagicMock

import pytest
import requests

from shelfmark.release_sources import BrowseRecord, serialize_column_config
from shelfmark.release_sources.direct_download import annas_archive as aa
from shelfmark.release_sources.direct_download.source import (
    DirectDownloadSource,
    _browse_record_to_release,
    _size_to_bytes,
)


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    aa._download_count_cache.clear()
    monkeypatch.setattr(aa.network, "get_aa_base_url", lambda: "https://annas-archive.gl")
    yield
    aa._download_count_cache.clear()


def _answer_inline_info(monkeypatch, payload: dict) -> list[str]:
    looked_up: list[str] = []

    def fake_request(_self, _method, url, *_args, **_kwargs):
        looked_up.append(url.rsplit("/", 1)[-1])
        return MagicMock(status_code=200, json=MagicMock(return_value=payload))

    monkeypatch.setattr(requests.Session, "request", fake_request)
    return looked_up


def _record(record_id: str = "aaa", size: str | None = None) -> BrowseRecord:
    return BrowseRecord(id=record_id, title=record_id, source="direct_download", size=size)


def test_list_and_issue_counts_reach_the_release(monkeypatch):
    _answer_inline_info(
        monkeypatch,
        {"downloads_total": 7561, "lists_count": 9, "reports_count": 1, "comments_count": 3},
    )

    record = _record()
    aa._enrich_search_results_with_downloads([record])
    release = _browse_record_to_release(record)

    assert record.info == {"Downloads": ["7561"], "Lists": ["9"], "Reports": ["1"]}
    assert release.extra["downloads"] == 7561
    assert release.extra["lists"] == 9
    assert release.extra["reports"] == 1


def test_counts_missing_from_the_answer_stay_unset(monkeypatch):
    _answer_inline_info(monkeypatch, {"downloads_total": 7, "lists_count": None})

    record = _record()
    aa._enrich_search_results_with_downloads([record])
    release = _browse_record_to_release(record)

    assert record.info == {"Downloads": ["7"]}
    assert release.extra["lists"] is None
    assert release.extra["reports"] is None


def test_list_and_issue_counts_come_from_the_cached_lookup(monkeypatch):
    looked_up = _answer_inline_info(
        monkeypatch, {"downloads_total": 7, "lists_count": 2, "reports_count": 0}
    )

    first, second = _record(), _record()
    aa._enrich_search_results_with_downloads([first])
    aa._enrich_search_results_with_downloads([second])

    assert looked_up == ["aaa"]
    assert second.info == {"Downloads": ["7"], "Lists": ["2"], "Reports": ["0"]}
    assert aa._fetch_download_count_inline("aaa") == 7


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ("1.0MB", 1024**2),
        ("0.5MB", 512 * 1024),
        ("523KB", 523 * 1024),
        ("1.2 GB", int(1.2 * 1024**3)),
        ("10,5 MB", int(10.5 * 1024**2)),
        ("", None),
        (None, None),
        ("unknown", None),
        ("NaN", None),
        ("inf MB", None),
        ("1e400 MB", None),
    ],
)
def test_size_is_parsed_to_bytes(size, expected):
    assert _size_to_bytes(size) == expected


def test_a_size_that_is_not_a_finite_number_keeps_the_release():
    release = _browse_record_to_release(_record(size="inf MB"))

    assert release.size == "inf MB"
    assert release.size_bytes is None


def test_release_carries_size_in_bytes():
    release = _browse_record_to_release(_record(size="2.3MB"))

    assert release.size == "2.3MB"
    assert release.size_bytes == int(2.3 * 1024**2)


def test_column_config_sorts_size_and_downloads_and_shows_list_issue_counts():
    data = serialize_column_config(DirectDownloadSource().get_column_config())
    columns = {column["key"]: column for column in data["columns"]}

    assert columns["size"]["sortable"] is True
    assert columns["size"]["sort_key"] == "size_bytes"
    assert columns["extra.downloads"]["sortable"] is True
    assert columns["extra.lists"]["render_type"] == "list_issue_counts"
    assert columns["extra.lists"]["sortable"] is False
    # One grid track for the title, then one per column
    assert len(data["grid_template"].split()) == len(data["columns"]) + 1
