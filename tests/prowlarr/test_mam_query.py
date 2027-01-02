"""The MyAnonamouse title query and its no-results fallback."""

import pytest

import shelfmark.release_sources.prowlarr.source as prowlarr_source
from shelfmark.core.search_plan import build_release_search_plan
from shelfmark.metadata_providers import BookMetadata
from shelfmark.release_sources import SourceUnavailableError
from shelfmark.release_sources.prowlarr.api import ProwlarrSearchError
from shelfmark.release_sources.prowlarr.mam_query import core_title, mam_fallback_queries
from shelfmark.release_sources.prowlarr.source import ProwlarrSource

MAM = 6
OTHER = 7
MAM_FREELEECH = 8


class TestCoreTitle:
    @pytest.mark.parametrize(
        ("title", "series", "expected"),
        [
            (
                "Magic: The Gathering - Ravnica - War of the Spark: 1",
                "Magic: The Gathering",
                "War of the Spark",
            ),
            (
                "Magic: The Gathering - Ravnica - War of the Spark: 1",
                None,
                "Magic: The Gathering - Ravnica - War of the Spark",
            ),
            ("Magic: The Gathering: Time Streams", "Magic: The Gathering", "Time Streams"),
            ("War of the Spark: Ravnica", None, "War of the Spark: Ravnica"),
            ("The Way of Kings, Book 1", None, "The Way of Kings"),
            ("Leviathan Wakes (Book 1)", None, "Leviathan Wakes"),
            ("Dune [2]", None, "Dune"),
            ("Mistborn #1", None, "Mistborn"),
            ("The Fellowship of the Ring Vol. 1", None, "The Fellowship of the Ring"),
            ("Fahrenheit 451", None, "Fahrenheit 451"),
            ("Catch-22", None, "Catch-22"),
            ("1984", None, "1984"),
            ("Spider-Man - Forever Young", "Spider-Man", "Forever Young"),
            ("Spider-Man - Venom", None, "Spider-Man - Venom"),
            ("The Hobbit - Or There and Back Again", None, "The Hobbit - Or There and Back Again"),
            (
                "The Hobbit - Or There and Back Again",
                "Middle-earth",
                "The Hobbit - Or There and Back Again",
            ),
            ("Best American Short Stories, 2019", None, "Best American Short Stories, 2019"),
            ("Star Wars - 1977", None, "Star Wars - 1977"),
            ("The Expanse, Book 2019", None, "The Expanse"),
            ("Dune - #1", None, "Dune"),
            ("Dune - Vol. 2", None, "Dune"),
            ("Dune - A Novel", None, "Dune"),
            ("Dune - Book 1 - A Novel", None, "Dune"),
            ("Dune - A Novel - Book 1", None, "Dune"),
            ("Gone Girl - An Edge-of-Your-Seat Thriller", None, "Gone Girl"),
            ("Magic: The Gathering - Ravnica - A Novel", "Magic: The Gathering", "Ravnica"),
        ],
    )
    def test_core_title(self, title, series, expected):
        assert core_title(title, series) == expected

    @pytest.mark.parametrize(
        ("title", "series", "expected"),
        [
            # The title was sent first, so the retry tries its last segment.
            ("The Hobbit - Or There and Back Again", None, ["Or There and Back Again"]),
            (
                "Magic: The Gathering - Ravnica - War of the Spark: 1",
                None,
                ["War of the Spark"],
            ),
            # A colon subtitle is cut only in the last segment, so the series stays whole.
            (
                "Magic: The Gathering - Ravnica - War of the Spark: Ravnica",
                None,
                ["Magic: The Gathering - Ravnica - War of the Spark", "War of the Spark"],
            ),
        ],
    )
    def test_fallbacks_after_the_full_title(self, title, series, expected):
        sent = [core_title(title, series)]
        assert mam_fallback_queries(title, [], series_name=series, already_sent=sent) == expected

    def test_fallbacks_ignore_punctuation_when_skipping_sent_queries(self):
        assert mam_fallback_queries(
            "Time Streams: A Novel",
            ["9780786966417", "0786966416"],
            already_sent=["Time-Streams."],
        ) == ["9780786966417"]


