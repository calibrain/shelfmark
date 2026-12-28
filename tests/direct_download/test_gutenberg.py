"""Project Gutenberg provider: OPDS parsing, language queries, download and wiring.

The feed fixture mirrors the live OPDS search feed as of 2026-12: navigation entries
first, then one entry per book whose <id> ends in /ebooks/<number>.opds, with the
language's English name appended to non-English titles.
"""

from types import SimpleNamespace

import pytest

from shelfmark.download.network import get_session as _shared_session
from shelfmark.release_sources import BrowseRecord
from shelfmark.release_sources.direct_download import gutenberg as pg
from shelfmark.release_sources.direct_download import public_domain, registry
from shelfmark.release_sources.direct_download.common import DirectDownloadUnavailableError

FEED = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opds="http://opds-spec.org/">
  <id>https://www.gutenberg.org/ebooks/search.opds/?query=monte+cristo</id>
  <title>Books: monte cristo</title>
  <entry>
    <id>https://www.gutenberg.org/ebooks/search.opds/?query=monte+cristo&amp;sort_order=title</id>
    <title>Sort Alphabetically by Title</title>
  </entry>
  <entry>
    <id>https://www.gutenberg.org/ebooks/17989.opds</id>
    <title>Le comte de Monte-Cristo, Tome I (French)</title>
    <content type="text">Alexandre Dumas and Auguste Maquet</content>
  </entry>
  <entry>
    <id>https://www.gutenberg.org/ebooks/1184.opds</id>
    <title>The Count of Monte Cristo</title>
    <content type="text">Alexandre Dumas</content>
  </entry>
