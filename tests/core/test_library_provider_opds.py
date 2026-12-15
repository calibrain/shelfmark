"""Tests for the OPDS library provider."""

from __future__ import annotations

import gzip
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from defusedxml import ElementTree as DefusedElementTree

from shelfmark.core import library_index
from shelfmark.core.library_providers import opds
from shelfmark.metadata_providers import BookMetadata

pytestmark = pytest.mark.usefixtures("config")

BASE = "http://grimmory-server:6060/api/v1/opds"


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Settings the provider reads, starting empty."""
    values: dict[str, Any] = {}
    monkeypatch.setattr(
        opds.app_config,
        "get",
        lambda key, default=None, user_id=None: values.get(key, default),
    )
    monkeypatch.setattr(library_index, "_cache", {})
    values["LIBRARY_CHECK_OPDS_ENABLED"] = True
    values["OPDS_URL"] = BASE
    return values


class _Raw:
    """The streamed body, handed out a chunk at a time as urllib3's ``read1`` does."""

    def __init__(self, body: bytes, chunk: int | None = None) -> None:
        self._body = body
        self._chunk = chunk
        self.reads = 0

    def read1(self, amt: int = -1, decode_content: bool = True) -> bytes:
        size = min(amt, self._chunk or amt)
        data, self._body = self._body[:size], self._body[size:]
        self.reads += 1
        return data


class _Response:
    def __init__(
        self,
        body: str | bytes = "",
        content_type: str = "application/atom+xml",
        status: int = 200,
        headers: dict[str, str] | None = None,
        chunk: int | None = None,
    ) -> None:
        self.content = body.encode() if isinstance(body, str) else body
        self.headers = {"Content-Type": content_type, **(headers or {})}
        self.status_code = status
        self.url = ""
        self.chunk = chunk
        self.raw = _Raw(self.content, chunk)
        self.closed = False

    @property
    def is_redirect(self) -> bool:
        return self.status_code in (301, 302, 303, 307, 308) and "Location" in self.headers

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self) -> None:
        self.closed = True


class _Session:
    """Answers only the feeds a test hands it; any other URL is a 404 page."""

    def __init__(self, feeds: dict[str, _Response | str]) -> None:
        self.feeds = {
            url: body if isinstance(body, _Response) else _Response(body)
            for url, body in feeds.items()
        }
        self.calls: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.closed = False

    def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append(url)
        self.requests.append(kwargs)
        response = self.feeds.get(url) or _Response(
            "<html><body>gone</body></html>", "text/html", 404
        )
        response.url = url
        response.raw = _Raw(response.content, response.chunk)  # each request reads it afresh
        return response

    def close(self) -> None:
        self.closed = True


def _install(monkeypatch: pytest.MonkeyPatch, feeds: dict[str, _Response | str]) -> _Session:
    session = _Session(feeds)
    monkeypatch.setattr(opds, "_session", lambda _config: session)
    return session


def _acquisition(
    rel: str = "http://opds-spec.org/acquisition",
    type_: str = "application/epub+zip",
    href: str = "/download/1.epub",
    indirect: str = "",
) -> str:
    return f'<link rel="{rel}" type="{type_}" href="{href}">{indirect}</link>'


def _indirect(*types: str) -> str:
    return "".join(f'<opds:indirectAcquisition type="{value}"/>' for value in types)


def _book(
    title: str,
    author: str = "",
    *,
    identifier: str = "",
    calibre_series: str = "",
    entry_id: str = "",
    acquisitions: str = "",
) -> str:
    parts = [f"<title>{title}</title>"]
    if author:
        parts.append(f"<author><name>{author}</name></author>")
    if entry_id:
        parts.append(f"<id>{entry_id}</id>")
    if identifier:
        parts.append(f"<dc:identifier>{identifier}</dc:identifier>")
    if calibre_series:
        parts.append(f"<calibre:series>{calibre_series}</calibre:series>")
    parts.append(acquisitions)
    return f"<entry>{''.join(parts)}</entry>"


def _feed(entries: str = "", links: str = "", total: int | None = None) -> str:
    totals = (
        f'<opensearch:TotalResults xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">'
        f"{total}</opensearch:TotalResults>"
        if total is not None
        else ""
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom"'
        ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
        ' xmlns:opds="http://opds-spec.org/2010/catalog"'
        ' xmlns:calibre="http://calibre.kovidgoyal.net/2009/metadata">'
        f"<title>Catalog</title>{totals}{links}{entries}</feed>"
    )


def _entry_xml(xml: str) -> Any:
    """The ``<entry>`` of a one-entry feed, as a parsed element."""
    root = DefusedElementTree.fromstring(_feed(entries=xml))
    return next(child for child in reversed(list(root)) if opds._local(child.tag) == "entry")


def _searching(title: str, author: str = "James Patterson", **fields: Any) -> BookMetadata:
    return BookMetadata(
        provider="hardcover",
        provider_id="1",
        title=title,
        authors=[author],
        search_title=title,
        search_author=author,
        **fields,
    )


# --- what an entry becomes -------------------------------------------------------------------


def test_an_epub_with_an_isbn_is_matched_by_that_isbn() -> None:
    entry = opds._index_entry(
        _entry_xml(
            _book(
                "Kiss the Girls",
                "James Patterson",
                identifier="urn:isbn:978-0-316-69324-1",
                acquisitions=_acquisition(),
            )
        ),
        True,
    )[1]

    assert "9780316693241" in entry.isbns
    assert (
        library_index.match_entries(_searching("Anything at all", isbn_13="9780316693241"), [entry])
        == "owned"
    )


def test_an_isbn10_is_indexed_in_both_forms() -> None:
    _kind, entry = opds._index_entry(
        _entry_xml(
            _book("Carl", "Matt Dinniman", identifier="059382024X", acquisitions=_acquisition())
        ),
        True,
    )

    assert entry.isbns == {"059382024X", "9780593820247"}


def test_an_identifier_that_is_not_an_isbn_is_not_an_isbn() -> None:
    _kind, entry = opds._index_entry(
        _entry_xml(
            _book(
                "Carl",
                "Matt Dinniman",
                identifier="urn:uuid:9f765b9b-c72f-423a-8d6d-152210d5a8d8",
                acquisitions=_acquisition(),
            )
        ),
        True,
    )

    assert entry.isbns == frozenset()


def test_the_author_and_series_words_are_context_not_title() -> None:
    """The shelf spells the series into the title; the book is still the one being searched."""
    _kind, entry = opds._index_entry(
        _entry_xml(
            _book(
                "Alex Cross 02: Kiss the Girls",
                "James Patterson",
                calibre_series="Alex Cross #2",
                acquisitions=_acquisition(),
            )
        ),
        True,
    )

    assert library_index.match_entries(_searching("Kiss the Girls"), [entry]) == "owned"
    assert library_index.match_entries(_searching("Kiss the Girls: Alex Cross"), [entry]) == "owned"


def test_a_sibling_of_the_series_is_not_the_book_being_searched() -> None:
    _kind, entry = opds._index_entry(
        _entry_xml(
            _book(
                "Alex Cross 03: Double Cross",
                "James Patterson",
                calibre_series="Alex Cross #3",
                acquisitions=_acquisition(),
            )
        ),
        True,
    )

    assert library_index.match_entries(_searching("Kiss the Girls"), [entry]) is None


def test_an_omnibus_answers_collection_rather_than_owned() -> None:
    _kind, entry = opds._index_entry(
        _entry_xml(
            _book(
                "The Alexandria Press Omnibus",
                "James Patterson",
                calibre_series="Alex Cross",
                acquisitions=_acquisition(),
            )
        ),
        True,
    )

    assert library_index.match_entries(_searching("Kiss the Girls"), [entry]) is None
    _kind, box = opds._index_entry(
        _entry_xml(_book("Kiss the Girls Box Set", "James Patterson", acquisitions=_acquisition())),
        True,
    )

    assert library_index.match_entries(_searching("Kiss the Girls"), [box]) == "collection"


def test_an_entry_with_no_title_and_no_identifier_is_not_a_book() -> None:
    assert opds._index_entry(_entry_xml("<entry><summary>nothing</summary></entry>"), True) == (
        "empty",
        None,
    )


# --- which entries count as an owned ebook ---------------------------------------------------


