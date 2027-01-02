"""Unit tests for the abook.link release source."""

from __future__ import annotations

import pytest

from shelfmark.core.search_plan import ReleaseSearchPlan, ReleaseSearchVariant
from shelfmark.metadata_providers import BookMetadata
from shelfmark.release_sources import ReleaseProtocol, SourceUnavailableError
from shelfmark.release_sources.abooklink import source as src
from shelfmark.release_sources.abooklink.api import AbookLinkApiError

SEARCH_ITEM = {
    "id": "99123",
    "subject": "Andy Weir - Project Hail Mary (2021)",
    "createdAt": "2026-12-01T15:04:05+00:00",
    "board": {"slug": "science-fiction-7", "name": "Science Fiction", "child": None},
    "url": "https://abook.link/d/99123-andy-weir-project-hail-mary",
    "book": {"author": "Andy Weir", "title": "Project Hail Mary", "year": "2021"},
}

DETAIL_RESPONSE = {
    "book": {
        "format": "SPLIT M4B",
        "narrator": "Ray Porter",
        "series": "Standalone",
        "seriesNumber": "#2.5",
        "publisher": "Audible Studios",
    },
    "details": {
        "format": "SPLIT M4B",
        "narrator": "Ray Porter",
        "sizeBytes": 925892608,
        "coverUrl": "https://i.imgur.com/P1reryN.jpg",
        "description": "A lone survivor on a desperate mission.",
        "duration": "16 hours",
    },
}


class FakeClient:
    """Stands in for AbookLinkClient; responses are set per test on the class."""

    search_responses: list = []
    detail_results: dict = {}
    detail_errors: dict = {}
    instances: list = []

    def __init__(self, api_key, *, cancel_flag=None):
        self.api_key = api_key
        self.cancel_flag = cancel_flag
        self.search_calls = []
        self.detail_calls = []
        self.detail_rate_limit_flags = []
        FakeClient.instances.append(self)

    def search_books(
        self,
        *,
        query=None,
        title=None,
        author=None,
        narrator=None,
        series=None,
        board=None,
        limit=None,
        before=None,
    ):
        params = {
            "query": query,
            "title": title,
            "author": author,
            "narrator": narrator,
            "series": series,
            "board": board,
            "limit": limit,
            "before": before,
        }
        self.search_calls.append({k: v for k, v in params.items() if v is not None})
        response = FakeClient.search_responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get_book(self, book_id, *, wait_for_rate_limit=True):
        self.detail_calls.append(book_id)
        self.detail_rate_limit_flags.append(wait_for_rate_limit)
        if book_id in FakeClient.detail_errors:
            raise FakeClient.detail_errors[book_id]
        return FakeClient.detail_results.get(book_id, {})


@pytest.fixture
def fake_client(monkeypatch):
    FakeClient.search_responses = []
    FakeClient.detail_results = {}
    FakeClient.detail_errors = {}
    FakeClient.instances = []
    monkeypatch.setattr(src, "AbookLinkClient", FakeClient)
    return FakeClient


@pytest.fixture
def abook_config(monkeypatch):
    values = {
        "ABOOKLINK_ENABLED": True,
        "ABOOKLINK_API_KEY": "abook_test_key",
        "ABOOKLINK_SEARCH_LIMIT": 20,
    }
    monkeypatch.setattr(
        src.config, "get", lambda key, default=None, **_kw: values.get(key, default)
    )
    return values


def _make_book(**kwargs) -> BookMetadata:
    defaults = {
        "provider": "hardcover",
        "provider_id": "1",
        "title": "Project Hail Mary",
        "authors": ["Andy Weir"],
    }
    defaults.update(kwargs)
    return BookMetadata(**defaults)


def _make_plan(book: BookMetadata) -> ReleaseSearchPlan:
    return ReleaseSearchPlan(
        languages=["en"],
        isbn_candidates=[],
        author=book.authors[0] if book.authors else "",
        title_variants=[
            ReleaseSearchVariant(title=book.title, author=book.authors[0] if book.authors else "")
        ],
        grouped_title_variants=[],
    )


