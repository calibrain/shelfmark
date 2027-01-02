"""Tests for the series-gap report: grouping, Hardcover lookup, statuses and requests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from shelfmark.core import library_index, series_gap
from shelfmark.core.cache import get_metadata_cache
from shelfmark.core.library_providers import LibraryEntry
from shelfmark.core.text_match import tokens
from shelfmark.core.user_db import UserDB
from shelfmark.metadata_providers import BookMetadata

pytestmark = pytest.mark.usefixtures("fake_app_config")

DCC = "Dungeon Crawler Carl"
AUTHOR = "Matt Dinniman"


def _entry(
    title: str,
    author: str = AUTHOR,
    series: str | None = DCC,
    index: float | None = None,
    external_ids: frozenset[tuple[str, str]] = frozenset(),
    isbns: frozenset[str] = frozenset(),
    asins: frozenset[str] = frozenset(),
    *,
    include_title: bool = True,
) -> LibraryEntry:
    title_tok = set(tokens(title))
    context = set(tokens(author)) | set(tokens(series))
    return LibraryEntry(
        frozenset(title_tok | context),
        isbns,
        asins,
        external_ids,
        frozenset(title_tok),
        frozenset(context),
        title=title if include_title else "",
        series_name=series,
        series_index=index,
        author=author,
    )


def _volume(
    provider_id: int,
    title: str,
    position: object,
    *,
    author: str = AUTHOR,
    series: str = DCC,
    year: int | None = 2020,
) -> BookMetadata:
    return BookMetadata(
        provider="hardcover",
        provider_id=str(provider_id),
        title=title,
        authors=[author],
        search_title=title,
        search_author=author,
        series_id="77",
        series_name=series,
        series_position=position,  # type: ignore[arg-type]  - raw API value, as the provider sets it
        publish_year=year,
    )


# Hardcover's listing of the series: a novella at 2.5 between the numbered volumes.
VOLUMES = [
    _volume(1, "Dungeon Crawler Carl", 1),
    _volume(2, "Carl's Doomsday Scenario", 2),
    _volume(25, "Backstage at the Pinnacle", "2.5"),
    _volume(3, "The Dungeon Anarchist's Cookbook", 3),
]


class _Hardcover:
    """Stub of the two provider methods the report uses, counting what it is asked."""

    def __init__(
        self,
        hits: dict[str, list[dict[str, Any]]] | None = None,
        volumes: dict[int, list[BookMetadata]] | None = None,
    ) -> None:
        self.hits = hits if hits is not None else {DCC: [{"id": 77, "name": DCC}]}
        self.volumes = volumes if volumes is not None else {77: VOLUMES}
        self.searches: list[str] = []
        self.fetches: list[int] = []

    def _search_field_hits(self, *, query: str, query_type: str, **_kwargs: Any) -> list[dict]:
        assert query_type == "Series"
        self.searches.append(query)
        return [{"document": document} for document in self.hits.get(query, [])]

    def _fetch_series_books_by_id(
        self, series_id: int, page: int, limit: int, **_kwargs: Any
    ) -> SimpleNamespace:
        assert (page, limit) == (1, series_gap._MAX_VOLUMES)
        self.fetches.append(series_id)
        return SimpleNamespace(books=list(self.volumes.get(series_id, [])), has_more=False)


class _Library:
    def __init__(self, name: str, content_type: str, entries: list[LibraryEntry]) -> None:
        self.name = name
        self.display_name = name.title()
        self.content_types = frozenset({content_type})
        self.entries = entries

    def is_enabled(self) -> bool:
        return True

    def describe(self) -> str:
        return self.display_name

    def fingerprint(self) -> None:
        return None

    def fetch_entries(self) -> list[LibraryEntry]:
        return list(self.entries)


@pytest.fixture(autouse=True)
def _fresh_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(library_index, "_cache", {})
    get_metadata_cache().clear()


@pytest.fixture
def libraries(monkeypatch: pytest.MonkeyPatch) -> list[_Library]:
    registered: list[_Library] = []
    monkeypatch.setattr(library_index, "all_providers", lambda overrides=None: list(registered))
    return registered


@pytest.fixture
def user_db(tmp_path) -> UserDB:
    db = UserDB(str(tmp_path / "users.db"))
    db.initialize()
    db.create_user(username="admin", role="admin")
    return db


def _request(user_db: UserDB, title: str, provider_id: str, content_type: str, **extra: Any) -> int:
    row = user_db.create_request(
        user_id=1,
        content_type=content_type,
        request_level="book",
        policy_mode="request_book",
        book_data={
            "title": title,
            "author": AUTHOR,
            "provider": extra.pop("provider", "hardcover"),
            "provider_id": provider_id,
            "content_type": content_type,
        },
    )
    return int(row["id"])


def _statuses(report: dict[str, Any], content_type: str) -> dict[float, str | None]:
    (row,) = report["series"]
    return {volume["position"]: volume["statuses"][content_type] for volume in row["volumes"]}


class TestLibrarySeries:
    def test_groups_the_formats_by_name_and_keeps_each_ones_positions(self) -> None:
        entries = {
            "ebook": [_entry("Dungeon Crawler Carl", index=1), _entry("Carl's", index=2)],
            "audiobook": [_entry("Dungeon Crawler Carl", series="The DCC Series", index=1)],
        }
        # "The DCC Series" is not the same words, so it is its own series; the ebook
        # series' packaging word is dropped.
        entries["audiobook"].append(_entry("Carl's", series="Dungeon Crawler Carl Series"))

        series = series_gap.library_series(entries)

        # Sorted by the name the library shows, not the grouping key.
        assert [(s.key, s.name, s.author) for s in series] == [
            ("dungeon crawler carl", DCC, AUTHOR),
            ("dcc", "The DCC Series", AUTHOR),
        ]
        assert series[0].positions == {"ebook": {1.0, 2.0}, "audiobook": set()}
        assert series[1].positions == {"audiobook": {1.0}}

    def test_two_authors_sharing_a_series_name_stay_apart(self) -> None:
        entries = {
            "ebook": [
                _entry("Book One", author="Frank Herbert", series="Legacy", index=1),
                _entry("Book Two", author="Frank Herbert", series="Legacy", index=2),
                _entry("Other One", author="Andy Weir", series="Legacy", index=7),
            ],
            # The audiobook side names the same author the other way round.
            "audiobook": [_entry("Book One", author="Herbert, Frank", series="Legacy", index=1)],
        }

        series = series_gap.library_series(entries)

        assert [(s.author, s.positions) for s in series] == [
            ("Frank Herbert", {"ebook": {1.0, 2.0}, "audiobook": {1.0}}),
            ("Andy Weir", {"ebook": {7.0}}),
        ]
        assert len({s.key for s in series}) == 2

    def test_an_entry_without_a_series_is_not_a_series(self) -> None:
        assert series_gap.library_series({"ebook": [_entry("Lone Book", series=None)]}) == []

    @pytest.mark.parametrize(
        ("name", "key"),
        [
            ("The Expanse", "expanse"),
            ("Dune Series", "dune"),
            ("A Song of Ice and Fire", "song of ice and fire"),
        ],
    )
    def test_series_key_drops_packaging_words(self, name: str, key: str) -> None:
        assert series_gap.series_key(name) == key


class TestBuildReport:
    def test_marks_each_volume_owned_requested_or_missing_per_format(
        self, libraries, user_db, monkeypatch
    ) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry("Dungeon Crawler Carl", index=1),
                    _entry("Carl's Doomsday Scenario", index=2),
                ],
            )
        )
        libraries.append(_Library("abs", "audiobook", [_entry("Dungeon Crawler Carl", index=1)]))
        # Any status counts as requested: this one was rejected.
        request_id = _request(user_db, "The Dungeon Anarchist's Cookbook", "3", "ebook")
        user_db.update_request(request_id, status="rejected")
        hardcover = _Hardcover()

        report = series_gap.build_report(user_db, hardcover)

        assert report["formats"] == ["ebook", "audiobook"]
        assert report["pending"] == 0
        (row,) = report["series"]
        assert (row["status"], row["name"], row["author"]) == ("ok", DCC, AUTHOR)
        assert row["hardcover"] == {"id": 77, "name": DCC, "author": AUTHOR}
        assert _statuses(report, "ebook") == {
            1.0: "owned",
            2.0: "owned",
            2.5: "missing",
            3.0: "requested",
        }
        assert _statuses(report, "audiobook") == {
            1.0: "owned",
            2.0: "missing",
            2.5: "missing",
            3.0: "missing",
        }
        assert row["formats"] == {
            "ebook": {"collected": True, "owned": 2, "requested": 1, "missing": 1},
            "audiobook": {"collected": True, "owned": 1, "requested": 0, "missing": 3},
        }
        assert [v["title"] for v in row["volumes"]][2] == "Backstage at the Pinnacle"
        assert row["volumes"][0]["provider_id"] == "1"

    def test_a_volume_held_at_its_position_under_another_title_is_owned(
        self, libraries, user_db
    ) -> None:
        # The library calls volume 3 "Book Three"; no title match, but the series is
        # filed at position 3, which is the same book.
        libraries.append(_Library("calibre", "ebook", [_entry("Book Three", index=3)]))

        report = series_gap.build_report(user_db, _Hardcover())

        assert _statuses(report, "ebook")[3.0] == "owned"
        assert _statuses(report, "ebook")[1.0] == "missing"

    def test_an_omnibus_holding_the_volume_is_a_collection(self, libraries, user_db) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                # Filed in the series without a position, so the matcher decides.
                [_entry("Dungeon Crawler Carl Omnibus Books 1-3")],
            )
        )

        report = series_gap.build_report(user_db, _Hardcover())

        assert _statuses(report, "ebook")[1.0] == "collection"
        # Counted with owned: the reader has it, so it is not a gap.
        assert report["series"][0]["formats"]["ebook"]["owned"] == 1

    def test_a_request_from_another_provider_for_the_same_book_counts(
        self, libraries, user_db
    ) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        _request(user_db, "Carl's Doomsday Scenario", "OL123W", "ebook", provider="openlibrary")

        report = series_gap.build_report(user_db, _Hardcover())

        assert _statuses(report, "ebook")[2.0] == "requested"

    def test_another_providers_request_with_the_same_id_is_not_this_volume(
        self, libraries, user_db
    ) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        # Providers number their books independently: "2" over there is not Hardcover's "2".
        _request(user_db, "An Unrelated Novel", "2", "ebook", provider="openlibrary")

        report = series_gap.build_report(user_db, _Hardcover())

        assert _statuses(report, "ebook")[2.0] == "missing"

    def test_a_format_the_library_does_not_collect_can_still_be_requested(
        self, libraries, user_db
    ) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        libraries.append(_Library("abs", "audiobook", [_entry("Other Book", series="Other")]))

        report = series_gap.build_report(
            user_db, _Hardcover(hits={DCC: [{"id": 77, "name": DCC}], "Other": []})
        )

        dcc = next(row for row in report["series"] if row["name"] == DCC)
        assert dcc["formats"]["audiobook"] == {
            "collected": False,
            "owned": 0,
            "requested": 0,
            "missing": 4,
        }
        # Nothing held, so every volume is missing and can be picked one by one.
        assert {v["statuses"]["audiobook"] for v in dcc["volumes"]} == {"missing"}
        other = next(row for row in report["series"] if row["name"] == "Other")
        assert (other["status"], other["message"]) == ("unresolved", "Not found on Hardcover")
        assert other["volumes"] == []

    def test_hardcover_is_asked_once_a_day_not_once_a_build(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        hardcover = _Hardcover()

        series_gap.build_report(user_db, hardcover)
        series_gap.build_report(user_db, hardcover)

        assert (hardcover.searches, hardcover.fetches) == ([DCC], [77])

        series_gap.clear_cache()
        series_gap.build_report(user_db, hardcover)

        assert (hardcover.searches, hardcover.fetches) == ([DCC, DCC], [77, 77])

    def test_series_past_the_time_budget_come_back_pending(self, libraries, user_db) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [_entry("Dungeon Crawler Carl", index=1), _entry("Other Book", series="Other")],
            )
        )
        hardcover = _Hardcover(
            hits={DCC: [{"id": 77, "name": DCC}], "Other": [{"id": 9, "name": "Other"}]}
        )
        hardcover.volumes[9] = [_volume(90, "Other Book", 1, series="Other")]
        ticks = iter([0.0, 0.0, 5.0])  # start, first series (in budget), second (over)

        report = series_gap.build_report(
            user_db, hardcover, budget_seconds=1.0, clock=lambda: next(ticks)
        )

        assert report["pending"] == 1
        assert [(row["name"], row["status"]) for row in report["series"]] == [
            (DCC, "ok"),
            ("Other", "pending"),
        ]
        assert hardcover.searches == [DCC]

        # The next build picks up where this one stopped; the first series is cached.
        report = series_gap.build_report(user_db, hardcover)

        assert report["pending"] == 0
        assert hardcover.searches == [DCC, "Other"]

    def test_a_series_credited_to_another_author_is_not_taken(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Legacy", series="Legacy")]))
        hits = {
            "Legacy": [
                {"id": 1, "name": "Legacy", "author_name": "Someone Else"},
                {"id": 2, "name": "Legacy", "author": {"name": "Matt Dinniman"}},
            ]
        }
        hardcover = _Hardcover(hits=hits, volumes={2: [_volume(5, "Legacy", 1, series="Legacy")]})

        report = series_gap.build_report(user_db, hardcover)

        assert report["series"][0]["hardcover"]["id"] == 2
        assert hardcover.fetches == [2]

    def test_a_listing_by_another_author_is_rejected_and_remembered(
        self, libraries, user_db
    ) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Legacy", series="Legacy")]))
        hardcover = _Hardcover(
            hits={"Legacy": [{"id": 1, "name": "Legacy"}]},
            volumes={1: [_volume(5, "Legacy", 1, author="Someone Else", series="Legacy")]},
        )

        report = series_gap.build_report(user_db, hardcover)
        (row,) = report["series"]
        assert row["status"] == "unresolved"
        assert row["message"] == "Hardcover's 'Legacy' is by Someone Else, not Matt Dinniman"

        series_gap.build_report(user_db, hardcover)
        assert hardcover.searches == ["Legacy"]  # the refusal is cached too

    def test_a_series_name_holding_the_librarys_words_is_taken_when_nothing_exact(
        self, libraries, user_db
    ) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        hardcover = _Hardcover(hits={DCC: [{"id": 77, "name": "Dungeon Crawler Carl (DCC)"}]})

        report = series_gap.build_report(user_db, hardcover)

        assert report["series"][0]["hardcover"]["name"] == "Dungeon Crawler Carl (DCC)"

    def test_a_duplicate_listing_with_the_wrong_volumes_is_passed_over(
        self, libraries, user_db
    ) -> None:
        # Hardcover has two "Alex Cross" series credited to Patterson; the first holds one
        # book by someone else.
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [_entry("Alex Cross", series="Alex Cross", author="James Patterson")],
            )
        )
        hardcover = _Hardcover(
            hits={
                "Alex Cross": [
                    {
                        "id": 1,
                        "name": "Alex Cross",
                        "author_name": "James Patterson",
                        "primary_books_count": 1,
                    },
                    {
                        "id": 2,
                        "name": "Alex Cross",
                        "author_name": "James Patterson",
                        "primary_books_count": 30,
                    },
                ]
            },
            volumes={
                1: [_volume(5, "A Report", 1, author="3M Company", series="Alex Cross")],
                2: [
                    _volume(
                        6, "Along Came a Spider", 1, author="James Patterson", series="Alex Cross"
                    )
                ],
            },
        )

        report = series_gap.build_report(user_db, hardcover)

        assert report["series"][0]["hardcover"]["id"] == 2
        assert hardcover.fetches == [2]  # the bigger listing is tried first

    def test_a_series_with_no_books_is_passed_over_for_the_real_one(
        self, libraries, user_db
    ) -> None:
        libraries.append(
            _Library(
                "calibre", "ebook", [_entry("Hitchhiker's Guide", series="Hitchhiker's Guide")]
            )
        )
        hardcover = _Hardcover(
            hits={
                "Hitchhiker's Guide": [
                    {"id": 1, "name": "Hitchhiker\u2019s Guide"},
                    {"id": 2, "name": "The Hitchhiker's Guide", "primary_books_count": 6},
                ]
            },
            volumes={
                2: [
                    _volume(
                        7,
                        "The Hitchhiker's Guide to the Galaxy",
                        1,
                        series="The Hitchhiker's Guide",
                    )
                ]
            },
        )

        report = series_gap.build_report(user_db, hardcover)

        assert report["series"][0]["hardcover"]["id"] == 2

    def test_a_narrator_in_brackets_does_not_stop_the_match(self, libraries, user_db) -> None:
        name = "The Vampire Chronicles (Frank Muller)"
        libraries.append(_Library("calibre", "ebook", [_entry(name, series=name)]))
        hardcover = _Hardcover(
            hits={name: [{"id": 5, "name": "The Vampire Chronicles"}]},
            volumes={5: [_volume(8, "Interview", 1, series="The Vampire Chronicles")]},
        )

        report = series_gap.build_report(user_db, hardcover)

        assert report["series"][0]["hardcover"]["id"] == 5

    def test_an_empty_hardcover_answer_is_reported_and_not_cached(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        hardcover = _Hardcover(volumes={})

        report = series_gap.build_report(user_db, hardcover)
        (row,) = report["series"]
        assert row["status"] == "unresolved"
        assert "no released volumes" in row["message"]

        series_gap.build_report(user_db, hardcover)
        assert hardcover.fetches == [77, 77]

    def test_a_lookup_that_raises_fails_only_that_series(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        hardcover = _Hardcover()

        def _boom(**_kwargs):
            raise RuntimeError("Hardcover API request timed out")

        hardcover._search_field_hits = _boom  # type: ignore[method-assign]

        report = series_gap.build_report(user_db, hardcover)

        (row,) = report["series"]
        assert row["status"] == "unresolved"
        assert row["message"] == "Hardcover lookup failed"
        assert "timed out" not in str(report)

    def test_no_enabled_library_means_an_empty_report(self, libraries, user_db) -> None:
        report = series_gap.build_report(user_db, _Hardcover())

        assert (report["formats"], report["series"], report["pending"]) == ([], [], 0)

    def test_an_unreadable_library_stops_the_build(self, libraries, user_db) -> None:
        broken = _Library("calibre", "ebook", [])
        broken.fetch_entries = lambda: (_ for _ in ()).throw(OSError("no such file"))  # type: ignore[method-assign]
        libraries.append(broken)

        with pytest.raises(library_index.LibraryUnavailableError):
            series_gap.build_report(user_db, _Hardcover())


class TestRequestVolumes:
    def _items(self, *provider_ids: str, content_type: str = "ebook") -> list[dict[str, Any]]:
        return [
            {"series_id": 77, "provider_id": pid, "content_type": content_type}
            for pid in provider_ids
        ]

    def test_creates_a_hardcover_request_per_chosen_volume(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))

        result = series_gap.request_volumes(user_db, _Hardcover(), self._items("25", "3"))

        assert (result["created"], result["skipped"], result["errors"]) == (2, 0, 0)
        assert [(item["result"], item["title"]) for item in result["items"]] == [
            ("created", "Backstage at the Pinnacle"),
            ("created", "The Dungeon Anarchist's Cookbook"),
        ]
        rows = user_db.list_requests(status="pending")
        assert len(rows) == 2
        row = next(r for r in rows if r["book_data"]["provider_id"] == "25")
        assert row["user_id"] == 1  # the admin, as synced requests are
        assert row["content_type"] == "ebook"
        assert row["request_level"] == "book"
        assert row["book_data"]["provider"] == "hardcover"
        assert row["book_data"]["title"] == "Backstage at the Pinnacle"
        assert row["book_data"]["author"] == AUTHOR
        assert row["book_data"]["year"] == 2020
        assert row["note"] == "Series gap: Dungeon Crawler Carl #2.5"
        assert result["items"][0]["request_id"] == row["id"]

    def test_a_refused_request_does_not_echo_the_exception_text(
        self, libraries, user_db, monkeypatch
    ) -> None:
        from shelfmark.core import requests_service

        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))

        def _refuse(*_args: Any, **_kwargs: Any) -> None:
            raise requests_service.RequestServiceError(
                "cannot write /srv/secret/path", status_code=400, code="invalid"
            )

        monkeypatch.setattr(requests_service, "create_request", _refuse)

        result = series_gap.request_volumes(user_db, _Hardcover(), self._items("25"))

        assert result["errors"] == 1
        assert result["items"][0]["message"] == "The request could not be created"
        assert "secret" not in str(result)

    def test_owned_and_requested_volumes_are_skipped(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        _request(user_db, "Carl's Doomsday Scenario", "2", "ebook")

        result = series_gap.request_volumes(user_db, _Hardcover(), self._items("1", "2", "3"))

        assert (result["created"], result["skipped"], result["errors"]) == (1, 2, 0)
        assert [item["result"] for item in result["items"]] == ["owned", "requested", "created"]

    def test_the_same_volume_chosen_twice_is_requested_once(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))

        result = series_gap.request_volumes(user_db, _Hardcover(), self._items("3", "3"))

        assert [item["result"] for item in result["items"]] == ["created", "requested"]
        assert len(user_db.list_requests()) == 1

    def test_each_format_is_its_own_request(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry("Dungeon Crawler Carl", index=1)]))
        libraries.append(_Library("abs", "audiobook", [_entry("Dungeon Crawler Carl", index=1)]))
        items = self._items("3") + self._items("3", content_type="audiobook")

        result = series_gap.request_volumes(user_db, _Hardcover(), items)

        assert result["created"] == 2
        assert sorted(r["content_type"] for r in user_db.list_requests()) == ["audiobook", "ebook"]

    def test_a_format_without_a_library_can_still_be_requested(self, libraries, user_db) -> None:
        result = series_gap.request_volumes(
            user_db, _Hardcover(), self._items("3", content_type="audiobook")
        )

        assert result["created"] == 1

    def test_a_volume_hardcover_does_not_list_is_an_error(self, libraries, user_db) -> None:
        result = series_gap.request_volumes(user_db, _Hardcover(), self._items("999"))

        assert (result["created"], result["errors"]) == (0, 1)
        assert result["items"][0]["result"] == "unknown_volume"

    @pytest.mark.parametrize(
        "items",
        [
            None,
            [],
            ["x"],
            [{"series_id": 0, "provider_id": "3", "content_type": "ebook"}],
            [{"series_id": 77, "provider_id": "", "content_type": "ebook"}],
            [{"series_id": 77, "provider_id": "3", "content_type": "paperback"}],
        ],
    )
    def test_a_malformed_payload_is_refused_before_anything_is_requested(
        self, libraries, user_db, items
    ) -> None:
        hardcover = _Hardcover()

        with pytest.raises(series_gap.SeriesGapError) as info:
            series_gap.request_volumes(user_db, hardcover, items)

        assert info.value.status_code == 400
        assert hardcover.fetches == []
        assert user_db.list_requests() == []

    def test_too_many_items_are_refused(self, libraries, user_db) -> None:
        items = self._items(*(str(n) for n in range(series_gap.MAX_REQUEST_ITEMS + 1)))

        with pytest.raises(series_gap.SeriesGapError, match="At most"):
            series_gap.request_volumes(user_db, _Hardcover(), items)

    def test_without_an_admin_there_is_no_one_to_own_the_requests(
        self, libraries, tmp_path
    ) -> None:
        db = UserDB(str(tmp_path / "noadmin.db"))
        db.initialize()

        with pytest.raises(series_gap.SeriesGapError) as info:
            series_gap.request_volumes(db, _Hardcover(), self._items("3"))

        assert info.value.status_code == 503


class TestCompilationMatching:
    """Owned boxed sets and omnibuses matched via Hardcover compilation metadata (#1998)."""

    FIRST_LAW = "First Law World"
    ABERCROMBIE = "Joe Abercrombie"

    def _first_law_volumes(self) -> list[BookMetadata]:
        return [
            _volume(101, "The Blade Itself", 1, author=self.ABERCROMBIE, series=self.FIRST_LAW),
            _volume(
                102, "Before They Are Hanged", 2, author=self.ABERCROMBIE, series=self.FIRST_LAW
            ),
            _volume(
                103, "Last Argument of Kings", 3, author=self.ABERCROMBIE, series=self.FIRST_LAW
            ),
            _volume(104, "Best Served Cold", 4, author=self.ABERCROMBIE, series=self.FIRST_LAW),
        ]

    def _first_law_hardcover(
        self,
        *,
        details: str | None = "1-3",
        comp_title: str = "The First Law Trilogy",
        volumes: list[BookMetadata] | None = None,
    ) -> Any:
        comp_book = _volume(470675, comp_title, 1, author=self.ABERCROMBIE, series=self.FIRST_LAW)
        hardcover = _Hardcover(
            hits={self.FIRST_LAW: [{"id": 500, "name": self.FIRST_LAW}]},
            volumes={500: volumes if volumes is not None else self._first_law_volumes()},
        )
        hardcover.compilation_fetches = []  # type: ignore[attr-defined]

        def _fetch_compilations(series_id: int) -> list[dict[str, Any]]:
            hardcover.compilation_fetches.append(series_id)  # type: ignore[attr-defined]
            if series_id != 500:
                return []
            return [{"book": comp_book, "details": details, "position": 1.0}]

        hardcover._fetch_series_compilations_by_id = _fetch_compilations  # type: ignore[attr-defined]
        return hardcover

    def test_omnibus_with_hardcover_id_marks_all_contained_volumes_as_collection(
        self, libraries, user_db
    ) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Trilogy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "470675")}),
                    )
                ],
            )
        )

        report = series_gap.build_report(user_db, self._first_law_hardcover())

        assert _statuses(report, "ebook") == {
            1.0: "collection",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
        }
        assert report["series"][0]["formats"]["ebook"] == {
            "collected": True,
            "owned": 3,
            "requested": 0,
            "missing": 1,
        }

    def test_standalone_volume_alongside_omnibus_stays_owned(self, libraries, user_db) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Trilogy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "470675")}),
                    ),
                    _entry(
                        "The Blade Itself",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "101")}),
                    ),
                ],
            )
        )

        report = series_gap.build_report(user_db, self._first_law_hardcover())

        assert _statuses(report, "ebook") == {
            1.0: "owned",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
        }

    def test_integer_range_does_not_claim_fractional_novellas(self, libraries, user_db) -> None:
        volumes = [
            *self._first_law_volumes()[:2],
            _volume(125, "Interlude Novella", 2.5, author=self.ABERCROMBIE, series=self.FIRST_LAW),
            *self._first_law_volumes()[2:],
        ]
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Trilogy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "470675")}),
                    )
                ],
            )
        )

        report = series_gap.build_report(
            user_db, self._first_law_hardcover(details="1-3", volumes=volumes)
        )

        assert _statuses(report, "ebook") == {
            1.0: "collection",
            2.0: "collection",
            2.5: "missing",
            3.0: "collection",
            4.0: "missing",
        }

    def test_explicit_fractional_and_comma_list_details_are_parsed(
        self, libraries, user_db
    ) -> None:
        volumes = [
            _volume(100, "Prequel", 0.5, author=self.ABERCROMBIE, series=self.FIRST_LAW),
            *self._first_law_volumes(),
        ]
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Complete",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "470675")}),
                    )
                ],
            )
        )

        report = series_gap.build_report(
            user_db, self._first_law_hardcover(details="0.5, 1–3", volumes=volumes)
        )

        assert _statuses(report, "ebook") == {
            0.5: "collection",
            1.0: "collection",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
        }

    def test_request_volumes_skips_volumes_covered_by_owned_omnibus(
        self, libraries, user_db
    ) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Trilogy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "470675")}),
                    )
                ],
            )
        )
        hardcover = self._first_law_hardcover()
        items = [
            {"series_id": 500, "provider_id": pid, "content_type": "ebook"}
            for pid in ("101", "102", "103", "104")
        ]

        result = series_gap.request_volumes(user_db, hardcover, items)

        assert (result["created"], result["skipped"], result["errors"]) == (1, 3, 0)
        assert [item["result"] for item in result["items"]] == [
            "owned",
            "owned",
            "owned",
            "created",
        ]

    def test_omnibus_without_hardcover_id_matches_compilation_by_bundle_title(
        self, libraries, user_db
    ) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Trilogy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                    )
                ],
            )
        )

        report = series_gap.build_report(user_db, self._first_law_hardcover())

        assert _statuses(report, "ebook") == {
            1.0: "collection",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
        }

    def test_individual_book_with_other_hardcover_id_never_matches_compilation(
        self, libraries, user_db
    ) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Trilogy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "101")}),
                    )
                ],
            )
        )

        report = series_gap.build_report(user_db, self._first_law_hardcover())

        assert _statuses(report, "ebook") == {
            1.0: "owned",
            2.0: "missing",
            3.0: "missing",
            4.0: "missing",
        }

    def _six_volume_first_law(self) -> list[BookMetadata]:
        return [
            *self._first_law_volumes(),
            _volume(105, "The Heroes", 5, author=self.ABERCROMBIE, series=self.FIRST_LAW),
            _volume(106, "Red Country", 6, author=self.ABERCROMBIE, series=self.FIRST_LAW),
        ]

    def _hardcover_with_compilations(
        self,
        compilations: list[dict[str, Any]],
        *,
        volumes: list[BookMetadata] | None = None,
    ) -> Any:
        hardcover = _Hardcover(
            hits={self.FIRST_LAW: [{"id": 500, "name": self.FIRST_LAW}]},
            volumes={500: volumes if volumes is not None else self._six_volume_first_law()},
        )
        hardcover.compilation_fetches = []  # type: ignore[attr-defined]

        def _fetch_compilations(series_id: int) -> list[dict[str, Any]]:
            hardcover.compilation_fetches.append(series_id)  # type: ignore[attr-defined]
            return list(compilations) if series_id == 500 else []

        hardcover._fetch_series_compilations_by_id = _fetch_compilations  # type: ignore[attr-defined]
        return hardcover

    def test_title_fallback_rejects_conflicting_volume_range(self, libraries, user_db) -> None:
        comp_book = BookMetadata(
            provider="hardcover",
            provider_id="470675",
            title="The First Law (Books 1-3)",
            authors=[self.ABERCROMBIE],
            search_title="The First Law",
            search_author=self.ABERCROMBIE,
            series_id="500",
            series_name=self.FIRST_LAW,
            series_position=1,
        )
        hardcover = self._hardcover_with_compilations(
            [{"book": comp_book, "details": "1-3", "position": 1.0}]
        )
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Books 4-6",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=4,
                    )
                ],
            )
        )

        report = series_gap.build_report(user_db, hardcover)

        assert _statuses(report, "ebook") == {
            1.0: "missing",
            2.0: "missing",
            3.0: "missing",
            4.0: "owned",
            5.0: "missing",
            6.0: "missing",
        }

    def test_title_fallback_accepts_matching_volume_range(self, libraries, user_db) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Books 1-3",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                    )
                ],
            )
        )
        trilogy_book = BookMetadata(
            provider="hardcover",
            provider_id="470675",
            title="The First Law Trilogy",
            authors=[self.ABERCROMBIE],
            search_title="The First Law",
            search_author=self.ABERCROMBIE,
            series_id="500",
            series_name=self.FIRST_LAW,
            series_position=1,
        )
        trilogy_hardcover = self._hardcover_with_compilations(
            [{"book": trilogy_book, "details": "1-3", "position": 1.0}]
        )

        matching_report = series_gap.build_report(user_db, trilogy_hardcover)

        assert _statuses(matching_report, "ebook") == {
            1.0: "collection",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
            5.0: "missing",
            6.0: "missing",
        }

    def test_title_fallback_matches_only_numbered_box_set(self, libraries, user_db) -> None:
        box_set_1 = BookMetadata(
            provider="hardcover",
            provider_id="470675",
            title="The First Law Box Set",
            authors=[self.ABERCROMBIE],
            search_title="The First Law",
            search_author=self.ABERCROMBIE,
            series_id="500",
            series_name=self.FIRST_LAW,
            series_position=1,
        )
        box_set_2 = BookMetadata(
            provider="hardcover",
            provider_id="470676",
            title="The First Law Box Set 2",
            authors=[self.ABERCROMBIE],
            search_title="The First Law",
            search_author=self.ABERCROMBIE,
            series_id="500",
            series_name=self.FIRST_LAW,
            series_position=4,
        )
        hardcover = self._hardcover_with_compilations(
            [
                {"book": box_set_1, "details": "1-3", "position": 1.0},
                {"book": box_set_2, "details": "4-6", "position": 4.0},
            ]
        )
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Box Set 2",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=4,
                    )
                ],
            )
        )

        report = series_gap.build_report(user_db, hardcover)

        assert _statuses(report, "ebook") == {
            1.0: "missing",
            2.0: "missing",
            3.0: "missing",
            4.0: "collection",
            5.0: "collection",
            6.0: "collection",
        }

    def test_uncached_compilations_stays_pending_when_fetch_is_false(
        self, libraries, user_db
    ) -> None:
        entry = _entry(
            "The First Law Trilogy",
            author=self.ABERCROMBIE,
            series=self.FIRST_LAW,
            index=1,
            external_ids=frozenset({("hardcover", "470675")}),
        )
        libraries.append(_Library("calibre", "ebook", [entry]))
        hardcover = self._first_law_hardcover()
        series = series_gap.library_series({"ebook": [entry]})[0]

        cache = get_metadata_cache()
        cache.set(
            series_gap._resolution_key(series),
            {"id": 500, "name": self.FIRST_LAW},
            series_gap.VOLUME_CACHE_TTL,
        )
        cache.set(
            series_gap._volumes_key(500),
            self._first_law_volumes(),
            series_gap.VOLUME_CACHE_TTL,
        )

        listing = series_gap.lookup(hardcover, series, fetch=False)
        assert listing.pending is True
        assert listing.series is None
        assert hardcover.compilation_fetches == []

        ticks = iter([0.0, 100.0])
        report = series_gap.build_report(
            user_db, hardcover, budget_seconds=1.0, clock=lambda: next(ticks)
        )
        assert report["pending"] == 1
        assert report["series"][0]["status"] == "pending"

    def test_failed_compilation_lookup_is_not_cached_and_recovers_on_retry(
        self, libraries, user_db
    ) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Trilogy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "470675")}),
                    )
                ],
            )
        )
        comp_book = _volume(
            470675, "The First Law Trilogy", 1, author=self.ABERCROMBIE, series=self.FIRST_LAW
        )
        hardcover = _Hardcover(
            hits={self.FIRST_LAW: [{"id": 500, "name": self.FIRST_LAW}]},
            volumes={500: self._first_law_volumes()},
        )
        attempts = 0

        def _flaky_compilations(series_id: int) -> list[dict[str, Any]] | None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return None
            return [{"book": comp_book, "details": "1-3", "position": 1.0}]

        hardcover._fetch_series_compilations_by_id = _flaky_compilations  # type: ignore[attr-defined]

        first_report = series_gap.build_report(user_db, hardcover)
        assert first_report["pending"] == 0
        assert first_report["series"][0]["status"] == "unresolved"
        assert "compilation lookup failed" in (first_report["series"][0]["message"] or "").lower()
        assert get_metadata_cache().get(series_gap._compilations_key(500)) is None

        # A second failure with cached resolution+volumes also settles as non-pending error.
        second_attempt_failed = False

        def _fail_once_more(series_id: int) -> list[dict[str, Any]] | None:
            nonlocal attempts, second_attempt_failed
            attempts += 1
            if not second_attempt_failed:
                second_attempt_failed = True
                return None
            return [{"book": comp_book, "details": "1-3", "position": 1.0}]

        hardcover._fetch_series_compilations_by_id = _fail_once_more  # type: ignore[attr-defined]
        cached_fail_report = series_gap.build_report(user_db, hardcover)
        assert cached_fail_report["pending"] == 0
        assert cached_fail_report["series"][0]["status"] == "unresolved"
        assert get_metadata_cache().get(series_gap._compilations_key(500)) is None

        recovered_report = series_gap.build_report(user_db, hardcover)
        assert attempts == 3
        assert recovered_report["pending"] == 0
        assert recovered_report["series"][0]["status"] == "ok"
        assert _statuses(recovered_report, "ebook") == {
            1.0: "collection",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
        }

    def test_title_fallback_ignores_audiobookshelf_series_prefix_number(
        self, libraries, user_db
    ) -> None:
        from shelfmark.core.library_providers.audiobookshelf import _item_to_entry

        prefixed_entry = _item_to_entry(
            {
                "id": "abs-1",
                "relPath": "First Law World/The First Law Trilogy",
                "media": {
                    "metadata": {
                        "title": "First Law World 01: The First Law Trilogy",
                        "authorName": self.ABERCROMBIE,
                        "seriesName": f"{self.FIRST_LAW} #1",
                    }
                },
            }
        )
        libraries.append(_Library("audiobookshelf", "audiobook", [prefixed_entry]))

        report = series_gap.build_report(user_db, self._first_law_hardcover())

        assert _statuses(report, "audiobook") == {
            1.0: "collection",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
        }

    def test_title_fallback_keeps_set_number_after_audiobookshelf_series_prefix(
        self, libraries, user_db
    ) -> None:
        from shelfmark.core.library_providers.audiobookshelf import _item_to_entry

        box_set_1 = BookMetadata(
            provider="hardcover",
            provider_id="470675",
            title="The First Law Box Set",
            authors=[self.ABERCROMBIE],
            search_title="The First Law",
            search_author=self.ABERCROMBIE,
            series_id="500",
            series_name=self.FIRST_LAW,
            series_position=1,
        )
        box_set_2 = BookMetadata(
            provider="hardcover",
            provider_id="470676",
            title="The First Law Box Set 2",
            authors=[self.ABERCROMBIE],
            search_title="The First Law",
            search_author=self.ABERCROMBIE,
            series_id="500",
            series_name=self.FIRST_LAW,
            series_position=4,
        )
        prefixed_box_2 = _item_to_entry(
            {
                "id": "abs-2",
                "relPath": "First Law World/The First Law Box Set 2",
                "media": {
                    "metadata": {
                        "title": "First Law World 01: The First Law Box Set 2",
                        "authorName": self.ABERCROMBIE,
                        "seriesName": f"{self.FIRST_LAW} #4",
                    }
                },
            }
        )
        libraries.append(_Library("audiobookshelf", "audiobook", [prefixed_box_2]))
        hardcover = self._hardcover_with_compilations(
            [
                {"book": box_set_1, "details": "1-3", "position": 1.0},
                {"book": box_set_2, "details": "4-6", "position": 4.0},
            ]
        )

        box_report = series_gap.build_report(user_db, hardcover)

        assert _statuses(box_report, "audiobook") == {
            1.0: "missing",
            2.0: "missing",
            3.0: "missing",
            4.0: "collection",
            5.0: "collection",
            6.0: "collection",
        }

    def test_request_volumes_returns_error_on_failed_compilation_fetch_and_allows_empty_list(
        self, libraries, user_db
    ) -> None:
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Trilogy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "470675")}),
                    )
                ],
            )
        )
        hardcover = _Hardcover(
            hits={self.FIRST_LAW: [{"id": 500, "name": self.FIRST_LAW}]},
            volumes={500: self._first_law_volumes()},
        )
        hardcover._fetch_series_compilations_by_id = lambda _sid: None  # type: ignore[attr-defined]
        items = [{"series_id": 500, "provider_id": "102", "content_type": "ebook"}]

        failed_result = series_gap.request_volumes(user_db, hardcover, items)

        assert (failed_result["created"], failed_result["skipped"], failed_result["errors"]) == (
            0,
            0,
            1,
        )
        assert failed_result["items"][0]["result"] == "error"
        assert user_db.list_requests() == []
        assert get_metadata_cache().get(series_gap._compilations_key(500)) is None

        # A successfully fetched empty compilation list still allows requesting a missing volume.
        hardcover._fetch_series_compilations_by_id = lambda _sid: []  # type: ignore[attr-defined]
        ok_result = series_gap.request_volumes(user_db, hardcover, items)

        assert (ok_result["created"], ok_result["skipped"], ok_result["errors"]) == (1, 0, 0)
        assert ok_result["items"][0]["result"] == "created"
        assert len(user_db.list_requests()) == 1

    def test_matched_compilation_with_empty_coverage_keeps_entry_series_index(
        self, libraries, user_db
    ) -> None:
        comp_book = _volume(
            470675, "The First Law Omnibus", None, author=self.ABERCROMBIE, series=self.FIRST_LAW
        )
        hardcover = self._hardcover_with_compilations(
            [{"book": comp_book, "details": None, "position": None}],
            volumes=self._first_law_volumes(),
        )
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "The First Law Omnibus",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        external_ids=frozenset({("hardcover", "470675")}),
                    )
                ],
            )
        )

        report = series_gap.build_report(user_db, hardcover)

        assert _statuses(report, "ebook") == {
            1.0: "owned",
            2.0: "missing",
            3.0: "missing",
            4.0: "missing",
        }

    def test_provider_shaped_edition_isbns_and_asins_match_renamed_compilations(
        self, libraries, user_db, monkeypatch
    ) -> None:
        from shelfmark.core.text_match import isbn_variants
        from shelfmark.metadata_providers.hardcover import HardcoverProvider

        provider = HardcoverProvider(api_key="test-token")
        series_query_calls: list[dict[str, Any]] = []

        def fake_execute(query: str, variables: dict[str, Any]) -> dict[str, Any]:
            if variables.get("queryType") == "Series":
                return {
                    "search": {
                        "results": {
                            "hits": [
                                {
                                    "document": {
                                        "id": 500,
                                        "name": self.FIRST_LAW,
                                        "author_name": self.ABERCROMBIE,
                                        "primary_books_count": 4,
                                    }
                                }
                            ],
                            "found": 1,
                        }
                    }
                }
            series_query_calls.append({"query": query, "variables": variables})
            return {
                "series": [
                    {
                        "id": 500,
                        "name": self.FIRST_LAW,
                        "primary_books_count": 4,
                        "book_series": [
                            {
                                "position": pos,
                                "details": str(pos),
                                "compilation": False,
                                "book": {
                                    "id": 100 + pos,
                                    "title": title,
                                    "subtitle": None,
                                    "slug": f"book-{pos}",
                                    "release_date": f"200{pos + 5}-01-01",
                                    "headline": None,
                                    "description": None,
                                    "rating": 4.3,
                                    "ratings_count": 500,
                                    "users_count": 1000,
                                    "editions_count": 5,
                                    "compilation": False,
                                    "cached_image": None,
                                    "cached_contributors": [{"name": self.ABERCROMBIE}],
                                    "contributions": [{"author": {"name": self.ABERCROMBIE}}],
                                    "default_physical_edition": None,
                                    "editions": [],
                                    "featured_book_series": {
                                        "position": pos,
                                        "series": {
                                            "id": 500,
                                            "name": self.FIRST_LAW,
                                            "primary_books_count": 4,
                                        },
                                    },
                                },
                            }
                            for pos, title in [
                                (1, "The Blade Itself"),
                                (2, "Before They Are Hanged"),
                                (3, "Last Argument of Kings"),
                                (4, "Best Served Cold"),
                            ]
                        ]
                        + [
                            {
                                "position": 1,
                                "details": "1-3",
                                "compilation": True,
                                "book": {
                                    "id": 470675,
                                    "title": "The First Law Trilogy",
                                    "subtitle": None,
                                    "slug": "the-first-law-trilogy",
                                    "release_date": "2012-01-01",
                                    "headline": None,
                                    "description": None,
                                    "rating": 4.6,
                                    "ratings_count": 400,
                                    "users_count": 1200,
                                    "editions_count": 4,
                                    "compilation": True,
                                    "cached_image": None,
                                    "cached_contributors": [{"name": self.ABERCROMBIE}],
                                    "contributions": [{"author": {"name": self.ABERCROMBIE}}],
                                    "default_physical_edition": {
                                        "isbn_10": "0575095865",
                                        "isbn_13": "9780575095861",
                                        "asin": None,
                                    },
                                    "editions": [
                                        {
                                            "isbn_10": None,
                                            "isbn_13": "9780316361194",
                                            "asin": None,
                                        },
                                        {
                                            "isbn_10": None,
                                            "isbn_13": None,
                                            "asin": "b00audiobox",
                                        },
                                    ],
                                    "featured_book_series": {
                                        "position": 1,
                                        "series": {
                                            "id": 500,
                                            "name": self.FIRST_LAW,
                                            "primary_books_count": 4,
                                        },
                                    },
                                },
                            }
                        ],
                    }
                ]
            }

        monkeypatch.setattr(provider, "_execute_query", fake_execute)

        # Renamed entries with no bundle wording and no Hardcover ID — only a non-default
        # edition ISBN (ebook) and an edition ASIN (audiobook).
        libraries.append(
            _Library(
                "calibre",
                "ebook",
                [
                    _entry(
                        "Abercrombie Shelf Copy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        isbns=isbn_variants("978-0-316-36119-4"),
                    )
                ],
            )
        )
        libraries.append(
            _Library(
                "audiobookshelf",
                "audiobook",
                [
                    _entry(
                        "Abercrombie Audio Copy",
                        author=self.ABERCROMBIE,
                        series=self.FIRST_LAW,
                        index=1,
                        asins=frozenset({"B00AUDIOBOX"}),
                    )
                ],
            )
        )

        report = series_gap.build_report(user_db, provider)

        assert len(series_query_calls) == 1
        assert _statuses(report, "ebook") == {
            1.0: "collection",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
        }
        assert _statuses(report, "audiobook") == {
            1.0: "collection",
            2.0: "collection",
            3.0: "collection",
            4.0: "missing",
        }