_ZIP = {"type_": "application/zip", "href": "/download/1.zip"}


@pytest.mark.parametrize(
    ("acquisitions", "kind"),
    [
        pytest.param(
            _acquisition(type_="audio/mpeg", href="/download/1.mp3"), "audio", id="audio only"
        ),
        pytest.param(
            _acquisition(type_="audio/x-ms-wma", href="/download/1"),
            "audio",
            id="any audio type is audio",
        ),
        pytest.param(
            _acquisition(type_="audio/mpeg", href="/download/1.mp3")
            + _acquisition(type_="application/epub+zip", href="/download/1.epub"),
            "ebook",
            id="read-along epub with its narration",
        ),
        pytest.param(
            _acquisition(type_="application/octet-stream", href="/f/978/kiss.epub"),
            "ebook",
            id="named only by its href suffix",
        ),
        pytest.param(
            _acquisition(**_ZIP, indirect=_indirect("application/epub+zip")),
            "ebook",
            id="container counts by what is inside it",
        ),
        pytest.param(
            _acquisition(**_ZIP, indirect=_indirect("audio/mpeg")),
            "audio",
            id="container of audio files is an audiobook",
        ),
        pytest.param(
            _acquisition(**_ZIP, indirect=_indirect("audio/mpeg", "application/epub+zip")),
            "ebook",
            id="container of an ebook and its narration",
        ),
        pytest.param(
            _acquisition(
                rel="http://opds-spec.org/acquisition/buy",
                type_="text/html",
                href="/shop/1",
                indirect=(
                    '<opds:indirectAcquisition type="application/zip">'
                    '<opds:indirectAcquisition type="audio/mpeg"/>'
                    "</opds:indirectAcquisition>"
                ),
            ),
            "audio",
            id="nested containers count by the innermost type",
        ),
        pytest.param(
            _acquisition(type_="application/zip", href="/download/1"),
            "unknown",
            id="format shelfmark does not know",
        ),
        pytest.param(
            _acquisition(
                rel="http://opds-spec.org/acquisition/sample",
                type_="application/epub+zip",
                href="/sample.epub",
            ),
            "sample",
            id="a sample is not owning the book",
        ),
    ],
)
def test_what_an_entry_hands_over_decides_whether_it_is_an_owned_ebook(
    acquisitions: str, kind: str
) -> None:
    element = _entry_xml(_book("Kiss the Girls", "James Patterson", acquisitions=acquisitions))

    found, entry = opds._index_entry(element, True)

    assert found == kind
    assert (entry is None) == (kind in {"audio", "sample"})


def test_a_feed_that_lists_books_makes_an_untyped_entry_count() -> None:
    """A server answering no usable MIME type is read as its feed says, not as empty."""
    untyped = _entry_xml(
        _book(
            "Kiss the Girls",
            "James Patterson",
            acquisitions=_acquisition(type_="application/octet-stream", href="/f/1"),
        )
    )

    assert opds._index_entry(untyped, True)[0] == "unknown"
    # A link that hands over the book is enough on its own; an entry with nothing at all is
    # only trusted when the feed around it does list book files.
    assert opds._index_entry(untyped, False)[0] == "unknown"
    bare = _entry_xml(_book("Kiss the Girls", "James Patterson"))
    assert opds._index_entry(bare, False) == ("empty", None)
    assert opds._index_entry(bare, True)[0] == "unknown"


# --- the walk --------------------------------------------------------------------------------


def test_the_walk_reads_the_catalog_and_its_pages_then_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page_two = _feed(
        entries=_book("Cross", "James Patterson", acquisitions=_acquisition()),
        links='<link rel="next" href="/opds?page=3"/>',
    )
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links='<link rel="next" href="/opds?page=2"/>',
            ),
            "http://grimmory-server:6060/opds?page=2": page_two,
            "http://grimmory-server:6060/opds?page=3": _feed(
                entries=_book("Double Cross", "James Patterson", acquisitions=_acquisition())
            ),
        },
    )

    entries = opds._crawl(opds._config()).entries

    assert {token for entry in entries for token in entry.title_tokens} == {
        "kiss",
        "the",
        "girls",
        "cross",
        "double",
    }
    assert session.calls == [
        BASE,
        "http://grimmory-server:6060/opds?page=2",
        "http://grimmory-server:6060/opds?page=3",
    ]


def test_a_server_ignoring_its_page_parameter_is_walked_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _feed(
        entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
        links='<link rel="next" href="/api/v1/opds?page=2"/>',
    )
    # Every page answers with the same books, so the walk must not follow it forever.
    same = _feed(
        entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
        links='<link rel="next" href="/api/v1/opds?page=3"/>',
    )
    session = _install(monkeypatch, {BASE: first, f"{BASE}?page=2": same})

    entries = opds._crawl(opds._config()).entries

    assert len(entries) == 1
    assert session.calls == [BASE, f"{BASE}?page=2"]


def test_a_page_chain_that_lists_its_reported_count_is_walked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links='<link rel="next" href="/api/v1/opds?page=2"/>',
                total=2,
            ),
            f"{BASE}?page=2": _feed(
                entries=_book("Cross", "James Patterson", acquisitions=_acquisition()), total=2
            ),
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 2


def test_a_count_that_drops_during_a_page_chain_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shrinking total means the pages no longer describe one list."""
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links='<link rel="next" href="/api/v1/opds?page=2"/>',
                total=4,
            ),
            f"{BASE}?page=2": _feed(
                entries=_book("Cross", "James Patterson", acquisitions=_acquisition()), total=2
            ),
        },
    )

    with pytest.raises(ValueError, match="earlier page reported 4"):
        opds._crawl(opds._config())


def test_a_page_chain_that_stops_short_of_its_reported_count_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Half a paged feed is a partial shelf, so the read fails."""
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links='<link rel="next" href="/api/v1/opds?page=2"/>',
                total=5,
            ),
            f"{BASE}?page=2": _feed(
                entries=_book("Cross", "James Patterson", acquisitions=_acquisition()), total=5
            ),
        },
    )

    with pytest.raises(ValueError, match="list 2 different books of the 5"):
        opds._crawl(opds._config())


def test_a_single_page_short_of_its_reported_count_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                total=2,
            )
        },
    )

    with pytest.raises(ValueError, match="list 1 different books of the 2"):
        opds._crawl(opds._config())


def test_overlapping_pages_that_add_up_to_the_reported_count_still_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Grimmory before v3.6.0: pages overlap, so four entries hold only three books."""

    def page(*numbers: int, total: int = 4) -> str:
        return "".join(
            _book(
                f"Book {number}",
                "James Patterson",
                entry_id=f"urn:booklore:book:{number}",
                acquisitions=_acquisition(href=f"/download/{number}.epub"),
            )
            for number in numbers
        )

    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=page(1, 2),
                links='<link rel="next" type="application/atom+xml" href="/api/v1/opds?page=2"/>',
                total=4,
            ),
            f"{BASE}?page=2": _feed(entries=page(2, 3), total=4),
        },
    )

    with pytest.raises(ValueError, match="list 3 different books of the 4"):
        opds._crawl(opds._config())


def test_a_server_ignoring_its_page_parameter_short_of_its_count_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dropping the repeated page is only safe when the feed had no more books to report."""
    page = _feed(
        entries=(
            _book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            + _book("Cross", "James Patterson", acquisitions=_acquisition(href="/download/2.epub"))
        ),
        links='<link rel="next" href="/api/v1/opds?page=2"/>',
        total=4,
    )
    _install(monkeypatch, {BASE: page, f"{BASE}?page=2": page})

    with pytest.raises(ValueError, match="list 2 different books of the 4"):
        opds._crawl(opds._config())


def test_a_server_ignoring_its_page_parameter_is_read_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A typed next link is the page chain's, not another feed to start a chain from."""
    book = _book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
    pages = {
        (f"{BASE}?page={number}" if number > 1 else BASE): _feed(
            entries=book,
            links=f'<link rel="next" type="application/atom+xml" href="/api/v1/opds?page={number + 1}"/>',
        )
        for number in range(1, 10)
    }
    session = _install(monkeypatch, pages)

    assert len(opds._crawl(opds._config()).entries) == 1
    assert session.calls == [BASE, f"{BASE}?page=2"]