</feed>"""

EPUB_BYTES = b"PK\x03\x04" + b"\x00" * 26 + b"mimetypeapplication/epub+zip" + b"x" * 20_000


class _FakeResponse:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise pg.requests.HTTPError(f"{self.status_code} error")


@pytest.fixture
def configured(monkeypatch):
    """Enable the provider, allow EPUB, and record every API call instead of sending it."""
    settings = {"GUTENBERG_ENABLED": True}
    monkeypatch.setattr(
        pg, "config", SimpleNamespace(get=lambda key, default=None: settings.get(key, default))
    )
    monkeypatch.setattr(public_domain, "get_supported_formats", lambda: ["epub", "pdf"])
    calls: list[dict] = []
    responses: list[_FakeResponse] = []

    def fake_get(url, *, params=None, headers=None, timeout=None):
        calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        return responses.pop(0) if responses else _FakeResponse(FEED)

    monkeypatch.setattr(_shared_session(), "get", fake_get)
    return SimpleNamespace(settings=settings, calls=calls, responses=responses)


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


# --- Parsing ---


def test_feed_parses_to_one_epub_record_per_book_skipping_navigation():
    records = pg.parse_opds_search(FEED)

    assert [r.id for r in records] == ["gutenberg:17989", "gutenberg:1184"]
    assert all(r.format == "epub" and r.source == "direct_download" for r in records)


def test_language_suffix_is_stripped_and_becomes_the_language():
    french, english = pg.parse_opds_search(FEED)

    assert french.title == "Le comte de Monte-Cristo, Tome I"
    assert french.language == "fr"
    assert english.title == "The Count of Monte Cristo"
    assert english.language is None


def test_unknown_parenthesis_is_kept_in_the_title():
    assert pg.split_language_suffix("Poems (Selected)") == ("Poems (Selected)", None)


def test_record_carries_author_cover_and_book_page():
    record = pg.parse_opds_search(FEED)[0]

    assert record.author == "Alexandre Dumas and Auguste Maquet"
    assert record.source_url == "https://www.gutenberg.org/ebooks/17989"
    assert record.preview == "https://www.gutenberg.org/cache/epub/17989/pg17989.cover.medium.jpg"


def test_unreadable_feed_is_reported_as_unavailable():
    with pytest.raises(DirectDownloadUnavailableError):
        pg.parse_opds_search(b"<html>Service unavailable")


# --- Search ---


def test_search_asks_for_the_title_and_surname_in_each_language(configured):
    records = pg.GutenbergProvider().search(SimpleNamespace(), _plan())

    assert len(records) == 2
    assert configured.calls[0]["params"] == {"query": "Le Comte de Monte-Cristo Dumas l.fr"}
    assert configured.calls[0]["headers"]["User-Agent"].startswith("Shelfmark/")


def test_search_falls_back_to_the_bare_title(configured):
    empty = b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
    configured.responses.extend([_FakeResponse(empty), _FakeResponse(FEED)])

    records = pg.GutenbergProvider().search(SimpleNamespace(), _plan())

    assert records
    assert [c["params"]["query"] for c in configured.calls] == [
        "Le Comte de Monte-Cristo Dumas l.fr",
        "Le Comte de Monte-Cristo l.fr",
    ]


def test_search_without_languages_sends_no_language_term(configured):
    plan = _plan(
        languages=None, grouped_title_variants=[SimpleNamespace(title="Dune", languages=None)]
    )

    pg.GutenbergProvider().search(SimpleNamespace(), plan)

    assert configured.calls[0]["params"] == {"query": "Dune Dumas"}


def test_results_found_in_several_languages_are_merged_once(configured):
    plan = _plan(
        languages=["fr", "en"],
        grouped_title_variants=[SimpleNamespace(title="Monte-Cristo", languages=["fr", "en"])],
    )

    records = pg.GutenbergProvider().search(SimpleNamespace(), plan)

    assert [c["params"]["query"] for c in configured.calls] == [
        "Monte-Cristo Dumas l.fr",
        "Monte-Cristo Dumas l.en",
    ]
    assert len(records) == 2


def test_manual_search_is_sent_as_typed(configured):
    pg.GutenbergProvider().search(SimpleNamespace(), _plan(manual_query="dumas mousquetaires"))

    assert configured.calls[0]["params"] == {"query": "dumas mousquetaires l.fr"}


def test_nothing_is_searched_when_epub_is_not_a_supported_format(configured, monkeypatch):
    monkeypatch.setattr(public_domain, "get_supported_formats", lambda: ["pdf"])

    assert pg.GutenbergProvider().search(SimpleNamespace(), _plan()) == []
    assert configured.calls == []


def test_audiobook_searches_are_skipped(configured):
    assert pg.GutenbergProvider().search(SimpleNamespace(), _plan(), content_type="audiobook") == []
    assert configured.calls == []


def test_unreachable_site_is_reported_not_treated_as_no_results(configured):
    configured.responses.append(_FakeResponse(b"", status_code=503))

    with pytest.raises(DirectDownloadUnavailableError):
        pg.GutenbergProvider().search(SimpleNamespace(), _plan())


# --- Download ---


def _record(record_id: str = "gutenberg:17989") -> BrowseRecord:
    return BrowseRecord(
        id=record_id,
        title="Le comte de Monte-Cristo, Tome I",
        source="direct_download",
        format="epub",
        # A stored task's URL is never followed; the provider rebuilds it from the ID.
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
        downloads.append({"url": url, "headers": headers, "stream": stream})
        return _FakeStream(payload)

    monkeypatch.setattr(_shared_session(), "get", fake_get)
    return downloads


def test_download_fetches_the_epub_rebuilt_from_the_book_id(configured, monkeypatch, tmp_path):
    downloads = _wire_download(monkeypatch, EPUB_BYTES)
    target = tmp_path / "book.epub"
    progress: list[float] = []

    url = pg.GutenbergProvider().download(_record(), target, progress.append, None, None)

    assert url == "https://www.gutenberg.org/ebooks/17989.epub3.images"
    assert [d["url"] for d in downloads] == [url]
    assert downloads[0]["stream"] is True
    assert downloads[0]["headers"]["User-Agent"].startswith("Shelfmark/")
    assert target.read_bytes() == EPUB_BYTES
    assert progress[-1] == 100.0


def test_download_rejects_an_html_page_served_as_the_file(configured, monkeypatch, tmp_path):
    _wire_download(monkeypatch, b"<!doctype html>" + b"x" * 20_000)
    target = tmp_path / "book.epub"

    assert pg.GutenbergProvider().download(_record(), target, None, None, None) is None
    assert list(tmp_path.iterdir()) == []  # no book and no leftover .part file


def test_download_gives_up_on_an_oversized_file(configured, monkeypatch, tmp_path):
    monkeypatch.setattr(public_domain, "MAX_EPUB_SIZE", 15_000)
    _wire_download(monkeypatch, EPUB_BYTES)

    assert pg.GutenbergProvider().download(_record(), tmp_path / "b", None, None, None) is None
    assert list(tmp_path.iterdir()) == []


def test_download_refuses_a_record_that_is_not_a_gutenberg_id(configured, tmp_path):
    with pytest.raises(RuntimeError):
        pg.GutenbergProvider().download(_record("gutenberg:../x"), tmp_path / "b", None, None, None)


def test_cancelled_download_fetches_nothing(configured, monkeypatch, tmp_path):
    from threading import Event

    downloads = _wire_download(monkeypatch, EPUB_BYTES)
    cancel = Event()
    cancel.set()

    assert pg.GutenbergProvider().download(_record(), tmp_path / "b", None, cancel, None) is None
    assert downloads == []


# --- Wiring ---


def test_provider_is_off_unless_enabled(configured):
    assert pg.GutenbergProvider().is_enabled()

    configured.settings["GUTENBERG_ENABLED"] = False
    assert not pg.GutenbergProvider().is_enabled()


def test_gutenberg_records_route_to_the_gutenberg_provider():
    provider = registry.provider_for_record(_record())

    assert provider is not None
    assert provider.id == "gutenberg"


def test_provider_handles_only_gutenberg_hosts():
    provider = pg.GutenbergProvider()

    assert provider.handles("https://www.gutenberg.org/ebooks/17989")
    assert not provider.handles("https://gutenberg.org.example/ebooks/1")
