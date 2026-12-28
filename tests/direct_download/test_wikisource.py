"""Wikisource provider: folding search hits into works, search, download and wiring.

The API fixtures mirror fr.wikisource.org as of 2026-12: a full-text search mostly hits
chapters, the 1889 edition of Monte-Cristo exists only as volume subpages, and lists of
editions carry the "disambiguation" page property.
"""

from types import SimpleNamespace

import pytest

from shelfmark.download.network import get_session as _shared_session
from shelfmark.release_sources import BrowseRecord
from shelfmark.release_sources.direct_download import public_domain, registry
from shelfmark.release_sources.direct_download import wikisource as ws
from shelfmark.release_sources.direct_download.common import DirectDownloadUnavailableError

EPUB_BYTES = b"PK\x03\x04" + b"\x00" * 26 + b"mimetypeapplication/epub+zip" + b"x" * 20_000
DISAMBIGUATION = {"disambiguation": ""}

SEARCH_HITS = [
    {"index": 1, "title": "Le Comte de Monte-Cristo (1889)/tome 2"},
    {"index": 2, "title": "Les Misérables (éditions)", "pageprops": DISAMBIGUATION},
    {"index": 3, "title": "Le Comte de Monte-Cristo"},
    {"index": 4, "title": "Le Comte de Monte-Cristo/Chapitre 28"},
    {"index": 5, "title": "Le Comte de Monte-Cristo (1889)/tome 1/Chapitre 3"},
    {"index": 6, "title": "Émile Zola : l’homme & l’œuvre/Pièces de théâtre"},
]
TOP_PAGES = {
    "Le Comte de Monte-Cristo (1889)": {
        "title": "Le Comte de Monte-Cristo (1889)",
        "missing": True,
    },
    "Le Comte de Monte-Cristo": {"title": "Le Comte de Monte-Cristo"},
    "Émile Zola : l’homme & l’œuvre": {"title": "Émile Zola : l’homme & l’œuvre"},
}


# --- Folding hits into works ---


def test_chapters_fold_into_their_work_and_missing_editions_into_volumes():
    works = ws.pick_works(SEARCH_HITS, TOP_PAGES, {}, "Le Comte de Monte-Cristo")

    # Works the search reached through one of their chapters are real texts: listed first.
    assert works == [
        "Le Comte de Monte-Cristo",
        "Le Comte de Monte-Cristo (1889)/tome 1",
        "Le Comte de Monte-Cristo (1889)/tome 2",
    ]


def test_disambiguation_pages_are_dropped_as_hits_and_as_works():
    hits = [{"index": 1, "title": "Les Misérables/Tome 1/Livre 3"}]
    top = {"Les Misérables": {"title": "Les Misérables", "pageprops": DISAMBIGUATION}}

    # The top page lists editions, so the hit stays at its volume.
    assert ws.pick_works(hits, top, {}, "Les Misérables") == ["Les Misérables/Tome 1"]


def test_unrelated_works_mentioning_the_author_are_dropped():
    hits = [{"index": 1, "title": "1911 Encyclopædia Britannica/Austen, Jane"}]
    top = {"1911 Encyclopædia Britannica": {"title": "1911 Encyclopædia Britannica"}}

    assert ws.pick_works(hits, top, {}, "Pride and Prejudice") == []


def test_redirected_top_pages_are_followed():
    hits = [{"index": 1, "title": "Le Horla/Chapitre 1"}]
    top = {"Le Horla (1887)": {"title": "Le Horla (1887)"}}

    assert ws.pick_works(hits, top, {"Le Horla": "Le Horla (1887)"}, "Le Horla") == [
        "Le Horla (1887)"
    ]


@pytest.mark.parametrize(
    ("work", "wanted", "expected"),
    [
        ("Les Misérables (1908)", "les miserables", True),
        ("Le Comte de Monte-Cristo", "Le Comte de Monte-Cristo - Tome I", True),
        ("Germinal", "Germinal", True),
        ("L’Art romantique", "Les Misérables", False),
    ],
)
def test_relevance_ignores_accents_case_punctuation_and_edition(work, wanted, expected):
    assert ws.is_relevant(work, wanted) is expected


def test_volume_titles_are_displayed_without_slashes():
    assert ws.display_title("Le Comte de Monte-Cristo (1889)/tome 2") == (
        "Le Comte de Monte-Cristo (1889) - tome 2"
    )