def test_a_next_link_to_a_single_entry_is_not_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links=(
                    '<link rel="next" type="application/atom+xml;type=entry;profile=opds-catalog"'
                    ' href="/api/v1/opds/book/1"/>'
                ),
            ),
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 1
    assert session.calls == [BASE]


def test_entry_ids_differing_only_in_case_are_two_books(monkeypatch: pytest.MonkeyPatch) -> None:
    """Atom compares ids character by character."""
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=(
                    _book(
                        "Kiss the Girls",
                        "James Patterson",
                        entry_id="urn:book:A",
                        acquisitions=_acquisition(),
                    )
                    + _book(
                        "Cross",
                        "James Patterson",
                        entry_id="urn:book:a",
                        acquisitions=_acquisition(href="/download/2.epub"),
                    )
                ),
                total=2,
            )
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 2


def test_a_later_page_of_a_navigation_feed_is_still_walked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Page two of a series list adds no book itself; the series it links still hold some."""
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                links=(
                    '<link rel="subsection" type="application/atom+xml" href="/series/1"/>'
                    '<link rel="next" href="/api/v1/opds?page=2"/>'
                )
            ),
            f"{BASE}?page=2": _feed(
                links='<link rel="subsection" type="application/atom+xml" href="/series/2"/>'
            ),
            "http://grimmory-server:6060/series/1": _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            ),
            "http://grimmory-server:6060/series/2": _feed(
                entries=_book("Along Came a Spider", "James Patterson", acquisitions=_acquisition())
            ),
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 2
    assert "http://grimmory-server:6060/series/2" in session.calls


def test_a_page_of_audiobooks_does_not_end_the_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    audio = _acquisition(type_="audio/mpeg", href="/1.mp3")
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links='<link rel="next" href="/api/v1/opds?page=2"/>',
            ),
            f"{BASE}?page=2": _feed(
                entries=_book("Cross", "James Patterson", acquisitions=audio),
                links='<link rel="next" href="/api/v1/opds?page=3"/>',
            ),
            f"{BASE}?page=3": _feed(
                entries=_book("Double Cross", "James Patterson", acquisitions=_acquisition())
            ),
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 2


def test_a_relative_href_is_resolved_against_the_feed_it_came_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    book = _book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
    session = _install(
        monkeypatch,
        {
            f"{BASE}/sub/all.xml": _feed(entries=book, links='<link rel="next" href="page2.xml"/>'),
            f"{BASE}/sub/page2.xml": _feed(
                entries=_book("Cross", "James Patterson", acquisitions=_acquisition())
            ),
        },
    )

    entries = opds._crawl(opds._config({"OPDS_FEED_PATHS": "sub/all.xml"})).entries

    assert len(entries) == 2
    assert session.calls == [f"{BASE}/sub/all.xml", f"{BASE}/sub/page2.xml"]


def test_an_untyped_link_is_never_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    """An untyped download or alternate link may be the book file or a web page, not a feed."""
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links=(
                    '<link rel="download" href="/books/1"/><link rel="alternate" href="/web/1"/>'
                ),
            )
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 1
    assert session.calls == [BASE]


@pytest.mark.parametrize(
    ("overrides", "links", "refused"),
    [
        (
            {},
            '<link rel="subsection" type="application/atom+xml" href="http://evil.example/f"/>',
            "http://evil.example/f",
        ),
        ({"OPDS_FEED_PATHS": "http://evil.example/f"}, "", "http://evil.example/f"),
        ({"OPDS_FEED_PATHS": "//evil.example/f"}, "", "http://evil.example/f"),
        (
            {},
            '<link rel="next" href="https://grimmory-server:6060/api/v1/opds?page=2"/>',
            "https://grimmory-server:6060/api/v1/opds?page=2",
        ),
    ],
)
def test_a_feed_on_another_address_fails_rather_than_receiving_the_credentials(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str], links: str, refused: str
) -> None:
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links=links,
            )
        },
    )

    with pytest.raises(ValueError, match="not on the OPDS URL's address") as raised:
        opds._crawl(opds._config({"OPDS_TOKEN": "t0ken", **overrides}))
    # The message names both addresses: a feed that differs only in scheme or port would
    # otherwise read as the catalog's own host refusing itself (found on a live Grimmory).
    assert refused in str(raised.value)
    assert BASE in str(raised.value)
    assert all(call.startswith("http://grimmory-server:6060/") for call in session.calls)


@pytest.mark.parametrize("rel", ["download", "buy", "borrow", "subscribe", "acquisition"])
def test_an_acquisition_link_typed_as_a_feed_is_never_followed(
    monkeypatch: pytest.MonkeyPatch, rel: str
) -> None:
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book(
                    "Kiss the Girls",
                    "James Patterson",
                    acquisitions=(
                        _acquisition()
                        + f'<link rel="{rel}" type="application/atom+xml" href="/shop/1"/>'
                    ),
                )
            )
        },
    )

    opds._crawl(opds._config())

    assert session.calls == [BASE]


def test_a_related_feed_is_walked_and_is_not_a_book_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rel="related" feed is another catalog page (COPS links a book's author feed so)."""
    related = '<link rel="related" type="application/atom+xml;profile=opds-catalog" href="/a/1"/>'
    session = _install(
        monkeypatch,
        {
            BASE: _feed(entries=f"<entry><title>James Patterson</title>{related}</entry>"),
            "http://grimmory-server:6060/a/1": _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            ),
        },
    )

    crawl = opds._crawl(opds._config())

    assert session.calls == [BASE, "http://grimmory-server:6060/a/1"]
    assert len(crawl.entries) == 1
    assert crawl.not_books == 1


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("OPDS_URL", "http://reader:s3cret@grimmory-server:6060/api/v1/opds"),
        ("OPDS_FEED_PATHS", "http://reader:s3cret@grimmory-server:6060/api/v1/opds/all"),
        ("OPDS_FEED_PATHS", "//reader:s3cret@evil.example/f"),
    ],
)
def test_credentials_in_the_settings_are_refused_without_echoing_them(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any], key: str, value: str
) -> None:
    session = _install(monkeypatch, {})
    config[key] = value

    result = opds.check_connection()

    assert result["success"] is False
    assert "own fields" in result["message"]
    assert "s3cret" not in result["message"]
    assert session.calls == []


_BOOK = _book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())


def _linking(rel: str, href: str) -> str:
    return _feed(
        entries=_BOOK, links=f'<link rel="{rel}" type="application/atom+xml" href="{href}"/>'
    )


@pytest.mark.parametrize(
    ("feeds", "shown"),
    [
        ({BASE: _linking("subsection", "http://u:s3cret@evil.example/f")}, "http://evil.example/f"),
        ({BASE: _linking("next", "http://u:s3cret@evil.example/f")}, "http://evil.example/f"),
        (
            {
                BASE: _Response(
                    "", "text/html", 302, headers={"Location": "//u:s3cret@evil.example/f"}
                )
            },
            "http://evil.example/f",
        ),
        (
            {
                BASE: _Response(
                    '<html><head><link rel="alternate" type="application/atom+xml"'
                    ' href="http://u:s3cret@evil.example/f"/></head></html>',
                    "text/html",
                )
            },
            "http://evil.example/f",
        ),
        (
            {
                BASE: _linking("subsection", "http://u:s3cret@grimmory-server:6060/more"),
                "http://grimmory-server:6060/more": _feed(),
            },
            "from 2 feed(s)",
        ),
    ],
    ids=["feed link", "next page", "redirect", "web page", "same address"],
)
def test_a_password_in_a_url_from_the_server_is_neither_shown_nor_sent(
    monkeypatch: pytest.MonkeyPatch, feeds: dict[str, _Response | str], shown: str
) -> None:
    """A password in a server's URL is never shown or sent; the configured one is sent."""
    session = _install(monkeypatch, feeds)

    result = opds.check_connection()

    assert shown in result["message"]
    assert "s3cret" not in result["message"]
    assert not any("s3cret" in call for call in session.calls)


def test_a_redirect_on_the_catalog_address_is_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    moved = f"{BASE}/"
    session = _install(
        monkeypatch,
        {
            BASE: _Response("", "text/html", 301, headers={"Location": "/api/v1/opds/"}),
            moved: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links='<link rel="subsection" type="application/atom+xml" href="sub"/>',
            ),
            f"{BASE}/sub": _feed(),
        },
    )

    opds._crawl(opds._config())

    # The relative href resolves against where the feed was served from after the redirect.
    assert session.calls == [BASE, moved, f"{BASE}/sub"]
    assert all(r["allow_redirects"] is False and r["stream"] is True for r in session.requests)