class TestIsAvailable:
    def test_available_when_enabled_and_key_set(self, abook_config):
        assert src.AbookLinkSource().is_available() is True

    def test_unavailable_when_disabled(self, abook_config):
        abook_config["ABOOKLINK_ENABLED"] = False
        assert src.AbookLinkSource().is_available() is False

    def test_unavailable_without_key(self, abook_config):
        abook_config["ABOOKLINK_API_KEY"] = ""
        assert src.AbookLinkSource().is_available() is False

    def test_search_limit_accepts_whole_number_floats(self, abook_config):
        abook_config["ABOOKLINK_SEARCH_LIMIT"] = 50.0
        assert src._search_limit() == 50
        abook_config["ABOOKLINK_SEARCH_LIMIT"] = "50.0"
        assert src._search_limit() == 50
        abook_config["ABOOKLINK_SEARCH_LIMIT"] = 50.5
        assert src._search_limit() == src.DEFAULT_LIMIT


class TestSearch:
    def test_ebook_search_returns_nothing(self, abook_config, fake_client):
        book = _make_book()
        assert src.AbookLinkSource().search(book, _make_plan(book), content_type="ebook") == []
        assert fake_client.instances == []

    def test_missing_api_key_returns_nothing(self, abook_config, fake_client):
        abook_config["ABOOKLINK_API_KEY"] = "  "
        book = _make_book()
        assert src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook") == []
        assert fake_client.instances == []

    def test_disabled_source_returns_nothing(self, abook_config, fake_client):
        abook_config["ABOOKLINK_ENABLED"] = False
        book = _make_book()
        assert src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook") == []
        assert fake_client.instances == []

    def test_maps_release_with_details(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        fake_client.detail_results = {"99123": DETAIL_RESPONSE}
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 1
        release = releases[0]
        assert release.source == "abooklink"
        assert release.source_id == "99123"
        assert release.title == "Andy Weir - Project Hail Mary (2021)"
        assert release.format == "m4b"
        assert release.size == "883.0 MB"
        assert release.size_bytes == 925892608
        assert release.protocol == ReleaseProtocol.NZB
        assert release.indexer == "abook.link"
        assert release.content_type == "audiobook"
        assert release.info_url == SEARCH_ITEM["url"]
        assert release.extra["author"] == "Andy Weir"
        assert release.extra["year"] == "2021"
        assert release.extra["narrator"] == "Ray Porter"
        assert release.extra["publisher"] == "Audible Studios"
        assert release.extra["series_name"] == "Standalone"
        assert release.extra["series_position"] == 2.5
        assert release.extra["board"] == "Science Fiction"
        assert release.extra["posted_date"] == "2026-12-01"
        assert release.extra["preview"] == "https://i.imgur.com/P1reryN.jpg"
        assert "desperate mission" in release.extra["description"]

        client = fake_client.instances[0]
        assert client.api_key == "abook_test_key"
        assert client.search_calls[0]["title"] == "Project Hail Mary"
        assert client.search_calls[0]["author"] == "Andy Weir"
        assert client.detail_calls == ["99123"]

    def test_item_without_details_still_maps(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 1
        assert releases[0].format is None
        assert releases[0].size is None
        assert releases[0].extra["narrator"] is None

    def test_search_payload_details_survive_detail_lookup_failure(self, abook_config, fake_client):
        search_row = {**SEARCH_ITEM, "details": DETAIL_RESPONSE["details"]}
        fake_client.search_responses = [{"items": [search_row]}]
        fake_client.detail_errors = {"99123": AbookLinkApiError("backend down", status=500)}
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 1
        assert releases[0].format == "m4b"
        assert releases[0].size_bytes == 925892608
        assert releases[0].extra["narrator"] == "Ray Porter"
        assert releases[0].extra["preview"] == DETAIL_RESPONSE["details"]["coverUrl"]

    def test_falls_back_to_next_query_when_first_finds_nothing(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": []}, {"items": [SEARCH_ITEM]}]
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 1
        calls = fake_client.instances[0].search_calls
        assert "author" in calls[0]
        assert "author" not in calls[1]

    def test_auth_failure_raises_source_unavailable(self, abook_config, fake_client):
        fake_client.search_responses = [
            AbookLinkApiError("Invalid key", status=401, code="invalid_key")
        ]
        book = _make_book()
        with pytest.raises(SourceUnavailableError, match="abook.link rejected the API key"):
            src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

    def test_other_api_errors_raise_source_unavailable(self, abook_config, fake_client):
        fake_client.search_responses = [AbookLinkApiError("backend down", status=500)]
        book = _make_book()
        with pytest.raises(SourceUnavailableError, match="backend down"):
            src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

    def test_empty_catalogue_result_is_not_an_error(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": []}, {"items": []}]
        book = _make_book()
        assert src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook") == []

    def test_rows_without_id_are_dropped_before_detail_lookup(self, abook_config, fake_client):
        fake_client.search_responses = [
            {"items": [{"subject": "no id"}, {"id": None, "subject": "null id"}, SEARCH_ITEM]}
        ]
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 1
        assert releases[0].source_id == "99123"
        assert fake_client.instances[0].detail_calls == ["99123"]

    def test_nonfinite_metadata_values_are_ignored(self, abook_config, fake_client):
        assert src._coerce_size_bytes("inf") is None
        assert src._coerce_size_bytes("Infinity") is None
        assert src._coerce_size_bytes("nan") is None
        assert src._parse_position("inf") is None
        assert src._parse_position("nan") is None

        detail = {
            "book": {},
            "details": {"format": "M4B", "sizeBytes": "Infinity", "narrator": "Ray Porter"},
        }
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        fake_client.detail_results = {"99123": detail}
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 1
        assert releases[0].size is None
        assert releases[0].size_bytes is None

    def test_deadline_cancellation_during_search_raises_source_unavailable(
        self, abook_config, fake_client
    ):
        fake_client.search_responses = [AbookLinkApiError("Cancelled", code="cancelled")]
        book = _make_book()
        with pytest.raises(SourceUnavailableError, match="ran out of time"):
            src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

    def test_deadline_cancellation_during_detail_lookup_raises_source_unavailable(
        self, abook_config, fake_client
    ):
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        fake_client.detail_errors = {
            "99123": AbookLinkApiError("Cancelled", code="cancelled"),
        }
        book = _make_book()
        with pytest.raises(SourceUnavailableError, match="ran out of time"):
            src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

    def test_search_deadline_cancel_event_is_handed_to_the_client(self, abook_config, fake_client):
        from shelfmark.core import search_deadline

        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        book = _make_book()
        with search_deadline.search_deadline(30):
            src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")
        cancel_flag = fake_client.instances[0].cancel_flag
        assert cancel_flag is not None
        assert cancel_flag.is_set() is False

    def test_manual_query_uses_the_supported_keyword(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        book = _make_book()
        plan = ReleaseSearchPlan(
            languages=["en"],
            isbn_candidates=[],
            author="Andy Weir",
            title_variants=[],
            grouped_title_variants=[],
            manual_query="hail mary",
        )

        releases = src.AbookLinkSource().search(book, plan, content_type="audiobook")

        assert len(releases) == 1
        first_call = fake_client.instances[0].search_calls[0]
        assert first_call.get("query") == "hail mary"
        assert "q" not in first_call

    def test_long_manual_query_is_trimmed_to_api_limit(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        book = _make_book()
        plan = ReleaseSearchPlan(
            languages=["en"],
            isbn_candidates=[],
            author="Andy Weir",
            title_variants=[],
            grouped_title_variants=[],
            manual_query="Project Hail Mary " + "long narrator name " * 12,
        )

        releases = src.AbookLinkSource().search(book, plan, content_type="audiobook")

        assert len(releases) == 1
        query = fake_client.instances[0].search_calls[0]["query"]
        assert len(query) <= src.SEARCH_TEXT_MAX_LEN
        assert query == "Project Hail Mary " + "long narrator name " * 5 + "long"

    def test_long_author_is_trimmed_to_api_limit(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        book = _make_book(authors=["Bram Stoker, " + "Long Narrator, " * 12])

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 1
        first_call = fake_client.instances[0].search_calls[0]
        assert len(first_call["author"]) <= src.SEARCH_TEXT_MAX_LEN
        assert first_call["author"].startswith("Bram Stoker,")

    def test_outside_a_deadline_no_cancel_flag_is_passed(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        book = _make_book()
        src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")
        assert fake_client.instances[0].cancel_flag is None

    def test_detail_lookup_does_not_wait_for_rate_limit(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": [SEARCH_ITEM]}]
        fake_client.detail_results["99123"] = DETAIL_RESPONSE
        book = _make_book()
        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")
        assert len(releases) == 1
        assert fake_client.instances[0].detail_rate_limit_flags == [False]

    def test_detail_lookup_stops_on_rate_limit(self, abook_config, fake_client):
        items = []
        for item_id in ("1", "2", "3"):
            items.append({**SEARCH_ITEM, "id": item_id})
        fake_client.search_responses = [{"items": items}]
        fake_client.detail_errors = {
            "1": AbookLinkApiError("rate limited", status=429, code="rate_limited")
        }
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 3
        assert fake_client.instances[0].detail_calls == ["1"]

    def test_duplicate_ids_are_dropped(self, abook_config, fake_client):
        fake_client.search_responses = [{"items": [SEARCH_ITEM, dict(SEARCH_ITEM)]}]
        book = _make_book()
        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")
        assert len(releases) == 1
        # Duplicate rows never spend a second detail lookup.
        assert fake_client.instances[0].detail_calls == ["99123"]

    def test_detail_lookup_budget_counts_failed_attempts(self, abook_config, fake_client):
        items = [{**SEARCH_ITEM, "id": str(i)} for i in range(1, 16)]
        fake_client.search_responses = [{"items": items}]
        for item in items:
            fake_client.detail_errors[item["id"]] = AbookLinkApiError("boom", status=500)
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 15
        assert releases[0].format is None
        assert len(fake_client.instances[0].detail_calls) == src.DETAIL_LOOKUP_LIMIT

    def test_detail_lookups_stop_at_the_cap(self, abook_config, fake_client):
        items = [{**SEARCH_ITEM, "id": str(i)} for i in range(1, 16)]
        fake_client.search_responses = [{"items": items}]
        for item in items:
            fake_client.detail_results[item["id"]] = DETAIL_RESPONSE
        book = _make_book()

        releases = src.AbookLinkSource().search(book, _make_plan(book), content_type="audiobook")

        assert len(releases) == 15
        calls = fake_client.instances[0].detail_calls
        assert len(calls) == src.DETAIL_LOOKUP_LIMIT == 12
        # The 12 enriched rows carry details, the rest keep their search fields only.
        assert releases[0].format == "m4b"
        assert releases[12].format is None


class TestColumnConfig:
    def test_columns(self):
        config = src.AbookLinkSource().get_column_config()
        assert [column.key for column in config.columns] == [
            "format",
            "size",
            "extra.board",
            "extra.posted_date",
        ]
        assert config.leading_cell is not None
        assert config.leading_cell.key == "extra.preview"
        assert config.supported_filters == ["format"]


class TestHelpers:
    def test_format_extraction(self):
        assert src._extract_format("SPLIT M4B") == "m4b"
        assert src._extract_format("mp3 Rip") == "mp3"
        assert src._extract_format(None) is None

    def test_board_name_handles_child_and_string(self):
        assert src._board_name({"board": {"name": "Parent", "child": {"name": "Child"}}}) == "Child"
        assert src._board_name({"board": {"name": "Parent", "child": None}}) == "Parent"
        assert src._board_name({"board": "Plain"}) == "Plain"
        assert src._board_name({}) is None

    def test_human_size(self):
        assert src._human_size(925892608) == "883.0 MB"
        assert src._human_size(0) is None
        assert src._human_size("nope") is None

    def test_series_position(self):
        assert src._parse_position("#2.5") == 2.5
        assert src._parse_position(None) is None
        assert src._parse_position("abc") is None
