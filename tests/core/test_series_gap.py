"""Tests for the series-gap report: grouping, Hardcover lookup, statuses and requests."""

from __future__ import annotations

from itertools import permutations
from types import SimpleNamespace
from typing import Any

import pytest

from shelfmark.core import library_index, series_gap
from shelfmark.core.cache import get_metadata_cache
from shelfmark.core.library_providers import LibraryEntry, audiobookshelf
from shelfmark.core.text_match import tokens
from shelfmark.core.user_db import UserDB
from shelfmark.metadata_providers import BookMetadata, MetadataSearchOptions, SearchResult
from shelfmark.metadata_providers.hardcover import HardcoverProvider

pytestmark = pytest.mark.usefixtures("fake_app_config")

DCC = "Dungeon Crawler Carl"
AUTHOR = "Matt Dinniman"


def _entry(
    title: str,
    author: str = AUTHOR,
    series: str | None = DCC,
    index: float | None = None,
    external_ids: frozenset[tuple[str, str]] = frozenset(),
) -> LibraryEntry:
    title_tok = set(tokens(title))
    context = set(tokens(author)) | set(tokens(series))
    return LibraryEntry(
        frozenset(title_tok | context),
        frozenset(),
        frozenset(),
        external_ids,
        frozenset(title_tok),
        frozenset(context),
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
    series_id: int = 77,
    year: int | None = 2020,
) -> BookMetadata:
    return BookMetadata(
        provider="hardcover",
        provider_id=str(provider_id),
        title=title,
        authors=[author],
        search_title=title,
        search_author=author,
        series_id=str(series_id),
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
    """Stub of the provider methods the report uses, counting what it is asked."""

    def __init__(
        self,
        hits: dict[str, list[dict[str, Any]]] | None = None,
        volumes: dict[int, list[BookMetadata]] | None = None,
        book_hits: list[BookMetadata] | None = None,
    ) -> None:
        self.hits = hits if hits is not None else {DCC: [{"id": 77, "name": DCC}]}
        self.volumes = volumes if volumes is not None else {77: VOLUMES}
        self.searches: list[str] = []
        self.fetches: list[int] = []
        self.book_hits = book_hits or []
        self.book_searches: list[str] = []

    def _search_field_hits(self, *, query: str, query_type: str, **_kwargs: Any) -> list[dict]:
        assert query_type == "Series"
        self.searches.append(query)
        return [{"document": document} for document in self.hits.get(query, [])]

    def _search_books(self, options: MetadataSearchOptions) -> SearchResult:
        self.book_searches.append(options.query)
        return SearchResult(books=self.book_hits)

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

    def test_author_spacing_variants_share_one_series_and_pool_positions(self) -> None:
        entries = {
            "ebook": [
                _entry("Book One", author="SableFox", series="Woodland Tales", index=1),
                _entry("Book Two", author="Sable Fox", series="Woodland Tales", index=2),
            ],
            "audiobook": [
                _entry("Book Two", author="Sable Fox", series="Woodland Tales", index=2),
            ],
        }

        (series,) = series_gap.library_series(entries)

        assert series.positions == {"ebook": {1.0, 2.0}, "audiobook": {2.0}}

    @pytest.mark.parametrize(
        "authors", list(permutations(("SableFox", "Sable K. Fox", "Sable Fox")))
    )
    def test_linked_author_spellings_group_in_any_order(self, authors: tuple[str, ...]) -> None:
        entries = [
            _entry("Book", author=author, series="Woodland Tales", index=index)
            for index, author in enumerate(authors, 1)
        ]

        (series,) = series_gap.library_series({"ebook": entries[:2], "audiobook": entries[2:]})

        assert series.positions == {"ebook": {1.0, 2.0}, "audiobook": {3.0}}
        assert all(series.matches_author(author) for author in authors)

    def test_conflicting_given_names_do_not_pool_positions(self) -> None:
        entries = [
            _entry("Book", author=author, series="Legacy", index=index)
            for index, author in enumerate(("John Smith", "Jane Smith", "Jill Smith"), 1)
        ]

        groups = series_gap.library_series({"ebook": entries})

        assert len({group.key for group in groups}) == 3
        assert {group.author: group.positions["ebook"] for group in groups} == {
            "John Smith": {1.0},
            "Jane Smith": {2.0},
            "Jill Smith": {3.0},
        }

    @pytest.mark.parametrize(
        "authors", list(permutations(("Jane Smith", "J. Smith", "John Smith")))
    )
    def test_ambiguous_initial_keeps_its_own_positions(self, authors: tuple[str, ...]) -> None:
        positions = {"Jane Smith": 1.0, "J. Smith": 2.0, "John Smith": 3.0}
        entries = [
            _entry("Book", author=author, series="Legacy", index=positions[author])
            for author in authors
        ]

        groups = series_gap.library_series({"ebook": entries})

        assert {g.author: g.positions["ebook"] for g in groups} == {
            author: {position} for author, position in positions.items()
        }

    @pytest.mark.parametrize(
        "authors",
        list(permutations(("John Adam Brian Smith", "John Adam Smith", "John Brian Smith"))),
    )
    def test_overlapping_middle_names_do_not_pool_positions(self, authors: tuple[str, ...]) -> None:
        entries = [
            _entry("Book", author=author, series="Legacy", index=index)
            for index, author in enumerate(authors, 1)
        ]

        groups = series_gap.library_series({"ebook": entries[:2], "audiobook": entries[2:]})

        assert {g.author: g.positions for g in groups} == {
            authors[0]: {"ebook": {1.0}},
            authors[1]: {"ebook": {2.0}},
            authors[2]: {"audiobook": {3.0}},
        }
        assert [g.author for g in groups if g.ambiguous_author] == ["John Adam Brian Smith"]

    def test_initial_joins_the_only_compatible_full_name(self) -> None:
        entries = [
            _entry("Book", author=author, series="Legacy", index=index)
            for index, author in enumerate(("J. Smith", "Alex Smith", "Jane Smith"), 1)
        ]

        groups = series_gap.library_series({"ebook": entries})

        assert {g.author: g.positions["ebook"] for g in groups} == {
            "Jane Smith": {1.0, 3.0},
            "Alex Smith": {2.0},
        }

    def test_omitted_middle_initial_groups_across_formats(self) -> None:
        entries = {
            "ebook": [_entry("One", author="Ursula K. Le Guin", series="Earthsea", index=1)],
            "audiobook": [_entry("Two", author="Ursula Le Guin", series="Earthsea", index=2)],
        }

        (series,) = series_gap.library_series(entries)

        assert series.positions == {"ebook": {1.0}, "audiobook": {2.0}}

    def test_a_single_author_and_joint_credit_share_positions_across_formats(self) -> None:
        entries = {
            "ebook": [_entry("One", author="Avery Lane", index=1)],
            "audiobook": [_entry("Two", author="Avery Lane, Morgan Reed", index=2)],
        }

        (series,) = series_gap.library_series(entries)

        assert series.positions == {"ebook": {1.0}, "audiobook": {2.0}}
        assert series.matches_author("Avery Lane")
        assert series.matches_author("Morgan Reed")
        assert not series.matches_author("Morgan Lane")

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
        report = series_gap.build_report(
            user_db, hardcover, budget_seconds=1.0, clock=lambda: 5.0 if hardcover.fetches else 0.0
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

    @pytest.mark.parametrize("budget", [1, 4, series_gap.BUILD_BUDGET_SECONDS])
    def test_empty_candidates_do_not_starve_later_series(
        self, libraries, user_db, fake_app_config, budget: float
    ) -> None:
        fake_app_config.values["METADATA_CACHE_ENABLED"] = False
        entries = [_entry(name, series=name) for name in ("Alpha", "Beta", "Zeta")]
        libraries.append(_Library("calibre", "ebook", entries))
        provider = _Hardcover(
            hits={
                "Alpha": [{"id": i, "name": "Alpha"} for i in range(1, 5)],
                "Beta": [{"id": 9, "name": "Beta"}],
                "Zeta": [{"id": 10, "name": "Zeta"}],
            },
            book_hits=[_volume(i, "Book", 1, series="Alpha", series_id=i) for i in range(5, 9)],
            volumes={10: [_volume(10, "Zeta", 1, series="Zeta", series_id=10)]},
        )

        def clock() -> float:
            return (
                len(provider.searches) + len(provider.book_searches) + 2.5 * len(provider.fetches)
            )

        for _ in range(15):  # At worst, one poll per search or volume fetch.
            start = clock()
            report = series_gap.build_report(user_db, provider, budget_seconds=budget, clock=clock)
            # Only the in-flight call can overrun the budget.
            assert clock() - start < budget + 2.5
            if not report["pending"]:
                break

        assert report["pending"] == 0
        assert [(row["name"], row["status"]) for row in report["series"]] == [
            ("Alpha", "unresolved"),
            ("Beta", "unresolved"),
            ("Zeta", "ok"),
        ]
        assert provider.fetches == list(range(1, 11))
        assert provider.searches == ["Alpha", "Beta", "Zeta"]
        assert provider.book_searches == ["Alpha", "Beta"]

        # A new report retries transient empty answers immediately.
        provider.volumes[1] = [_volume(1, "Alpha", 1, series="Alpha", series_id=1)]
        assert series_gap.build_report(user_db, provider)["series"][0]["status"] == "ok"

    def test_refresh_discards_an_interrupted_lookup(self, libraries, user_db) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry(DCC)]))
        provider = _Hardcover(hits={DCC: [{"id": 1, "name": DCC}]})
        report = series_gap.build_report(
            user_db, provider, budget_seconds=1, clock=lambda: len(provider.searches)
        )
        assert report["pending"] == 1
        assert provider.fetches == []

        series_gap.clear_cache()
        provider.hits[DCC] = [{"id": 77, "name": DCC}]
        (row,) = series_gap.build_report(user_db, provider)["series"]

        assert row["status"] == "ok"
        assert provider.fetches == [77]

    def test_repeated_series_ids_do_not_use_up_the_candidate_limit(self) -> None:
        provider = _Hardcover(hits={DCC: [{"id": 1, "name": DCC}] * 4 + [{"id": 77, "name": DCC}]})
        series = series_gap.LibrarySeries("dcc", DCC, AUTHOR)

        assert series_gap.lookup(provider, series).series is not None
        assert provider.fetches == [1, 77]

    def test_rebuilding_completed_rows_does_not_consume_the_next_lookup_budget(
        self, libraries, user_db, monkeypatch
    ) -> None:
        entries = [_entry(name, series=name) for name in ("Alpha", "Beta")]
        libraries.append(_Library("calibre", "ebook", entries))
        provider = _Hardcover(hits={})
        render = series_gap._series_row
        elapsed = 0

        def slow_row(*args, **kwargs):
            nonlocal elapsed
            elapsed += 2
            return render(*args, **kwargs)

        monkeypatch.setattr(series_gap, "_series_row", slow_row)
        for _ in range(2):
            report = series_gap.build_report(
                user_db, provider, budget_seconds=1, clock=lambda: elapsed
            )
        assert report["pending"] == 0
        assert provider.searches == ["Alpha", "Beta"]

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

    @pytest.mark.parametrize("via_books", [False, True])
    @pytest.mark.parametrize(
        ("shelf_credit", "credited"),
        [
            ("Terry Pratchett, Stephen Baxter", "Terry Pratchett"),
            ("Terry Pratchett, Stephen Baxter", "Stephen Baxter"),
            ("Pratchett, Terry", "Terry Pratchett"),
            ("Le Guin, Ursula K.", "Ursula K. Le Guin"),
            ("Le Guin, Ursula Kroeber", "Ursula Kroeber Le Guin"),
            ("Le Guin, Ursula Kroeber", "Ursula K. Le Guin"),
            ("Ursula Le Guin", "Le Guin, Ursula Kroeber"),
            ("Le Guin, Ursula Kroeber", "Le Guin, Ursula K."),
            ("Terry Pratchett, RavensDagger", "Terry Pratchett"),
            ("Terry Pratchett, RavensDagger", "RavensDagger"),
            ("Terry Pratchett, RavensDagger", "Ravens Dagger"),
            ("Ravens Dagger", "Terry Pratchett, RavensDagger"),
            ("Austen, Jane", "Jane Austen"),
        ],
    )
    def test_audiobookshelf_author_credit_matches_hardcover(
        self, libraries, user_db, shelf_credit: str, credited: str, via_books: bool
    ) -> None:
        metadata = {"title": "Book", "authorName": shelf_credit, "seriesName": "Legacy #1"}
        entry = audiobookshelf._item_to_entry({"media": {"metadata": metadata}})
        libraries.append(_Library("abs", "audiobook", [entry]))
        book = _volume(1, "Book", 1, author=credited, series="Legacy")
        hit = {"id": 77, "name": "Legacy", "author_name": credited}
        provider = _Hardcover(
            hits={} if via_books else {"Legacy": [hit]},
            book_hits=[book] if via_books else [],
            volumes={77: [book]},
        )

        (row,) = series_gap.build_report(user_db, provider)["series"]

        assert row["author"] == shelf_credit
        assert row["status"] == "ok"
        assert row["volumes"][0]["statuses"]["audiobook"] == "owned"
        assert provider.book_searches == (["Legacy"] if via_books else [])

    def test_ambiguous_initial_leaves_the_listing_unresolved(self, libraries, user_db) -> None:
        authors = ["Jane Smith", "John Smith", "J. Smith"]
        entries = [_entry("Book", author=author, series="Legacy") for author in authors]
        libraries.append(_Library("calibre", "ebook", entries))
        provider = _Hardcover(
            hits={"Legacy": [{"id": 77, "name": "Legacy", "author_name": "Jane Smith"}]},
            volumes={77: [_volume(1, "Book", 1, author="Jane Smith", series="Legacy")]},
        )

        report = series_gap.build_report(user_db, provider)

        rows = {row["author"]: row for row in report["series"]}
        assert rows["Jane Smith"]["status"] == "ok"
        assert rows["J. Smith"]["status"] == "unresolved"
        assert rows["J. Smith"]["hardcover"] is None

    @pytest.mark.parametrize(
        ("name", "shelf_author", "series_author", "book_author"),
        [
            ("Cinnamon Bun", "RavensDagger", "Ravens Dagger", "RavensDagger"),
            ("Cinnamon Bun", "RavensDagger", "RavensDagger", "Ravens Dagger"),
            ("Woodland Tales", "SableFox", "Sable Fox", "SableFox"),
        ],
    )
    def test_spacing_in_an_author_credit_does_not_hide_the_series(
        self, libraries, user_db, name: str, shelf_author: str, series_author: str, book_author: str
    ) -> None:
        libraries.append(
            _Library("calibre", "ebook", [_entry(name, author=shelf_author, series=name)])
        )
        hardcover = _Hardcover(
            hits={name: [{"id": 77, "name": name, "author_name": series_author}]},
            volumes={77: [_volume(1, name, 1, author=book_author, series=name)]},
        )

        (row,) = series_gap.build_report(user_db, hardcover)["series"]

        assert row["status"] == "ok"
        assert row["hardcover"]["id"] == 77
        assert hardcover.book_searches == []

    @pytest.mark.parametrize("series_hit", [False, True])
    def test_book_search_recovers_a_series_missing_from_series_search(
        self, libraries, user_db, series_hit: bool
    ) -> None:
        name = "The Hitchhiker's Guide to the Galaxy"
        author = "Douglas Adams"
        libraries.append(_Library("calibre", "ebook", [_entry(name, author=author, series=name)]))
        tie_in = _volume(
            1,
            "The Filming of the Douglas Adams Classic",
            1,
            author="Robbie Stamp",
            series=name,
            series_id=323774,
        )
        novel = _volume(2, name, 1, author=author, series=name, series_id=3400)
        unrelated = _volume(3, "Dirk Gently", 1, author=author, series="Dirk Gently", series_id=14)
        stale_hit = _volume(4, name, 1, author=author, series=name, series_id=15)
        hardcover = _Hardcover(
            hits={
                name: [{"id": 323774, "name": name, "author_name": author}] if series_hit else []
            },
            volumes={323774: [tie_in], 3400: [novel], 15: [tie_in]},
            book_hits=[tie_in, unrelated, stale_hit, stale_hit, novel],
        )

        (row,) = series_gap.build_report(user_db, hardcover)["series"]

        assert row["status"] == "ok"
        assert row["hardcover"]["id"] == 3400
        assert hardcover.fetches == ([323774, 15, 3400] if series_hit else [15, 3400])
        series_gap.build_report(user_db, hardcover)
        assert hardcover.book_searches == [name]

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

    @pytest.mark.parametrize("via_books", [False, True])
    @pytest.mark.parametrize(
        ("author", "credited"),
        [
            ("John Smith", "Jane Smith"),
            ("Smith, John", "Jane Smith"),
            ("John Smith", "Smith, Jane"),
            ("J. R. R. Tolkien", "John Michael Reuel Tolkien"),
            ("Ursula K. Le Guin", "Ursula M. Le Guin"),
            ("Ursula K. Le Guin", "Kate Le Guin"),
            ("Terry Pratchett, Stephen Baxter", "Stephen Pratchett"),
            ("Terry Pratchett, Stephen Baxter", "Terry Baxter"),
            ("Pratchett, Terry", "Other Pratchett"),
            ("Le Guin, Ursula Kroeber", "Ursula Kroeber Guin"),
            ("Le Guin, Ursula Kroeber", "Other Le Guin"),
            ("Le Guin, Ursula Kroeber", "Le Guin, Other Author"),
            ("Terry Pratchett, RavensDagger", "RavensDagger Pratchett"),
            ("Terry Pratchett, RavensDagger", "Other RavensDagger"),
            ("Terry Pratchett, RavensDagger", "Other Pratchett"),
            ("Austen, Jane", "John Austen"),
            ("Austen, Jane", "Other Jane"),
            ("Austen, Jane M.", "Austen, John M."),
        ],
    )
    def test_search_rejects_conflicting_author_credits(self, author, credited, via_books) -> None:
        series = series_gap.LibrarySeries("legacy", "Legacy", author)
        book = _volume(1, "Book", 1, series="Legacy", author=credited)
        hit = {"id": 77, "name": "Legacy", "author_name": credited}
        provider = _Hardcover(
            hits={} if via_books else {"Legacy": [hit]},
            book_hits=[book] if via_books else [],
            volumes={77: [book]},
        )

        assert series_gap.lookup(provider, series).series is None
        assert provider.fetches == []

    @pytest.mark.parametrize("via_books", [False, True])
    @pytest.mark.parametrize(
        ("author", "credited"),
        [
            ("Ursula K. Le Guin", "Ursula Le Guin"),
            ("Ursula Le Guin", "Ursula K. Le Guin"),
        ],
    )
    def test_omitted_middle_initial_matches_candidates_and_volumes(
        self, via_books: bool, author: str, credited: str
    ) -> None:
        series = series_gap.LibrarySeries("earthsea", "Earthsea", author)
        book = _volume(1, "A Wizard of Earthsea", 1, author=credited, series="Earthsea")
        hit = {"id": 77, "name": "Earthsea", "author_name": credited}
        provider = _Hardcover(
            hits={} if via_books else {"Earthsea": [hit]},
            book_hits=[book] if via_books else [],
            volumes={77: [book]},
        )

        listing = series_gap.lookup(provider, series)

        assert listing.series is not None and listing.series.id == 77
        assert provider.book_searches == (["Earthsea"] if via_books else [])

    def test_book_fallback_accepts_compatible_initials_but_checks_the_volumes(self) -> None:
        series = series_gap.LibrarySeries("legacy", "Legacy", "J. R. R. Tolkien")
        full_name = "John Ronald Reuel Tolkien"
        wrong = _volume(1, "Other", 1, series="Legacy", author="James T. Tolkien", series_id=1)
        right = _volume(2, "Book", 1, series="Legacy", author=full_name, series_id=2)
        provider = _Hardcover(
            hits={},
            book_hits=[
                _volume(1, "Other", 1, series="Legacy", author=full_name, series_id=1),
                right,
            ],
            volumes={1: [wrong], 2: [right]},
        )

        listing = series_gap.lookup(provider, series)

        assert listing.series is not None and listing.series.id == 2

    def test_cached_series_is_separate_for_authors_with_the_same_surname(self) -> None:
        book = _volume(1, "Book", 1, series="Legacy", author="John Smith")
        provider = _Hardcover(
            hits={"Legacy": [{"id": 77, "name": "Legacy", "author_name": "John Smith"}]},
            volumes={77: [book]},
        )
        john = series_gap.LibrarySeries("legacy", "Legacy", "John Smith")
        jane = series_gap.LibrarySeries("legacy", "Legacy", "Jane Smith")

        assert series_gap.lookup(provider, john).series is not None
        assert series_gap.lookup(provider, jane, fetch=False).pending
        assert series_gap.lookup(provider, jane).series is None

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

    @pytest.mark.parametrize("failed", [True, False])
    def test_hardcover_row_cache_distinguishes_failure_from_empty_series(
        self, libraries, user_db, monkeypatch, fake_app_config, failed: bool
    ) -> None:
        fake_app_config.values["METADATA_CACHE_ENABLED"] = True
        libraries.append(_Library("calibre", "ebook", [_entry(DCC, index=1)]))
        provider = HardcoverProvider(api_key="test-token")
        calls = []

        def query(_query, variables):
            calls.append(variables["seriesId"])
            if len(calls) == 1:
                return None if failed else {"series": [{"name": DCC, "book_series": []}]}
            book = {
                "id": 1,
                "title": DCC,
                "release_date": "2020-01-01",
                "cached_contributors": [{"name": AUTHOR}],
            }
            return {"series": [{"name": DCC, "book_series": [{"position": 1, "book": book}]}]}

        def search(_query, variables):
            hits = [{"id": 77, "name": DCC}] if variables.get("queryType") == "Series" else []
            return {"search": {"results": {"hits": hits}}}

        monkeypatch.setattr(provider, "_execute_query", query)
        monkeypatch.setattr(provider, "_execute_search_query", search)
        assert series_gap.build_report(user_db, provider)["series"][0]["status"] == "unresolved"

        (row,) = series_gap.build_report(user_db, provider)["series"]

        assert calls == ([77, 77] if failed else [77])
        assert row["status"] == ("ok" if failed else "unresolved")

    @pytest.mark.parametrize("failed_search", ["Series", "Book"])
    def test_transient_search_failure_does_not_cache_a_miss(
        self, libraries, user_db, monkeypatch, failed_search: str
    ) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry(DCC, index=1)]))
        provider = HardcoverProvider(api_key="test-token")
        attempts = 0

        def search(_query, variables):
            nonlocal attempts
            if variables.get("queryType", "Book") != failed_search:
                return {"search": {"results": {"hits": []}}}
            attempts += 1
            if attempts == 1:
                return None
            hit = {"id": 77, "name": DCC}
            if failed_search == "Book":
                hit = {
                    "id": 1,
                    "title": DCC,
                    "author_names": [AUTHOR],
                    "featured_series": {"position": 1, "series": hit},
                }
            return {"search": {"results": {"hits": [hit]}}}

        monkeypatch.setattr(provider, "_execute_search_query", search)
        monkeypatch.setattr(
            provider, "_fetch_series_books_by_id", _Hardcover()._fetch_series_books_by_id
        )

        assert series_gap.build_report(user_db, provider)["series"][0]["status"] == "unresolved"
        assert series_gap.build_report(user_db, provider)["series"][0]["status"] == "ok"
        assert attempts == 2

    def test_a_rejected_fallback_does_not_hide_a_series_after_an_empty_fetch(
        self, libraries, user_db
    ) -> None:
        libraries.append(_Library("calibre", "ebook", [_entry(DCC, index=1)]))
        hardcover = _Hardcover(
            volumes={88: [_volume(8, DCC, 1, author="Someone Else", series_id=88)]},
            book_hits=[_volume(8, DCC, 1, series_id=88)],
        )

        (row,) = series_gap.build_report(user_db, hardcover)["series"]
        assert row["status"] == "unresolved"
        assert hardcover.fetches == [77, 88]

        hardcover.volumes[77] = VOLUMES
        (row,) = series_gap.build_report(user_db, hardcover)["series"]

        assert row["status"] == "ok"
        assert row["hardcover"]["id"] == 77
        assert hardcover.fetches == [77, 88, 77]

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

    @pytest.mark.parametrize(
        ("name", "shelf_author", "book_author"),
        [
            ("Cinnamon Bun", "RavensDagger", "Ravens Dagger"),
            ("Cinnamon Bun", "Ravens Dagger", "RavensDagger"),
            ("Woodland Tales", "Sable Fox", "SableFox"),
        ],
    )
    def test_an_owned_volume_with_a_spacing_variant_is_not_requested(
        self, libraries, user_db, name: str, shelf_author: str, book_author: str
    ) -> None:
        libraries.append(
            _Library("calibre", "ebook", [_entry(name, author=shelf_author, series=name)])
        )
        hardcover = _Hardcover(
            hits={name: [{"id": 77, "name": name, "author_name": shelf_author}]},
            volumes={77: [_volume(1, name, 1, author=book_author, series=name)]},
        )

        report = series_gap.build_report(user_db, hardcover)
        result = series_gap.request_volumes(user_db, hardcover, self._items("1"))

        assert _statuses(report, "ebook") == {1.0: "owned"}
        assert (result["created"], result["skipped"], result["errors"]) == (0, 1, 0)
        assert result["items"][0]["result"] == "owned"
        assert not user_db.list_requests()

    def test_ownership_checks_the_original_credit_when_search_author_drops_initials(
        self, libraries, user_db
    ) -> None:
        title = "A Wizard of Earthsea"
        shelf_book = _entry(title, author="Ursula K. LeGuin", series="Earthsea")
        libraries.append(_Library("abs", "audiobook", [shelf_book]))
        book = _volume(1, title, 1, author="Ursula K. Le Guin", series="Earthsea")
        book.search_author = "Ursula Le Guin"
        hardcover = _Hardcover(
            hits={"Earthsea": [{"id": 77, "name": "Earthsea", "author_name": "Ursula K. Le Guin"}]},
            volumes={77: [book]},
        )

        report = series_gap.build_report(user_db, hardcover)
        result = series_gap.request_volumes(
            user_db, hardcover, self._items("1", content_type="audiobook")
        )

        assert _statuses(report, "audiobook") == {1.0: "owned"}
        assert result["items"][0]["result"] == "owned"
        assert not user_db.list_requests()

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