def test_a_redirect_body_is_not_read(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    """requests reads a redirect's body even with allow_redirects off; the size cap must hold."""
    redirect_body = 64 * 1024 * 1024
    sent = [0]
    done = threading.Event()
    feed = _feed(entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()))

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/feed":
                body = feed.encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/atom+xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(302)
            self.send_header("Location", "/feed")
            self.send_header("Content-Length", str(redirect_body))
            self.end_headers()
            chunk = b"x" * 65536
            try:
                while sent[0] < redirect_body:
                    self.wfile.write(chunk)
                    sent[0] += len(chunk)
            except OSError:
                pass
            finally:
                done.set()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(opds, "_MAX_FEED_BYTES", 1024 * 1024)
    config["OPDS_URL"] = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        crawl = opds._crawl(opds._config())
        done.wait(timeout=5)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert len(crawl.entries) == 1
    assert sent[0] < redirect_body


def test_a_redirect_to_another_address_fails_before_it_is_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _install(
        monkeypatch,
        {
            BASE: _Response(
                "", "text/html", 302, headers={"Location": "http://169.254.169.254/latest"}
            ),
        },
    )

    with pytest.raises(ValueError, match="redirects to http://169.254.169.254/latest"):
        opds._crawl(opds._config())
    assert session.calls == [BASE]


def test_a_redirect_loop_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _install(
        monkeypatch,
        {BASE: _Response("", "text/html", 302, headers={"Location": "/api/v1/opds"})},
    )

    with pytest.raises(ValueError, match="redirects more than"):
        opds._crawl(opds._config())
    assert len(session.calls) == opds._MAX_REDIRECTS + 1


def test_a_feed_streaming_past_the_size_limit_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that sends no length, or a wrong one, is stopped by what arrives."""
    monkeypatch.setattr(opds, "_MAX_FEED_BYTES", 1000)
    body = _feed(entries=_book("x" * 2000, "James Patterson", acquisitions=_acquisition()))
    session = _install(monkeypatch, {BASE: _Response(body, chunk=100)})

    with pytest.raises(ValueError, match="is larger than"):
        opds._crawl(opds._config())
    assert session.feeds[BASE].raw.reads <= 11
    assert session.feeds[BASE].closed


_FEED_BYTES = _feed(
    entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
).encode()


def _head(*extra: str, length: int = len(_FEED_BYTES)) -> bytes:
    lines = ["HTTP/1.1 200 OK", "Content-Type: application/atom+xml", f"Content-Length: {length}"]
    return "\r\n".join([*lines, *extra, "", ""]).encode()


_GZIPPED = gzip.compress(_FEED_BYTES)


@pytest.mark.parametrize(
    ("chunks", "gap"),
    [
        ([b"HTTP/1.1 200 OK\r\nContent-Type: application/atom+xml\r\n"], 10),
        ([_head() + _FEED_BYTES[:100]], 10),
        ([_head("Connection: close") + _FEED_BYTES[:100]], 10),
        ([_head("Content-Encoding: gzip", length=len(_GZIPPED)) + _GZIPPED[:5]], 10),
        ([_head(), *(_FEED_BYTES[i : i + 1] for i in range(len(_FEED_BYTES)))], 0.05),
    ],
    ids=["headers", "body", "body, Connection: close", "gzip header", "trickling body"],
)
def test_a_read_ends_at_the_time_budget_wherever_the_server_stalls(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any], chunks: list[bytes], gap: float
) -> None:
    """The budget ends the read wherever the server stalls it."""
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def do_GET(self) -> None:
            for chunk in chunks:
                self.wfile.write(chunk)
                if release.wait(gap):
                    return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(opds, "_MAX_CRAWL_SECONDS", 1)
    config["OPDS_URL"] = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        started = time.monotonic()
        with pytest.raises(ValueError, match="took more than 1s"):
            opds._crawl(opds._config())
        elapsed = time.monotonic() - started
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    # A socket timeout cut short would end it early; a missed deadline would end it late.
    assert 1 <= elapsed < 1.5


def _watch_walk(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Cut the time budget to 0.2 s; the event is set when the walk thread ends."""
    finished = threading.Event()
    real_run = opds._Walk.run

    def run(walk: opds._Walk) -> None:
        try:
            real_run(walk)
        finally:
            finished.set()

    monkeypatch.setattr(opds._Walk, "run", run)
    monkeypatch.setattr(opds, "_MAX_CRAWL_SECONDS", 0.2)
    return finished


def test_an_abandoned_walk_requests_nothing_more(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links='<link rel="subsection" type="application/atom+xml" href="/more"/>',
            ),
            "http://grimmory-server:6060/more": _feed(),
        },
    )
    real_get = session.get

    def slow_get(url: str, **kwargs: Any) -> _Response:
        release.wait(5)  # the first answer comes after the deadline
        return real_get(url, **kwargs)

    session.get = slow_get  # type: ignore[method-assign]
    finished = _watch_walk(monkeypatch)

    with pytest.raises(ValueError, match="took more than"):
        opds._crawl(opds._config())
    release.set()

    assert finished.wait(5)
    assert session.calls == [BASE]


@pytest.mark.parametrize(("stall", "reads"), [("headers", 0), ("body", 1)])
def test_an_abandoned_walk_closes_the_answer_unread(
    monkeypatch: pytest.MonkeyPatch, stall: str, reads: int
) -> None:
    """The walk closes an answer that arrives after the deadline and reads no more of it."""
    release = threading.Event()
    response = _Response(_FEED_BYTES)

    class StalledRaw(_Raw):
        def read1(self, amt: int = -1, decode_content: bool = True) -> bytes:
            if stall == "body" and not self.reads:
                release.wait(5)
            return super().read1(amt, decode_content)

    class StalledSession:
        def get(self, url: str, **_kwargs: Any) -> _Response:
            if stall == "headers":
                release.wait(5)
            response.url = url
            return response

        def close(self) -> None:
            pass

    response.raw = StalledRaw(response.content, chunk=16)
    monkeypatch.setattr(opds, "_session", lambda _config: StalledSession())
    finished = _watch_walk(monkeypatch)

    with pytest.raises(ValueError, match="took more than"):
        opds._crawl(opds._config())
    release.set()

    assert finished.wait(5)
    assert response.raw.reads == reads
    assert response.closed


_STALLED_SERVER_UNDER_GEVENT = """
from gevent import monkey

monkey.patch_all()

import gzip
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from shelfmark.core.library_providers import opds

FEED = b"<feed xmlns='http://www.w3.org/2005/Atom'>" + b" " * 4096 + b"</feed>"
GZIPPED = gzip.compress(FEED)
OK = b"HTTP/1.1 200 OK\\r\\nContent-Type: application/atom+xml\\r\\n"
STALLS = {
    "headers": OK,
    "body": OK + b"Content-Length: %d\\r\\n\\r\\n" % len(FEED) + FEED[:100],
    "body, Connection: close": OK + b"Connection: close\\r\\n\\r\\n" + FEED[:100],
    "gzip header": OK
    + b"Content-Encoding: gzip\\r\\nContent-Length: %d\\r\\n\\r\\n" % len(GZIPPED)
    + GZIPPED[:5],
    "name lookup": OK,
}
connected = threading.Event()
hung_up = threading.Event()
getaddrinfo = socket.getaddrinfo


def slow_lookup(*args, **kwargs):
    try:
        time.sleep(10)
    except OSError:  # as the DNS failover does, before it tries another resolver
        pass
    return getaddrinfo(*args, **kwargs)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path == "/warm-up":
            self.send_error(404)
            return
        connected.set()
        self.wfile.write(STALLS[self.path.lstrip("/").replace("%20", " ")])
        self.connection.settimeout(10)
        try:
            self.connection.recv(1)  # returns once the client closes its end
        except TimeoutError:
            return
        except ConnectionError:
            pass
        hung_up.set()


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
opds._MAX_CRAWL_SECONDS = 0.5
base = f"http://127.0.0.1:{server.server_address[1]}"
try:
    opds._crawl(opds._Config(True, f"{base}/warm-up", "", "", "", ()))  # the first read is slow
except Exception:
    pass

for stall in STALLS:
    connected.clear()
    hung_up.clear()
    socket.getaddrinfo = slow_lookup if stall == "name lookup" else getaddrinfo
    started = time.monotonic()
    try:
        opds._crawl(opds._Config(True, f"{base}/{stall.replace(' ', '%20')}", "", "", "", ()))
    except ValueError as exc:
        assert "took more than" in str(exc), (stall, exc)
    else:
        raise AssertionError(f"{stall}: the read did not fail")
    assert time.monotonic() - started < 1, f"{stall}: the caller waited past the deadline"
    walks = [thread for thread in threading.enumerate() if thread.name == "opds-walk"]
    for thread in walks:
        thread.join(1)
    assert not any(thread.is_alive() for thread in walks), f"{stall}: the walk went on"
    if stall == "name lookup":
        assert not connected.is_set(), "the walk connected after the deadline"
    else:
        assert hung_up.wait(1), f"{stall}: the connection outlived the deadline"
"""