class _Client:
    """One MAM indexer and one other indexer; answers by (indexer, query)."""

    indexer_timeout = 90

    def __init__(self, hits=None, fail_queries=(), mam_ids=(MAM,), on_call=None):
        self.hits = set(hits or ())
        self.fail_queries = set(fail_queries)
        self.calls: list[tuple[int, str]] = []
        self.fail_other = False
        self.mam_ids = list(mam_ids)
        self.on_call = on_call
        self.read_timeouts: list[float | None] = []

    def get_enabled_indexers_detailed(self, *, raise_on_error=False):
        del raise_on_error
        caps = {"categories": [{"id": 7000, "subCategories": []}]}
        mam = [
            {"id": i, "enable": True, "implementation": "MyAnonamouse", "capabilities": caps}
            for i in self.mam_ids
        ]
        return [
            *mam,
            {"id": OTHER, "enable": True, "implementation": "Torznab", "capabilities": caps},
        ]

    def get_enriched_indexer_ids(self, restrict_to=None, indexers=None):
        del indexers
        return [i for i in self.mam_ids if restrict_to is None or i in restrict_to]

    def get_disabled_indexers(self, **_):
        return {}

    def torznab_search(
        self, *, indexer_id, query, categories=None, search_type="book", read_timeout=None, **_
    ):
        del categories, search_type
        self.calls.append((indexer_id, query))
        self.read_timeouts.append(read_timeout)
        if self.on_call:
            self.on_call(indexer_id, query)
        if query in self.fail_queries or (indexer_id == OTHER and self.fail_other):
            raise ProwlarrSearchError("boom")
        if (indexer_id, query) not in self.hits:
            return []
        return [
            {
                "guid": f"{indexer_id}-{query}",
                "title": query,
                "indexerId": indexer_id,
                "indexer": "MyAnonamouse" if indexer_id in self.mam_ids else "Other",
                "protocol": "torrent",
                "size": 1048576,
                "seeders": 1,
                "categories": [{"id": 7020}],
                "infoUrl": f"https://www.myanonamouse.net/t/{len(self.calls)}",
            }
        ]


@pytest.fixture
def search(monkeypatch):
    values = {"PROWLARR_INDEXERS": "", "PROWLARR_AUTO_EXPAND": False}

    def run(client, book, *, mam_id="", **plan_kwargs):
        values["PROWLARR_MAM_ID"] = mam_id
        monkeypatch.setattr(
            prowlarr_source.config, "get", lambda key, default=None: values.get(key, default)
        )
        source = ProwlarrSource()
        monkeypatch.setattr(source, "_get_client", lambda: client)
        plan = build_release_search_plan(book, languages=["en"], **plan_kwargs)
        return source.search(book, plan)

    return run


def mam_calls(client):
    return [q for i, q in client.calls if i == MAM]


# Hardcover's metadata for this edition, search_title included.
WAR_OF_THE_SPARK = BookMetadata(
    provider="hardcover",
    provider_id="3036857",
    title="Magic: The Gathering - Ravnica - War of the Spark: 1",
    search_title="Magic",
    authors=["Greg Weisman"],
    isbn_13="9781789092714",
    series_name="Magic: The Gathering",
)

TIME_STREAMS = BookMetadata(
    provider="hardcover",
    provider_id="1128566",
    title="Magic: The Gathering: Time Streams",
    authors=["J. Robert King"],
    isbn_13="9780786966417",
    series_name="Magic: The Gathering",
)