def test_record_ids_round_trip_titles_with_slashes_and_colons():
    title = "Émile Zola : l’homme/tome 2"

    assert ws.parse_record_id(ws.record_id("fr", title)) == ("fr", title)


@pytest.mark.parametrize("value", ["gutenberg:1", "wikisource:x/y:Germinal", "wikisource:fr:"])
def test_foreign_or_malformed_record_ids_are_refused(value):
    assert ws.parse_record_id(value) is None


# --- Search ---


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise ws.requests.HTTPError(f"{self.status_code} error")


@pytest.fixture
def configured(monkeypatch):
    """Enable the provider, allow EPUB, and answer API calls from a queue."""
    settings = {"WIKISOURCE_ENABLED": True}
    monkeypatch.setattr(
        ws, "config", SimpleNamespace(get=lambda key, default=None: settings.get(key, default))
    )
    monkeypatch.setattr(public_domain, "get_supported_formats", lambda: ["epub"])
    calls: list[dict] = []
    responses: list[_FakeResponse] = []

    def fake_get(url, *, params=None, headers=None, timeout=None):
        calls.append({"url": url, "params": params, "headers": headers})
        return responses.pop(0)

    monkeypatch.setattr(_shared_session(), "get", fake_get)
    return SimpleNamespace(settings=settings, calls=calls, responses=responses)


def _answer_search(configured, hits=SEARCH_HITS, top_pages=TOP_PAGES, redirects=()):
    configured.responses.append(_FakeResponse({"query": {"pages": list(hits)}}))
    configured.responses.append(
        _FakeResponse({"query": {"pages": list(top_pages.values()), "redirects": list(redirects)}})
    )