def test_under_gevent_the_deadline_ends_a_stalled_read_and_closes_its_connection() -> None:
    """The server runs under gevent, where the deadline ends a wait on the network at once.

    A server stalls each part of an answer for ten seconds, and so does a name lookup that
    retries on ``OSError``. The walk must hang up and end within a second of the deadline,
    long before the socket timeout.
    """
    pytest.importorskip("gevent")

    completed = subprocess.run(
        [sys.executable, "-c", _STALLED_SERVER_UNDER_GEVENT],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_an_error_inside_the_walk_is_reported_as_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    """A timeout inside the walk is reported as itself, not as the budget running out."""

    def read_catalog(_walk: opds._Walk) -> None:
        raise TimeoutError("socket timed out")

    monkeypatch.setattr(opds._Walk, "read_catalog", read_catalog)

    with pytest.raises(TimeoutError, match="socket timed out"):
        opds._crawl(opds._config())


def test_the_walk_closes_its_session_however_it_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _install(monkeypatch, {BASE: _feed(entries=_BOOK)})
    opds._crawl(opds._config())
    assert session.closed

    session = _install(monkeypatch, {})
    with pytest.raises(RuntimeError, match="HTTP 404"):
        opds._crawl(opds._config())
    assert session.closed


def test_a_total_that_is_not_a_plain_number_is_no_total() -> None:
    """``"²".isdigit()`` is true, yet ``int`` refuses it."""
    root = DefusedElementTree.fromstring(
        "<feed xmlns:os='http://a9.com/-/spec/opensearch/1.1/'>"
        "<os:totalResults>²</os:totalResults></feed>"
    )

    assert opds._parse_feed(root, BASE).total_results == 0


def test_the_parse_and_the_index_run_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Under gevent ``run_blocking_io`` runs them on an OS thread, so other requests go on."""
    offloaded: list[str] = []

    def run_blocking_io(func: Any, *args: Any) -> Any:
        offloaded.append(func.__name__)
        return func(*args)

    monkeypatch.setattr(opds, "run_blocking_io", run_blocking_io)
    _install(monkeypatch, {BASE: _feed(entries=_BOOK)})

    opds._crawl(opds._config())

    assert offloaded == ["_read_document", "index"]


def test_an_image_facet_or_book_file_is_never_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only feeds are fetched: this check reads the catalog and never downloads a book."""
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book(
                    "Kiss the Girls",
                    "James Patterson",
                    acquisitions=(
                        _acquisition(href="http://files.example/1.epub")
                        + '<link rel="http://opds-spec.org/image/thumbnail" type="image/jpeg"'
                        ' href="/cover.jpg"/>'
                    ),
                ),
                links=(
                    '<link rel="http://opds-spec.org/facet" type="application/atom+xml"'
                    ' profile="opds-catalog" href="/opds?sort=title"/>'
                    '<link rel="search" type="application/opensearchdescription+xml"'
                    ' href="/opds/search"/>'
                    '<link rel="start" type="application/atom+xml" href="/opds"/>'
                    '<link rel="subsection" type="application/atom+xml;profile=opds-catalog;'
                    'kind=acquisition" href="/opds/series"/>'
                ),
            ),
            "http://grimmory-server:6060/opds/series": _feed(),
        },
    )

    entries = opds._crawl(opds._config()).entries

    assert len(entries) == 1
    assert session.calls == [BASE, "http://grimmory-server:6060/opds/series"]


def test_a_pinned_feed_list_replaces_the_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    config = opds._config({"OPDS_FEED_PATHS": "/opds/all, /opds/series"})
    session = _install(
        monkeypatch,
        {
            "http://grimmory-server:6060/opds/all": _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            ),
            "http://grimmory-server:6060/opds/series": _feed(),
        },
    )

    assert len(opds._crawl(config).entries) == 1
    assert session.calls == [
        "http://grimmory-server:6060/opds/all",
        "http://grimmory-server:6060/opds/series",
    ]


def test_a_web_page_is_followed_to_the_feeds_it_advertises(monkeypatch: pytest.MonkeyPatch) -> None:
    """The URL people paste is usually the catalog's page, which names its feeds in the head."""
    page = (
        "<html><head>"
        '<link rel="alternate" type="application/atom+xml;profile=opds-catalog;kind=acquisition"'
        ' href="/opds/new"/>'
        '<link rel="alternate" type="application/atom+xml;profile=opds-catalog;kind=navigation"'
        ' href="/opds/series"/>'
        "</head><body>My books</body></html>"
    )
    session = _install(
        monkeypatch,
        {
            BASE: _Response(page, "text/html"),
            "http://grimmory-server:6060/opds/new": _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            ),
            "http://grimmory-server:6060/opds/series": _feed(
                links='<link rel="subsection" type="application/atom+xml" href="/opds/series/1"/>'
            ),
            "http://grimmory-server:6060/opds/series/1": _feed(
                entries=_book("Cross My Heart", "James Patterson", acquisitions=_acquisition())
            ),
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 2
    assert session.calls == [
        BASE,
        "http://grimmory-server:6060/opds/new",
        "http://grimmory-server:6060/opds/series",
        "http://grimmory-server:6060/opds/series/1",
    ]


@pytest.mark.parametrize(
    ("base", "feed"),
    [("/library/", "http://grimmory-server:6060/library/opds"), ("http://[bad/", f"{BASE}/opds")],
    ids=["base", "base that does not parse"],
)
def test_a_web_page_feed_link_resolves_against_its_base(
    monkeypatch: pytest.MonkeyPatch, base: str, feed: str
) -> None:
    """As in a browser, a base that does not parse leaves the page's own URL as the base."""
    page = (
        f'<html><head><base href="{base}">'
        '<link rel="alternate" type="application/atom+xml" href="opds"/></head></html>'
    )
    session = _install(
        monkeypatch,
        {
            f"{BASE}/ui": _Response(page, "text/html"),
            feed: _feed(entries=_BOOK),
        },
    )

    assert len(opds._crawl(opds._config({"OPDS_URL": f"{BASE}/ui"})).entries) == 1
    assert session.calls[-1] == feed


# --- a read that cannot be trusted fails, rather than reading as an empty shelf --------------


@pytest.mark.parametrize(
    ("body", "response", "why"),
    [
        ("<html><body>no feed here</body></html>", "text/html", "not an OPDS Atom feed"),
        ("", "application/octet-stream", "not an OPDS Atom feed"),
        ("<feed>unclosed", "application/atom+xml", "not an OPDS Atom feed"),
        (
            '<feed xmlns="http://www.w3.org/2005/Atom"><items/></feed>',
            "application/atom+xml",
            "no book",
        ),
        ("<error>maintenance</error>", "application/xml", "not an OPDS Atom feed"),
    ],
)
def test_an_answer_that_is_not_a_catalog_fails(
    monkeypatch: pytest.MonkeyPatch, body: str, response: str, why: str
) -> None:
    _install(monkeypatch, {BASE: _Response(body, response)})

    with pytest.raises(ValueError, match=why):
        opds._crawl(opds._config())


def test_an_opds_2_catalog_is_refused_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, {BASE: _Response('{"publications": []}', "application/opds+json")})

    with pytest.raises(ValueError, match="OPDS 2.0"):
        opds._crawl(opds._config())