class TestMamQuery:
    def test_mam_drops_series_words_other_indexers_do_not(self, search):
        client = _Client(hits={(MAM, "Time Streams")})
        assert len(search(client, TIME_STREAMS)) == 1
        assert sorted(client.calls) == [
            (MAM, "Time Streams"),
            (OTHER, "Magic: The Gathering: Time Streams"),
        ]

    def test_fallback_title_comes_from_the_full_title(self, search):
        client = _Client(hits={(MAM, "War of the Spark")})
        assert len(search(client, WAR_OF_THE_SPARK)) == 1
        assert mam_calls(client) == ["Magic", "War of the Spark"]
        assert [q for i, q in client.calls if i == OTHER] == ["Magic"]

    def test_isbn_last(self, search):
        client = _Client(hits={(MAM, "9781789092714")})
        assert len(search(client, WAR_OF_THE_SPARK)) == 1
        assert mam_calls(client) == ["Magic", "War of the Spark", "9781789092714"]

    def test_nothing_anywhere_costs_mam_three_requests(self, search):
        client = _Client()
        assert search(client, WAR_OF_THE_SPARK) == []
        assert mam_calls(client) == ["Magic", "War of the Spark", "9781789092714"]

    def test_other_indexer_hit_still_retries_mam(self, search):
        client = _Client(hits={(OTHER, "Magic"), (MAM, "War of the Spark")})
        assert len(search(client, WAR_OF_THE_SPARK)) == 2
        assert mam_calls(client) == ["Magic", "War of the Spark"]

    def test_other_indexer_failure_does_not_block_mam_retry(self, search):
        client = _Client(hits={(MAM, "War of the Spark")})
        client.fail_other = True
        assert len(search(client, WAR_OF_THE_SPARK)) == 1
        assert mam_calls(client) == ["Magic", "War of the Spark"]

    def test_no_fallback_after_a_failed_request(self, search):
        client = _Client(fail_queries={"Magic"})
        with pytest.raises(SourceUnavailableError):
            search(client, WAR_OF_THE_SPARK)
        assert mam_calls(client) == ["Magic"]

    def test_failed_fallback_stops_the_chain(self, search):
        client = _Client(fail_queries={"War of the Spark"})
        with pytest.raises(SourceUnavailableError):
            search(client, WAR_OF_THE_SPARK)
        assert mam_calls(client) == ["Magic", "War of the Spark"]

    def test_manual_query_is_sent_verbatim_without_fallback(self, search):
        client = _Client()
        search(client, TIME_STREAMS, manual_query="Magic: The Gathering: Time Streams")
        assert sorted(client.calls) == [
            (MAM, "Magic: The Gathering: Time Streams"),
            (OTHER, "Magic: The Gathering: Time Streams"),
        ]

    def test_enrichment_reruns_only_the_query_that_found_the_torrent(self, search, monkeypatch):
        rerun: list[list[str]] = []
        monkeypatch.setattr(
            prowlarr_source,
            "_enrich_mam_releases",
            lambda _releases, _mam_id, queries, _options, _deadline: rerun.append(queries),
        )
        client = _Client(hits={(MAM, "War of the Spark")})
        search(client, WAR_OF_THE_SPARK, mam_id="session")
        assert rerun == [["War of the Spark"]]

    def test_fallback_out_of_budget_keeps_what_it_found(self, search, monkeypatch):
        clock = [0.0]
        monkeypatch.setattr(prowlarr_source.time, "monotonic", lambda: clock[0])

        def budget_runs_out(indexer_id, query):
            if (indexer_id, query) == (MAM, "War of the Spark"):
                clock[0] = 1e9

        client = _Client(
            hits={(MAM, "War of the Spark")},
            mam_ids=(MAM, MAM_FREELEECH),
            on_call=budget_runs_out,
        )
        assert len(search(client, WAR_OF_THE_SPARK)) == 1
        assert (MAM_FREELEECH, "War of the Spark") not in client.calls

    def test_fallback_requests_get_only_the_remaining_budget(self, search, monkeypatch):
        clock = [0.0]
        monkeypatch.setattr(prowlarr_source.time, "monotonic", lambda: clock[0])
        budget = prowlarr_source._search_budget_seconds(_Client.indexer_timeout)

        def nearly_out_of_budget(indexer_id, query):
            if (indexer_id, query) == (OTHER, "Magic"):
                clock[0] = budget - 5

        client = _Client(hits={(MAM, "War of the Spark")}, on_call=nearly_out_of_budget)
        assert len(search(client, WAR_OF_THE_SPARK)) == 1
        requests = list(zip(client.calls, client.read_timeouts, strict=True))
        # The first pass asks both indexers at once, in either order.
        assert [*sorted(requests[:2]), *requests[2:]] == [
            ((MAM, "Magic"), None),
            ((OTHER, "Magic"), None),
            ((MAM, "War of the Spark"), 5),
        ]

    def test_fallback_tries_the_title_before_a_genre_subtitle(self, search):
        book = BookMetadata(
            provider="hardcover",
            provider_id="1",
            title="Dune - A Novel",
            search_title="Dune A Novel",
            authors=["Frank Herbert"],
        )
        client = _Client(hits={(MAM, "Dune")})
        assert len(search(client, book)) == 1
        assert mam_calls(client) == ["Dune A Novel", "Dune"]

    def test_title_with_a_dash_subtitle_is_sent_whole(self, search):
        book = BookMetadata(
            provider="hardcover",
            provider_id="2",
            title="The Hobbit - Or There and Back Again",
            authors=["J.R.R. Tolkien"],
            isbn_13="9780547928227",
        )
        client = _Client(hits={(MAM, "The Hobbit - Or There and Back Again")})
        assert len(search(client, book)) == 1
        assert mam_calls(client) == ["The Hobbit - Or There and Back Again"]

    def test_dash_subtitle_title_retries_its_last_segment_before_the_isbn(self, search):
        book = BookMetadata(
            provider="hardcover",
            provider_id="2",
            title="The Hobbit - Or There and Back Again",
            authors=["J.R.R. Tolkien"],
            isbn_13="9780547928227",
        )
        client = _Client()
        assert search(client, book) == []
        assert mam_calls(client) == [
            "The Hobbit - Or There and Back Again",
            "Or There and Back Again",
            "9780547928227",
        ]

    def test_edition_aliases_skip_mam_when_core_title_matches_sent_query(self, search):
        book = BookMetadata(
            provider="hardcover",
            provider_id="1",
            title="Dune",
            authors=["Frank Herbert"],
            edition_titles={"ebook": {"en": ["Dune - A Novel", "Arrakis"]}},
        )
        client = _Client(hits={(MAM, "Arrakis"), (OTHER, "Dune")})
        assert len(search(client, book)) == 2
        # The first pass asks both indexers at once, in either order.
        assert [*sorted(client.calls[:2]), *client.calls[2:]] == [
            (MAM, "Dune"),
            (OTHER, "Dune"),
            (MAM, "Arrakis"),
        ]