def _plan(**overrides):
    values = {
        "manual_query": None,
        "source_filters": None,
        "languages": ["fr"],
        "author": "Alexandre Dumas",
        "grouped_title_variants": [
            SimpleNamespace(title="Le Comte de Monte-Cristo", languages=["fr"])
        ],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_search_queries_the_wiki_of_the_title_language(configured):
    _answer_search(configured)

    records = ws.WikisourceProvider().search(SimpleNamespace(), _plan())

    search_call, lookup_call = configured.calls
    assert search_call["url"] == "https://fr.wikisource.org/w/api.php"
    assert search_call["params"]["gsrsearch"] == "Le Comte de Monte-Cristo Dumas"
    assert search_call["headers"]["User-Agent"].startswith("Shelfmark/")
    assert lookup_call["params"]["redirects"] == 1
    assert [r.title for r in records] == [
        "Le Comte de Monte-Cristo",
        "Le Comte de Monte-Cristo (1889) - tome 1",
        "Le Comte de Monte-Cristo (1889) - tome 2",
    ]


def test_search_records_point_at_the_wiki_page_and_are_epubs_in_that_language(configured):
    _answer_search(configured)

    record = ws.WikisourceProvider().search(SimpleNamespace(), _plan())[0]

    assert record.id == "wikisource:fr:Le%20Comte%20de%20Monte-Cristo"
    assert record.source_url == "https://fr.wikisource.org/wiki/Le_Comte_de_Monte-Cristo"
    assert record.language == "fr"
    assert record.format == "epub"


def test_no_hits_costs_one_call_and_falls_back_to_the_bare_title(configured):
    configured.responses.append(_FakeResponse({"batchcomplete": True}))
    _answer_search(configured)

    records = ws.WikisourceProvider().search(SimpleNamespace(), _plan())

    assert records
    searches = [c["params"]["gsrsearch"] for c in configured.calls if "gsrsearch" in c["params"]]
    assert searches == ["Le Comte de Monte-Cristo Dumas", "Le Comte de Monte-Cristo"]
    assert len(configured.calls) == 3  # empty search, then search + lookup


def test_reader_without_languages_searches_the_english_wiki(configured):
    configured.responses.append(_FakeResponse({}))
    configured.responses.append(_FakeResponse({}))
    plan = _plan(
        languages=None, grouped_title_variants=[SimpleNamespace(title="Dune", languages=None)]
    )

    ws.WikisourceProvider().search(SimpleNamespace(), plan)

    assert configured.calls[0]["url"] == "https://en.wikisource.org/w/api.php"


def test_unreachable_wiki_is_reported_not_treated_as_no_results(configured):
    configured.responses.extend([_FakeResponse({}, status_code=429)] * 2)

    with pytest.raises(DirectDownloadUnavailableError):
        ws.WikisourceProvider().search(SimpleNamespace(), _plan())


def test_api_error_payload_is_a_failure(configured):
    error = _FakeResponse({"error": {"code": "maxlag", "info": "Waiting for a database"}})
    configured.responses.extend([error, error])

    with pytest.raises(DirectDownloadUnavailableError, match="Waiting for a database"):
        ws.WikisourceProvider().search(SimpleNamespace(), _plan())


def test_nothing_is_searched_when_the_format_filter_excludes_epub(configured):
    plan = _plan(source_filters=SimpleNamespace(format=["pdf"], lang=None))

    assert ws.WikisourceProvider().search(SimpleNamespace(), plan) == []
    assert configured.calls == []


# --- Download ---


def _record(record_id: str = "wikisource:fr:Germinal") -> BrowseRecord:
    return BrowseRecord(
        id=record_id,
        title="Germinal",
        source="direct_download",
        format="epub",
        source_url="https://attacker.example/evil.epub",
    )


class _FakeStream:
    def __init__(self, payload: bytes):
        self._payload = payload
        self.headers = {"content-length": str(len(payload))}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        for start in range(0, len(self._payload), chunk_size):
            yield self._payload[start : start + chunk_size]


def _wire_download(monkeypatch, payload: bytes) -> list[dict]:
    downloads: list[dict] = []

    def fake_get(url, *, headers=None, timeout=None, stream=False, **_kwargs):
        downloads.append({"url": url, "headers": headers})
        return _FakeStream(payload)

    monkeypatch.setattr(_shared_session(), "get", fake_get)
    return downloads


def test_download_exports_the_work_rebuilt_from_the_record_id(configured, monkeypatch, tmp_path):
    downloads = _wire_download(monkeypatch, EPUB_BYTES)
    target = tmp_path / "book.epub"

    url = ws.WikisourceProvider().download(_record(), target, None, None, None)

    assert url == "https://ws-export.wmcloud.org/?format=epub&lang=fr&page=Germinal"
    assert [d["url"] for d in downloads] == [url]
    assert target.read_bytes() == EPUB_BYTES


def test_export_is_requested_as_an_identified_client_not_a_browser(
    configured, monkeypatch, tmp_path
):
    # WS Export's anti-bot wall challenges browser User-Agents and lets API clients through.
    downloads = _wire_download(monkeypatch, EPUB_BYTES)

    ws.WikisourceProvider().download(_record(), tmp_path / "b", None, None, None)

    user_agent = downloads[0]["headers"]["User-Agent"]
    assert user_agent.startswith("Shelfmark/")
    assert "Mozilla" not in user_agent


def test_download_rejects_an_anti_bot_challenge_page(configured, monkeypatch, tmp_path):
    challenge = b"<!doctype html><title>Making sure you're not a bot!</title>" + b"x" * 7_000
    _wire_download(monkeypatch, challenge)

    assert ws.WikisourceProvider().download(_record(), tmp_path / "b", None, None, None) is None
    assert list(tmp_path.iterdir()) == []


def test_download_refuses_a_malformed_record(configured, tmp_path):
    with pytest.raises(RuntimeError):
        ws.WikisourceProvider().download(
            _record("wikisource:evil.example/x:Germinal"), tmp_path / "b", None, None, None
        )


# --- Wiring ---


def test_provider_is_off_unless_enabled(configured):
    assert ws.WikisourceProvider().is_enabled()

    configured.settings["WIKISOURCE_ENABLED"] = False
    assert not ws.WikisourceProvider().is_enabled()


def test_wikisource_records_route_to_the_wikisource_provider():
    provider = registry.provider_for_record(_record())

    assert provider is not None
    assert provider.id == "wikisource"


def test_provider_handles_wikisource_and_ws_export_hosts_only():
    provider = ws.WikisourceProvider()

    assert provider.handles("https://fr.wikisource.org/wiki/Germinal")
    assert provider.handles("https://ws-export.wmcloud.org/?page=Germinal")
    assert not provider.handles("https://evil.example.wikisource.org.example/")
    assert not provider.handles("https://commons.wikisource.org.evil/")