@pytest.mark.parametrize("status", [401, 403])
def test_a_catalog_that_refuses_the_credentials_fails_the_read(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    _install(monkeypatch, {BASE: _Response("", "text/html", status)})

    with pytest.raises(ValueError, match="username and API token"):
        opds._crawl(opds._config())


def test_a_feed_that_lists_none_of_what_it_reports_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, {BASE: _feed(entries="", total=12)})

    with pytest.raises(ValueError, match="reports 12 books and listed none"):
        opds._crawl(opds._config())


def test_a_walk_over_its_feed_budget_fails_rather_than_guessing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(opds, "_MAX_REQUESTS", 1)
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition()),
                links='<link rel="next" href="/opds?page=2"/>',
            ),
            f"{BASE}?page=2": _feed(),
        },
    )

    with pytest.raises(ValueError, match="more than 1 feeds"):
        opds._crawl(opds._config())


def test_a_catalog_bigger_than_the_entry_budget_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(opds, "_MAX_ENTRIES", 1)
    books = "".join(
        _book(f"Book {number}", "James Patterson", acquisitions=_acquisition())
        for number in range(3)
    )
    _install(monkeypatch, {BASE: _feed(entries=books)})

    with pytest.raises(ValueError, match="more than 1 books"):
        opds._crawl(opds._config())


# --- how it is configured --------------------------------------------------------------------


def test_a_url_is_required_and_the_toggle_keeps_it_off(config: dict[str, Any]) -> None:
    assert opds.OpdsLibrary().is_enabled() is True
    assert opds.OpdsLibrary({"LIBRARY_CHECK_OPDS_ENABLED": False}).is_enabled() is False

    config["OPDS_URL"] = ""
    assert opds.OpdsLibrary().is_enabled() is False


def test_the_credentials_never_appear_in_what_is_shown_to_a_user() -> None:
    provider = opds.OpdsLibrary({"OPDS_USERNAME": "reader", "OPDS_TOKEN": "secret-token"})

    assert provider.describe() == "OPDS catalog at grimmory-server:6060"
    assert "secret-token" not in provider.describe()


def test_a_password_written_into_the_url_is_not_shown_either() -> None:
    provider = opds.OpdsLibrary({"OPDS_URL": "http://reader:s3cret@grimmory-server:6060/opds"})

    assert provider.describe() == "OPDS catalog at grimmory-server:6060"


def test_a_port_that_is_not_a_number_still_names_the_catalog(config: dict[str, Any]) -> None:
    """The error handlers name the catalog, so naming it must not raise on a bad port."""
    config["OPDS_URL"] = "http://grimmory-server:abc/opds"

    assert opds.OpdsLibrary().describe() == "OPDS catalog at grimmory-server:abc"
    result = opds.check_connection()
    assert result["success"] is False
    assert result["message"].startswith("OPDS catalog at grimmory-server:abc: ")


def test_a_url_that_does_not_parse_fails_the_read_and_nothing_else(
    config: dict[str, Any],
) -> None:
    """Listing the libraries goes on; reading this one reports it unavailable."""
    config["OPDS_URL"] = "http://[bad/opds"

    assert opds.OpdsLibrary({"LIBRARY_CHECK_OPDS_ENABLED": False}).is_enabled() is False
    assert library_index.any_provider_enabled() is True
    with pytest.raises(library_index.LibraryUnavailableError, match="not a valid URL"):
        library_index.require_ready("ebook")
    assert opds.check_connection() == {
        "success": False,
        "message": "OPDS catalog: Check the OPDS URL and Feed Paths: one is not a valid URL.",
    }


def test_the_fingerprint_follows_the_server_and_the_credentials() -> None:
    base = opds.OpdsLibrary().fingerprint()

    assert base == opds.OpdsLibrary().fingerprint()
    assert base != opds.OpdsLibrary({"OPDS_TOKEN": "a-token"}).fingerprint()
    assert base != opds.OpdsLibrary({"OPDS_URL": "http://other:8083/opds"}).fingerprint()


def test_a_password_is_kept_as_typed_and_a_blank_one_keeps_the_saved_one(
    config: dict[str, Any],
) -> None:
    config["OPDS_USERNAME"] = "reader"
    config["OPDS_PASSWORD"] = " pass phrase "

    assert opds._config().password == " pass phrase "
    assert opds._config({"OPDS_PASSWORD": ""}).password == " pass phrase "
    assert opds._config({"OPDS_PASSWORD": " new "}).password == " new "


def test_a_cleared_text_field_on_the_form_wins_over_the_saved_value(
    config: dict[str, Any],
) -> None:
    config["OPDS_FEED_PATHS"] = "/old"
    config["OPDS_USERNAME"] = "reader"

    assert opds._config().feed_paths == ("/old",)
    assert opds._config({}).feed_paths == ("/old",)  # left off the form: the saved value
    cleared = opds._config({"OPDS_FEED_PATHS": "", "OPDS_USERNAME": "", "OPDS_URL": ""})
    assert cleared.feed_paths == ()
    assert cleared.username == ""
    assert cleared.url == ""


def test_the_test_button_walks_the_whole_catalog_once_feed_paths_is_cleared(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    """Saving the cleared field walks the whole catalog, so the test must check that too."""
    config["OPDS_FEED_PATHS"] = "/old"
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            )
        },
    )

    result = opds.check_connection({"OPDS_FEED_PATHS": ""})

    assert result["success"] is True, result["message"]
    assert session.calls == [BASE]


def test_sign_in_is_a_bearer_token_when_one_is_set_and_basic_otherwise() -> None:
    tokened = opds._session(opds._config({"OPDS_TOKEN": "t0ken"}))
    assert tokened.headers["Authorization"] == "Bearer t0ken"

    basic = opds._session(opds._config({"OPDS_USERNAME": "reader", "OPDS_PASSWORD": "pw"}))
    assert basic.auth == ("reader", "pw")
    assert "Authorization" not in basic.headers


def test_the_test_button_reports_the_numbers_and_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=(
                    _book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
                    + _book(
                        "Kiss the Girls",
                        "James Patterson",
                        acquisitions=_acquisition(type_="audio/mpeg", href="/1.mp3"),
                    )
                    + _book(
                        "Kiss the Girls",
                        "James Patterson",
                        acquisitions=_acquisition(
                            rel="http://opds-spec.org/acquisition/sample", href="/s.epub"
                        ),
                    )
                )
            )
        },
    )
    library_index._cache["opds"] = library_index._CacheSlot()

    result = opds.check_connection()

    assert result["success"] is True
    assert "indexed 1 book(s) from 1 feed(s)" in result["message"]
    assert "1 audio-only item(s) skipped" in result["message"]
    assert "1 item(s) only offered as a sample" in result["message"]
    # Nothing is stored: a catalog tested but never saved must not answer for the saved one.
    assert library_index._cache["opds"].entries in (None, [])


def test_the_test_button_walks_the_form_values_rather_than_the_saved_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    form = {"OPDS_URL": "http://calibre-web:8083/opds"}
    session = _install(
        monkeypatch,
        {
            "http://calibre-web:8083/opds": _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            )
        },
    )

    result = opds.check_connection(form)

    assert result["success"] is True
    assert session.calls == ["http://calibre-web:8083/opds"]


def test_the_test_button_names_a_url_it_cannot_read(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, {})

    result = opds.check_connection()

    assert result["success"] is False
    assert result["message"].startswith("OPDS catalog at grimmory-server:6060:")


def test_a_test_with_unsaved_settings_leaves_the_saved_index_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What a Test indexed from another catalog must not touch the saved settings' index."""
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            )
        },
    )
    assert library_index.is_in_library(_searching("Kiss the Girls"), "ebook") is True
    fingerprint = library_index._cache["opds"].fingerprint

    session.feeds["http://calibre-web:8083/opds"] = _Response(
        _feed(entries=_book("Dune", "Frank Herbert", acquisitions=_acquisition()))
    )
    result = opds.check_connection({"OPDS_URL": "http://calibre-web:8083/opds"})

    assert result["success"] is True
    assert library_index._cache["opds"].fingerprint == fingerprint


