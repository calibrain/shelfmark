"""Edition expansion must not discard releases from completed queries."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shelfmark.core.config import config
from shelfmark.core.search_plan import build_release_search_plan
from shelfmark.metadata_providers import BookMetadata
from shelfmark.release_sources.jackett import source as jackett_source
from shelfmark.release_sources.prowlarr import source as prowlarr_source


@pytest.mark.parametrize("source_module", [jackett_source, prowlarr_source])
@pytest.mark.parametrize(
    ("case", "expiration", "prior_result"),
    [
        ("alias", 2, "usable"),  # Before attempting the first alias.
        ("alias", 3, "usable"),  # Between the indexer's alias requests.
        ("alias", 4, "usable"),  # After the last request for the final alias.
        ("alias", 3, "empty"),
        ("alias", 4, "empty"),
        ("alias", 3, "oversized"),
        ("localized", 3, "usable"),
        ("primary", 1, "empty"),
        ("manual", 1, "empty"),
    ],
)
def test_budget_expiration(monkeypatch, source_module, case, expiration, prior_result):
    is_jackett = source_module is jackett_source
    source = jackett_source.JackettSource() if is_jackett else prowlarr_source.ProwlarrSource()
    book = BookMetadata(
        provider="hardcover",
        provider_id="1",
        title="Dune",
        titles_by_language={"fr": "Dune localized"} if case == "localized" else {},
        edition_titles={"ebook": {"en": ["Dune alternate"]}},
    )
    plan = build_release_search_plan(
        book, languages=["en", "fr"], manual_query="My query" if case == "manual" else None
    )

    values = {
        "JACKETT_INDEXERS": ["1", "2"],
        "PROWLARR_INDEXERS": [1, 2],
        "JACKETT_EBOOK_MAX_SIZE_MB": 10,
        "PROWLARR_EBOOK_MAX_SIZE_MB": 10,
    }
    monkeypatch.setattr(config, "get", lambda key, default=None: values.get(key, default))
    monkeypatch.setattr(source_module, "_search_budget_seconds", lambda _timeout: 120.0)
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(source_module, "time", SimpleNamespace(monotonic=lambda: clock.now))
    requested = []

    def search(*, indexer_id, query, **kwargs):
        requested.append((str(indexer_id), query))
        if len(requested) == expiration:
            clock.now = 121.0
        if query == "Dune" and prior_result != "empty" and str(indexer_id) == "1":
            return [
                {
                    "guid": "canonical",
                    "indexerId": 1,
                    "indexerKey": "test",
                    "indexer": "test",
                    "title": "Dune.epub",
                    "size": 10**12 if prior_result == "oversized" else 1048576,
                    "protocol": "torrent",
                }
            ]
        return []

    client = MagicMock(
        indexer_timeout=30,
        get_enabled_indexers_detailed=MagicMock(return_value=[{"id": 1}, {"id": 2}]),
        get_enriched_indexer_ids=MagicMock(return_value=[]),
        get_disabled_indexers=MagicMock(return_value={}),
    )
    client.torznab_search.side_effect = search
    monkeypatch.setattr(source, "_get_client", lambda: client)

    if case == "alias" and prior_result == "usable":
        assert [release.title for release in source.search(book, plan)] == ["Dune.epub"]
    else:
        with pytest.raises(TimeoutError, match="search timed out after 120s"):
            source.search(book, plan)

    first_title = "My query" if case == "manual" else "Dune"
    next_title = "Dune localized" if case == "localized" else "Dune alternate"
    expected = [("1", first_title), ("2", first_title)]
    if case != "alias" or prior_result == "empty":
        expected.append(("1", next_title))
    expected.append(("2", next_title))
    assert requested == expected[: len(requested)]
    if case == "alias" and prior_result != "empty" and expiration == 4:
        assert requested == expected
    else:
        assert requested == expected[:expiration]


@pytest.mark.parametrize("source_module", [jackett_source, prowlarr_source])
@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("timeout_in_request", [False, True])
def test_keeps_completed_alias_rows_within_incomplete_round(
    monkeypatch, source_module, expanded, timeout_in_request
):
    is_jackett = source_module is jackett_source
    source = jackett_source.JackettSource() if is_jackett else prowlarr_source.ProwlarrSource()
    book = BookMetadata(
        provider="hardcover",
        provider_id="1",
        title="Dune",
        edition_titles={"ebook": {"en": ["Dune alternate", "Unused alternate"]}},
    )
    plan = build_release_search_plan(book, languages=["en"])
    values = {
        "JACKETT_INDEXERS": ["1", "2"],
        "PROWLARR_INDEXERS": [1, 2],
        "JACKETT_AUTO_EXPAND": expanded,
        "PROWLARR_AUTO_EXPAND": expanded,
    }
    monkeypatch.setattr(config, "get", lambda key, default=None: values.get(key, default))
    monkeypatch.setattr(source_module, "_search_budget_seconds", lambda _timeout: 120.0)
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(source_module, "time", SimpleNamespace(monotonic=lambda: clock.now))
    requested = []

    def search(*, indexer_id, query, categories, **kwargs):
        target = str(indexer_id)
        requested.append((target, query, categories))
        if query != "Dune alternate" or (expanded and categories):
            return []
        if target == "2":
            raise TimeoutError("indexer timed out")
        if not timeout_in_request:
            clock.now = 121.0
        return [
            {
                "guid": "partial",
                "indexerId": 1,
                "indexerKey": "test",
                "indexer": "test",
                "title": "Dune alternate.epub",
                "size": 1048576,
                "protocol": "torrent",
            }
        ]

    client = MagicMock(
        indexer_timeout=30,
        get_enabled_indexers_detailed=MagicMock(return_value=[{"id": 1}, {"id": 2}]),
        get_enriched_indexer_ids=MagicMock(return_value=[]),
        get_disabled_indexers=MagicMock(return_value={}),
    )
    client.torznab_search.side_effect = search
    monkeypatch.setattr(source, "_get_client", lambda: client)

    assert [release.title for release in source.search(book, plan)] == ["Dune alternate.epub"]
    assert requested[-1][0] == ("2" if timeout_in_request else "1")
    assert all(query != "Unused alternate" for _, query, _ in requested)