def test_a_test_with_unsaved_settings_does_not_answer_when_the_saved_server_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a Test of another catalog, the saved catalog's own index keeps answering."""
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
            )
        },
    )
    assert library_index.is_in_library(_searching("Kiss the Girls"), "ebook") is True

    session.feeds["http://calibre-web:8083/opds"] = _Response(
        _feed(entries=_book("Dune", "Frank Herbert", acquisitions=_acquisition()))
    )
    assert opds.check_connection({"OPDS_URL": "http://calibre-web:8083/opds"})["success"] is True

    del session.feeds[BASE]  # the saved catalog goes away, and its index expires
    library_index._cache["opds"].fetched_at -= library_index._CACHE_TTL_SECONDS + 1

    assert library_index.is_in_library(_searching("Kiss the Girls"), "ebook") is True
    assert library_index.is_in_library(_searching("Dune", "Frank Herbert"), "ebook") is False


def test_the_test_button_asks_for_a_url_before_it_asks_the_server(config: dict[str, Any]) -> None:
    config["OPDS_URL"] = ""

    assert opds.check_connection() == {
        "success": False,
        "message": "Set the OPDS catalog URL first.",
    }


# --- through the shared index ----------------------------------------------------------------


def test_the_badge_reports_an_owned_ebook_from_the_catalog_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book(
                    "Kiss the Girls",
                    "James Patterson",
                    identifier="urn:isbn:978-0-316-69324-1",
                    acquisitions=_acquisition(),
                )
            )
        },
    )

    assert library_index.ownership(_searching("Kiss the Girls")) == {"ebook": "owned"}
    assert library_index.is_in_library(_searching("Kiss the Girls"), "ebook") is True


def test_an_unreachable_catalog_holds_the_sync_and_fails_open_for_badges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, {})  # every feed answers 404

    assert library_index.is_in_library(_searching("Kiss the Girls"), "ebook") is False
    with pytest.raises(library_index.LibraryUnavailableError, match="OPDS catalog"):
        library_index.require_ready("ebook")


# --- a Grimmory catalog (the reference server) -----------------------------------------------
# Shapes taken from Grimmory's own feed builder (grimmory-tools/grimmory, OpdsFeedService): a
# navigation root whose sub-catalogs are entries carrying a subsection link, an acquisition
# feed with opensearch counters and a rel="next", and entries whose series is written as
# <meta property="belongs-to-collection"> and whose file is handed over by a download URL
# with no suffix to read.


def _grimmory_root(subfeeds: list[tuple[str, str]], navigation: tuple[str, ...] = ()) -> str:
    """Grimmory's root: one entry per sub-catalog; those named in ``navigation`` list feeds."""
    return _feed(
        entries="".join(
            f"<entry><title>{name}</title><id>urn:booklore:navigation:{name}</id>"
            f'<link rel="subsection" href="{href.replace("&", "&amp;")}" '
            'type="application/atom+xml;profile=opds-catalog;'
            f'kind={"navigation" if name in navigation else "acquisition"}"/>'
            f'<content type="text">{name}</content></entry>'
            for name, href in subfeeds
        )
    )


def _grimmory_entry(
    book_id: int,
    title: str,
    authors: str,
    *,
    isbn: str = "",
    series: str = "",
    position: str = "",
    file_type: str = "application/epub+zip",
) -> str:
    return (
        f"<entry><title>{title}</title><id>urn:booklore:book:{book_id}</id>"
        "<updated>2026-11-30T09:00:00Z</updated>"
        + "".join(f"<author><name>{name}</name></author>" for name in authors.split(","))
        + (f"<dc:identifier>urn:isbn:{isbn}</dc:identifier>" if isbn else "")
        + (
            f'<meta property="belongs-to-collection" id="series">{series}</meta>'
            + (
                f'<meta property="group-position" refines="#series">{position}</meta>'
                if position
                else ""
            )
            if series
            else ""
        )
        + '<link rel="http://opds-spec.org/image" type="image/jpeg" '
        f'href="/api/v1/opds/{book_id}/cover?1700"/>'
        + f'<link href="/api/v1/opds/{book_id}/download?fileId={book_id}" '
        f'rel="http://opds-spec.org/acquisition" type="{file_type}" title="EPUB"/>' + "</entry>"
    )


def test_a_navigation_root_that_lists_its_feeds_as_entries_is_walked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Grimmory's root has no feed-level subsection links, so entry links must be walked."""
    session = _install(
        monkeypatch,
        {
            BASE: _grimmory_root([("Catalog", "/api/v1/opds/catalog?page=1&size=50")]),
            "http://grimmory-server:6060/api/v1/opds/catalog?page=1&size=50": _feed(
                entries=_grimmory_entry(1, "Kiss the Girls", "James Patterson"),
                links='<link rel="next" href="/api/v1/opds/catalog?page=2&amp;size=50"/>',
                total=2,
            ),
            "http://grimmory-server:6060/api/v1/opds/catalog?page=2&size=50": _feed(
                entries=_grimmory_entry(2, "The Pelican Brief", "John Grisham"), total=2
            ),
        },
    )

    entries = opds._crawl(opds._config()).entries

    assert len(entries) == 2
    # The navigation entries ("Catalog") are not books and are not indexed as one.
    assert all("catalog" not in entry.title_tokens for entry in entries)
    assert session.calls == [
        BASE,
        "http://grimmory-server:6060/api/v1/opds/catalog?page=1&size=50",
        "http://grimmory-server:6060/api/v1/opds/catalog?page=2&size=50",
    ]


def test_a_grimmory_entry_is_indexed_from_the_shape_its_server_writes() -> None:
    element = _entry_xml(
        _grimmory_entry(
            7,
            "Kiss the Girls",
            "James Patterson",
            isbn="0-316-69324-X",
            file_type="application/vnd.amazon.ebook",
        )
    )

    kind, entry = opds._index_entry(element, True)

    assert kind == "ebook"
    assert entry.isbns == {"031669324X", "9780316693240"}
    assert library_index.match_entries(_searching("Kiss the Girls"), [entry]) == "owned"


def test_a_series_written_as_belongs_to_collection_is_series_not_title() -> None:
    element = _entry_xml(
        _grimmory_entry(
            8,
            "Alex Cross 02: Kiss the Girls",
            "James Patterson",
            series="Alex Cross",
            position="2",
        )
    )

    _kind, entry = opds._index_entry(element, True)

    assert library_index.match_entries(_searching("Kiss the Girls"), [entry]) == "owned"


def test_a_comicbook_file_counts_as_an_ebook() -> None:
    element = _entry_xml(
        _grimmory_entry(
            9, "Blacksad Complete", "Juan Diaz Canales", file_type="application/vnd.comicbook-rar"
        )
    )

    assert opds._index_entry(element, True)[0] == "ebook"


def test_the_walk_never_asks_grimmory_for_a_book_file_or_a_cover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_grimmory_entry(11, "Kiss the Girls", "James Patterson"),
                links='<link rel="search" type="application/opensearchdescription+xml" '
                'href="/api/v1/opds/search.opds?q={searchTerms}"/>',
                total=1,
            )
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 1

    assert session.calls == [BASE]


def test_a_feed_relisting_books_another_feed_indexed_is_not_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A catalog re-lists its books through its author, series and shelf views."""
    book = _book("Kiss the Girls", "James Patterson", acquisitions=_acquisition())
    _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=book,
                links='<link rel="subsection" type="application/atom+xml" href="/authors"/>',
                total=1,
            ),
            "http://grimmory-server:6060/authors": _feed(
                links='<link rel="subsection" type="application/atom+xml" href="/by-author"/>',
            ),
            "http://grimmory-server:6060/by-author": _feed(entries=book, total=1),
        },
    )

    assert len(opds._crawl(opds._config()).entries) == 1


# --- the full-catalog feed, read alone ------------------------------------------------------

GRIMMORY = "http://grimmory-server:6060/api/v1/opds"
ALL_BOOKS = f"{GRIMMORY}/catalog?page=1&size=50"
ALL_BOOKS_2 = f"{GRIMMORY}/catalog?page=2&size=50"
SERIES = f"{GRIMMORY}/series"
_NEXT_PAGE = (
    '<link rel="next" type="application/atom+xml" href="/api/v1/opds/catalog?page=2&amp;size=50"/>'
)


def _grimmory_catalog(**extra: _Response | str) -> dict[str, _Response | str]:
    """A Grimmory root with All Books, Authors and Series, and the series feed behind it."""
    return {
        BASE: _grimmory_root(
            [
                ("All Books", "/api/v1/opds/catalog?page=1&size=50"),
                ("Authors", "/api/v1/opds/authors"),
                ("Series", "/api/v1/opds/series"),
            ],
            navigation=("Authors", "Series"),
        ),
        SERIES: _feed(entries=_grimmory_entry(9, "Not Asked For", "Nobody")),
        **extra,
    }


def _short_all_books() -> dict[str, str]:
    """Grimmory before v3.6.0: two pages of one book each, the same book twice, of three."""
    return {
        ALL_BOOKS: _feed(
            entries=_grimmory_entry(1, "Kiss the Girls", "James Patterson"),
            links=_NEXT_PAGE,
            total=3,
        ),
        ALL_BOOKS_2: _feed(
            entries=_grimmory_entry(1, "Kiss the Girls", "James Patterson"), total=3
        ),
    }


def test_a_named_full_catalog_feed_is_read_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """All Books lists every book, so Authors, Series and the rest cost no request."""
    session = _install(
        monkeypatch,
        _grimmory_catalog(
            **{
                ALL_BOOKS: _feed(
                    entries=_grimmory_entry(1, "Kiss the Girls", "James Patterson"),
                    links=_NEXT_PAGE,
                    total=2,
                ),
                ALL_BOOKS_2: _feed(
                    entries=_grimmory_entry(2, "The Pelican Brief", "John Grisham"), total=2
                ),
            }
        ),
    )

    crawl = opds._crawl(opds._config())

    assert len(crawl.entries) == 2
    assert crawl.source == "All Books"
    assert session.calls == [BASE, ALL_BOOKS, ALL_BOOKS_2]


def test_the_crawlable_relation_names_the_full_feed_before_any_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                links=(
                    '<link rel="subsection" type="application/atom+xml" title="All Books" '
                    'href="/api/v1/opds/catalog"/>'
                    '<link rel="http://opds-spec.org/crawlable" type="application/atom+xml" '
                    'href="/api/v1/opds/crawl"/>'
                )
            ),
            f"{GRIMMORY}/crawl": _feed(entries=_grimmory_entry(1, "Cross", "James Patterson")),
        },
    )

    crawl = opds._crawl(opds._config())

    assert session.calls == [BASE, f"{GRIMMORY}/crawl"]
    assert len(crawl.entries) == 1


@pytest.mark.parametrize("title", ["All books", "ALL TITLES", "all-books"])
def test_the_full_feed_is_found_by_any_of_its_usual_names(
    monkeypatch: pytest.MonkeyPatch, title: str
) -> None:
    session = _install(
        monkeypatch,
        {
            BASE: _grimmory_root(
                [("Series", "/api/v1/opds/series"), (title, "/api/v1/opds/x")],
                navigation=("Series",),
            ),
            f"{GRIMMORY}/x": _feed(entries=_grimmory_entry(1, "Cross", "James Patterson")),
        },
    )

    opds._crawl(opds._config())

    assert session.calls == [BASE, f"{GRIMMORY}/x"]


@pytest.mark.parametrize("title", ["All", "Everything", "Complete", "Catalog"])
def test_a_loosely_named_feed_is_not_taken_for_the_whole_catalog(
    monkeypatch: pytest.MonkeyPatch, title: str
) -> None:
    """A shelf or filter a user named "Complete" lists part of the catalog; walk everything."""
    session = _install(
        monkeypatch,
        {
            BASE: _grimmory_root(
                [(title, "/api/v1/opds/x"), ("Series", "/api/v1/opds/series")],
                navigation=("Series",),
            ),
            f"{GRIMMORY}/x": _feed(entries=_grimmory_entry(1, "Cross", "James Patterson")),
            SERIES: _feed(entries=_grimmory_entry(2, "Kiss the Girls", "James Patterson")),
        },
    )

    crawl = opds._crawl(opds._config())

    assert len(crawl.entries) == 2
    assert crawl.source == ""
    assert session.calls == [BASE, f"{GRIMMORY}/x", SERIES]


def test_a_crawlable_link_to_the_json_dialect_does_not_name_the_full_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                links=(
                    '<link rel="http://opds-spec.org/crawlable" type="application/opds+json" '
                    'href="/api/v2/opds/all"/>'
                    '<link rel="subsection" type="application/atom+xml" '
                    'href="/api/v1/opds/series"/>'
                )
            ),
            SERIES: _feed(entries=_grimmory_entry(1, "Cross", "James Patterson")),
        },
    )

    crawl = opds._crawl(opds._config())

    assert len(crawl.entries) == 1
    assert session.calls == [BASE, SERIES]


def test_a_next_link_back_to_a_page_already_read_ends_the_chain_short(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last page's "next" loops to the first: the chain is over, and short of its count."""
    back = '<link rel="next" type="application/atom+xml" href="/api/v1/opds/catalog?page=1&amp;size=50"/>'
    session = _install(
        monkeypatch,
        _grimmory_catalog(
            **{
                ALL_BOOKS: _feed(
                    entries=_grimmory_entry(1, "Kiss the Girls", "James Patterson"),
                    links=_NEXT_PAGE,
                    total=5,
                ),
                ALL_BOOKS_2: _feed(
                    entries=_grimmory_entry(2, "The Pelican Brief", "John Grisham"),
                    links=back,
                    total=5,
                ),
            }
        ),
    )

    with pytest.raises(ValueError, match="list 2 different books of the 5"):
        opds._crawl(opds._config())
    assert session.calls == [BASE, ALL_BOOKS, ALL_BOOKS_2]


def test_a_link_to_an_entry_document_is_not_followed_as_a_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alternate = (
        '<link rel="alternate" type="application/atom+xml;type=entry;profile=opds-catalog" '
        'href="/api/v1/opds/book/1"/>'
    )
    session = _install(
        monkeypatch,
        {
            BASE: _feed(
                entries=_book("Cross", "James Patterson", acquisitions=_acquisition() + alternate)
            )
        },
    )

    crawl = opds._crawl(opds._config())

    assert len(crawl.entries) == 1
    assert session.calls == [BASE]


def test_a_related_web_page_does_not_make_a_navigation_entry_a_book(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    section = (
        "<entry><title>Series</title>"
        '<link rel="subsection" type="application/atom+xml" href="/api/v1/opds/series"/>'
        '<link rel="related" type="text/html" href="/web/series"/></entry>'
    )
    _install(
        monkeypatch,
        {
            BASE: _feed(entries=section),
            SERIES: _feed(entries=_grimmory_entry(1, "Cross", "James Patterson")),
        },
    )

    crawl = opds._crawl(opds._config())

    assert len(crawl.entries) == 1
    assert crawl.unclassified == 0


def test_a_full_feed_name_on_a_navigation_feed_falls_back_to_the_whole_walk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An "All Books" that only lists more feeds is not the flat list; walk everything."""
    session = _install(
        monkeypatch,
        {
            BASE: _grimmory_root([("All Books", "/api/v1/opds/nav")], navigation=("All Books",)),
            f"{GRIMMORY}/nav": _feed(
                links='<link rel="subsection" type="application/atom+xml" href="/api/v1/opds/b"/>'
            ),
            f"{GRIMMORY}/b": _feed(entries=_grimmory_entry(1, "Cross", "James Patterson")),
        },
    )

    crawl = opds._crawl(opds._config())

    assert len(crawl.entries) == 1
    assert crawl.source == ""
    assert session.calls == [BASE, f"{GRIMMORY}/nav", f"{GRIMMORY}/b"]


def test_a_short_full_feed_fails_without_reading_any_other_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All Books never serves books 2 and 3 and no other feed is tried, so the read fails."""
    session = _install(
        monkeypatch,
        _grimmory_catalog(
            **_short_all_books(),
            **{
                f"{GRIMMORY}/authors": _feed(entries=_grimmory_entry(2, "Cross", "James Patterson"))
            },
        ),
    )

    with pytest.raises(
        ValueError, match=r"list 1 different books of the 3.*Grimmory before v3\.6\.0"
    ):
        opds._crawl(opds._config())
    assert session.calls == [BASE, ALL_BOOKS, ALL_BOOKS_2]
