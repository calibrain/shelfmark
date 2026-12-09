"""OPDS library provider.

Indexes the books an OPDS catalog lists, so an "In library" badge and the sync checks work
against whatever software serves the library: Grimmory, Calibre, Kavita and the rest.

Read only. Only catalog feeds are fetched for their metadata and nothing is written back.

The catalog is walked from the configured URL -- navigation feeds, their subsections and
every page of every feed -- within the budgets below

Only the Atom dialect (OPDS 0.9 to 1.2) is read. An ``application/opds+json`` answer is the
2.0 dialect and is refused.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from defusedxml import ElementTree as DefusedElementTree
from defusedxml.common import DefusedXmlException

from shelfmark.core.config import config as app_config
from shelfmark.core.library_providers import LibraryEntry, setting
from shelfmark.core.library_providers.calibre import _NUMBERED_PARENTHETICAL, _SERIES_LABEL
from shelfmark.core.text_match import fold, isbn_variants, tokens
from shelfmark.core.utils import normalize_http_url

if TYPE_CHECKING:
    from collections.abc import Mapping
    from xml.etree.ElementTree import Element

    import requests

_REQUEST_TIMEOUT = 15
_MAX_ENTRIES = 20_000  # Past this a feed walk is the wrong tool; a vendor API would fit.
_MAX_REQUESTS = 500
_MAX_DEPTH = 10
_MAX_CRAWL_SECONDS = 90  # A walk this long is hung or looping, whichever it is.

_USER_AGENT = "Shelfmark (library check; OPDS)"
# A server that answers HTML is not broken, it just did not recognize the client: the feed
# is advertised in the page, which is why text/html is offered and then read for its links.
_ACCEPT = ", ".join(
    (
        "application/atom+xml;profile=opds-catalog;kind=acquisition",
        "application/atom+xml;profile=opds-catalog;kind=navigation",
        "application/atom+xml;q=0.9",
        "text/html;q=0.5",
    )
)

_OPDS = "http://opds-spec.org/"
# OPDS 1.x spells the acquisition relations as URLs under opds-spec.org; 2.0 shortened them
# to plain words. A sample or preview hands over part of the book, which is not ownership.
_ACQUISITION_PREFIX = f"{_OPDS}acquisition"
_ACQUISITION_RELS = frozenset({"acquisition", "download", "buy", "borrow", "subscribe", "related"})
_NOT_OWNERSHIP_RELS = frozenset({"sample", "preview"})
# rel values that are worth no request: the same page by another name, a facet (the same
# books in another order), an image, a login document, or the user's own shelf.
_PAGINATION_BACK_RELS = frozenset({"previous", "first", "last", "self"})
_NEVER_FOLLOW_RELS = frozenset(
    {
        "search",
        "start",
        "up",
        "collection",
        "copyright",
        "license",
        "describedby",
        *_PAGINATION_BACK_RELS,
    }
)
_NEVER_FOLLOW_PREFIXES = (
    f"{_OPDS}acquisition",
    f"{_OPDS}image",
    f"{_OPDS}auth",
    f"{_OPDS}shelf",
    f"{_OPDS}facet",
    f"{_OPDS}issue",
)

# The file types that are the book itself. A bare container (application/zip) is not one:
# the spec puts the real format in its nested <opds:indirectAcquisition>, which is read too.
_EBOOK_TYPES = frozenset(
    {
        "application/epub+zip",
        "application/kepub+zip",
        "application/x-mobipocket-ebook",
        "application/ebook-mobi8",
        "application/pdf",
        "application/x-djvu",
        "application/djvu",
        "image/vnd.djvu",
        "application/x-fictionbook",
        "application/x-fictionbook+xml",
        "application/x-zip-compressed-fb2",
        "application/fb2+zipped",
        "application/x-cbr",
        "application/x-cbz",
        "application/x-cb7",
        "application/vnd.comicbook+zip",
        "application/vnd.comicbook+rar",
        "application/vnd.comicbook-rar",
        "application/x-7z-compressed",
        "application/x-tar",
        "application/vnd.amazon.ebook",
        "application/x-ibooks+zip",
        "application/x-rtf",
        "application/rtf",
        "application/x-palm-database",
        "application/x-microsoft-reader",
    }
)
_AUDIO_TYPES = frozenset(
    {
        "audio/mpeg",
        "audio/mp3",
        "audio/mp4",
        "audio/m4b",
        "audio/x-m4a",
        "audio/x-m4b",
        "audio/aac",
        "audio/ogg",
        "audio/opus",
        "audio/flac",
        "audio/x-flac",
        "audio/wav",
        "audio/x-audiobook",
        "application/audiobook",
        "application/audiobook+json",
        "application/audiobook+zip",
    }
)
_EBOOK_SUFFIXES = (
    ".epub",
    ".kepub",
    ".pdf",
    ".mobi",
    ".azw",
    ".azw3",
    ".azw4",
    ".fb2",
    ".fbz",
    ".cbz",
    ".cbr",
    ".cb7",
    ".djvu",
    ".lit",
    ".rtf",
    ".pdb",
    ".lrf",
    ".prc",
)
_AUDIO_SUFFIXES = (
    ".mp3",
    ".m4b",
    ".m4a",
    ".opus",
    ".ogg",
    ".oga",
    ".flac",
    ".wav",
    ".aac",
    ".wma",
)

_AUTHOR_TAGS = frozenset({"author", "creator", "contributor"})
_SERIES_TAGS = frozenset({"series"})
_IDENTIFIER_TAGS = frozenset({"identifier"})
_TOTAL_TAGS = frozenset({"totalresults"})  # opensearch:TotalResults of a paginated feed
_ISBN_URN = re.compile(r"urn:isbn:([\dxX-]{10,17})", re.IGNORECASE)
_BARE_ISBN = re.compile(
    r"^(?:isbn[- ]?(?:10|13)?:?\s*)?(97[89][\d-]{10,14}|[\d-]{9}[\dxX])$", re.IGNORECASE
)


@dataclass(frozen=True)
class _Config:
    """What the settings say about the catalog."""

    enabled: bool
    url: str
    username: str
    password: str
    token: str
    feed_paths: tuple[str, ...]


@dataclass
class _Feed:
    """One catalog feed, split into what the walk needs."""

    entries: list[Element]
    links: list[tuple[str, str, str]]  # (rel, type, absolute href)
    next_url: str = ""
    total_results: int = 0
    has_acquisition: bool = False


@dataclass
class _Crawl:
    """What a walk found, with the numbers the Test button reports."""

    entries: list[LibraryEntry] = field(default_factory=list)
    feeds: int = 0
    audio_only: int = 0
    unclassified: int = 0
    samples: int = 0
    not_books: int = 0


_PageKeys = frozenset[tuple[str, str]]  # what _entry_key answers; a page's or a chain's


def _config(overrides: Mapping[str, Any] | None = None) -> _Config:
    """Read the OPDS settings, with unsaved form values winning.

    The URL goes through ``normalize_http_url``, which drops a query string, so a feed that
    needs one belongs in ``OPDS_FEED_PATHS`` rather than in the base URL.
    """
    raw_paths = str(setting(app_config, "OPDS_FEED_PATHS", "", overrides) or "")
    return _Config(
        enabled=bool(setting(app_config, "LIBRARY_CHECK_OPDS_ENABLED", False, overrides)),
        url=normalize_http_url(str(setting(app_config, "OPDS_URL", "", overrides) or "")),
        username=str(setting(app_config, "OPDS_USERNAME", "", overrides) or "").strip(),
        password=str(setting(app_config, "OPDS_PASSWORD", "", overrides) or "").strip(),
        token=str(setting(app_config, "OPDS_TOKEN", "", overrides) or "").strip(),
        feed_paths=tuple(path.strip() for path in raw_paths.split(",") if path.strip()),
    )


def _describe(config: _Config) -> str:
    """How to name the catalog to a user: the host, never the credentials."""
    parsed = urlparse(config.url)
    host = parsed.hostname or ""
    if host and parsed.port:
        host = f"{host}:{parsed.port}"
    return f"OPDS catalog at {host}" if host else "OPDS catalog"


def _session(config: _Config) -> requests.Session:
    """A session for one catalog, signed in however its server wants.

    The proxy and certificate rules come from ``NetworkSession`` per request, so a LAN
    server goes direct and ``CERTIFICATE_VALIDATION=disabled_local`` covers it. Credentials
    travel in headers only: a token in a URL would outlive the request in a log or a redirect.
    They are set on the whole session, which is why the walk never leaves the catalog's address
    (``_check_origin``).
    """
    from shelfmark.download.network import NetworkSession

    session = NetworkSession()
    session.headers.update({"User-Agent": _USER_AGENT, "Accept": _ACCEPT})
    if config.token:
        # requests drops Authorization itself when a redirect leaves the host.
        session.headers["Authorization"] = f"Bearer {config.token}"
    elif config.username:
        session.auth = (config.username, config.password)
    return session


def _join(base: str, href: str) -> str:
    """An absolute URL for a feed's href, which may be a path or a full URL."""
    return urljoin(f"{base.rstrip('/')}/", href)


def _origin(url: str) -> tuple[str, str, int | None]:
    """Scheme, host and port, the default port spelled out so ``:80`` matches no port."""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    return (
        scheme,
        (parsed.hostname or "").lower(),
        parsed.port or {"http": 80, "https": 443}.get(scheme),
    )


def _check_origin(config: _Config, url: str) -> None:
    """Refuse a feed on another address: the session would hand it the catalog's credentials."""
    if _origin(url) != _origin(config.url):
        # Both addresses spelled out: a catalog reached over http whose feeds link https
        # (or another port) otherwise reads as its own host refusing itself.
        msg = (
            f"a feed at {url} is not on the OPDS URL's address ({config.url}), and the walk "
            "does not leave it; set the OPDS URL to the address the catalog links to"
        )
        raise ValueError(msg)


def _start_urls(config: _Config) -> list[str]:
    """Where the walk begins: the configured feeds, or the catalog URL itself."""
    if not config.url:
        msg = "Set the OPDS catalog URL first."
        raise ValueError(msg)
    urls = [_join(config.url, path) for path in (config.feed_paths or (config.url,))]
    for url in urls:
        _check_origin(config, url)
    return urls


def _local(tag: object) -> str:
    """A tag without its namespace, so ``dc:``, ``calibre:`` and ``book:`` name one thing."""
    return str(tag).rsplit("}", 1)[-1].lower()


def _children(element: Element, name: str) -> list[Element]:
    return [child for child in element if _local(child.tag) == name]


def _child_text(element: Element, name: str) -> str:
    for child in _children(element, name):
        if text := (child.text or "").strip():
            return text
    return ""


def _descendant_texts(element: Element, names: frozenset[str]) -> list[str]:
    return [
        text
        for node in element.iter()
        if _local(node.tag) in names and (text := (node.text or "").strip())
    ]


def _authors(element: Element) -> list[str]:
    """Who wrote this entry: ``<author><name>``, ``<dc:creator>`` and ``<book:person>`` forms.

    Only inside the entry: the ``<author>`` of a feed names the server, not the writer.
    """
    names: list[str] = []
    for node in element.iter():
        if _local(node.tag) not in _AUTHOR_TAGS:
            continue
        inner = _descendant_texts(node, frozenset({"name"}))
        names.extend(inner or [(node.text or "").strip()])
    return [name for name in names if name]


def _series(element: Element) -> list[str]:
    """The series this entry belongs to, in whichever syntax the server chose.

    Calibre writes ``<calibre:series>``; Grimmory and the Readium model write
    ``<meta property="belongs-to-collection">``, whose position is a second ``meta`` refined
    with ``group-position`` -- a number, not a name, so it is not read here.
    """
    names = _descendant_texts(element, _SERIES_TAGS)
    names += [
        text
        for node in element.iter()
        if _local(node.tag) == "meta"
        and (node.get("property") or "").strip().lower()
        in {"belongs-to-collection", "belongs-to-series"}
        and (text := (node.text or "").strip())
    ]
    return names


def _identifiers(element: Element) -> list[str]:
    """Every identifier string the entry carries, in whichever syntax it chose."""
    values = _descendant_texts(element, _IDENTIFIER_TAGS)
    for link in _children(element, "link"):
        rel = (link.get("rel") or "").strip().lower()
        href = (link.get("href") or "").strip()
        if href and (rel in {"schema:identifier", "identifier"} or rel.endswith("/identifier")):
            values.append(href)
    return values


def _is_acquisition_rel(rel: str) -> bool:
    """Does this link relation hand over the book itself?"""
    if not rel or rel in _NOT_OWNERSHIP_RELS:
        return False
    if rel.startswith(_ACQUISITION_PREFIX):
        return not rel.endswith(("/sample", "/preview"))
    return rel in _ACQUISITION_RELS


def _acquisition_links(element: Element) -> list[tuple[str, str]]:
    """The ``(type, href)`` of the links that hand over the book, indirect ones included.

    A server that only offers the file through an intermediate resource says so with a
    nested ``<opds:indirectAcquisition type>``, sometimes several deep (a zip of an EPUB and
    a PDF), and each of those types is as real as the outer one.
    """
    found: list[tuple[str, str]] = []
    for link in _children(element, "link"):
        rel = (link.get("rel") or "").strip().lower()
        if not _is_acquisition_rel(rel):
            continue
        type_ = (link.get("type") or "").strip().lower()
        href = (link.get("href") or "").strip()
        if type_ or href:
            found.append((type_, href))
        found.extend(
            ((node.get("type") or "").strip().lower(), "")
            for node in link.iter()
            if _local(node.tag) == "indirectacquisition"
        )
    return found


def _has_preview_link(element: Element) -> bool:
    """Does this entry hand over only part of the book (a sample or a preview)?

    A free sample is not ownership, so such an entry is never read as a book the shelf holds.
    """
    return any(
        (rel := (link.get("rel") or "").strip().lower()) in _NOT_OWNERSHIP_RELS
        or rel.endswith(("/sample", "/preview"))
        for link in _children(element, "link")
    )


def _format_of(type_: str, href: str) -> str:
    """``"ebook"``, ``"audio"`` or ``"unknown"`` for one acquisition link."""
    mime = type_.split(";")[0].strip()
    if mime in _EBOOK_TYPES:
        return "ebook"
    if mime in _AUDIO_TYPES or mime.startswith("audio/"):
        return "audio"
    # A server answering application/octet-stream still named the file in the href.
    path = href.split("?")[0].split("#")[0].strip().lower()
    if path.endswith(_EBOOK_SUFFIXES):
        return "ebook"
    if path.endswith(_AUDIO_SUFFIXES):
        return "audio"
    return "unknown"


def _is_feed_link(rel: str, type_: str) -> bool:
    """Is this link another page or feed worth a request?

    Only links typed as Atom feeds are followed: an untyped link may be the book file itself
    (``rel="download"``) or a web page, and a link to the 2.0 JSON dialect is skipped rather
    than fetched, so one 2.0 sub-feed cannot fail a walk that is otherwise reading Atom.
    """
    if rel in _NEVER_FOLLOW_RELS or rel.startswith(_NEVER_FOLLOW_PREFIXES):
        return False
    return "atom+xml" in type_


def _html_feed_links(html: str) -> list[str]:
    """The feeds a web page advertises as ``<link rel="alternate">``.

    The URL a user pastes is often the catalog's web page rather than its feed, and only
    the page's head names the feed.
    """
    hrefs: list[str] = []
    for tag in BeautifulSoup(html, "html.parser").find_all("link", href=True):
        rels = {str(rel).lower() for rel in tag.get_attribute_list("rel") if rel}
        type_ = str(tag.get("type") or "").lower()
        href = str(tag.get("href") or "").strip()
        if href and "alternate" in rels and ("opds-catalog" in type_ or "atom+xml" in type_):
            hrefs.append(href)
    return hrefs


def _parse_feed(root: Element, base: str) -> _Feed:
    """Split an Atom catalog feed into its entries and the links the walk follows.

    ``base`` is the URL the feed was served from, which a relative href is resolved against.

    Links are read from the feed and from its entries: a navigation feed such as Grimmory's
    root lists its sub-catalogs as entries each carrying a ``rel="subsection"`` link, so
    feed-level links alone would find nothing to walk on.
    """
    entries = _children(root, "entry")
    links: list[tuple[str, str, str]] = []
    next_url = ""
    elements = [root, *entries]
    for element in elements:
        for link in _children(element, "link"):
            rel = (link.get("rel") or "").strip().lower()
            type_ = (link.get("type") or "").strip().lower()
            href = (link.get("href") or "").strip()
            if not href:
                continue
            absolute = urljoin(base, href)
            if rel == "next" and not next_url:
                next_url = absolute
            links.append((rel, type_, absolute))

    totals = _descendant_texts(root, _TOTAL_TAGS)
    return _Feed(
        entries=entries,
        links=links,
        next_url=next_url,
        total_results=int(totals[0]) if totals and totals[0].isdigit() else 0,
        has_acquisition=any(_acquisition_links(entry) for entry in entries),
    )


def _fetch_feed(session: requests.Session, url: str) -> _Feed:
    """One feed as Atom; an HTML page reads as the set of feeds it advertises.

    Anything the walk cannot read raises here rather than reading as an empty shelf, which
    is the difference between a missing badge and the sync fetching a book again.
    """
    response = session.get(url, timeout=_REQUEST_TIMEOUT)
    if response.status_code in (401, 403):
        msg = f"{url} answered {response.status_code}: check the OPDS username and API token"
        raise ValueError(msg)
    response.raise_for_status()
    if "opds+json" in response.headers.get("Content-Type", "").lower():
        msg = f"{url} serves OPDS 2.0 (JSON), which the library check does not read yet"
        raise ValueError(msg)
    # Relative hrefs are relative to where the feed was finally served from, after redirects.
    base = response.url or url
    try:
        root = DefusedElementTree.fromstring(response.content)
    except (DefusedElementTree.ParseError, DefusedXmlException, ValueError) as exc:
        return _html_page_feed(response.text, base, url, reason=str(exc))
    if _local(root.tag) == "html":
        # XHTML is well-formed XML, so it parses and still is not a catalog.
        return _html_page_feed(response.text, base, url, reason="it is a web page")
    if _local(root.tag) != "feed":
        msg = f"{url} answered a <{_local(root.tag)}> document, not an OPDS Atom feed"
        raise ValueError(msg)
    return _parse_feed(root, base)


def _html_page_feed(body: str, base: str, url: str, reason: str) -> _Feed:
    """A catalog's web page as a feed with no books in it, only the feeds it advertises.

    The URL a user pastes is often the library's page rather than a feed, and that page names
    every feed in its head -- the acquisition feed and the navigation feed alike -- so the walk
    is handed all of them rather than the first.
    """
    links = [
        ("subsection", "application/atom+xml", urljoin(base, href))
        for href in _html_feed_links(body)
    ]
    if not links:
        msg = (
            f"{url} is not an OPDS Atom feed ({reason}); "
            "set the OPDS URL to the catalog's application/atom+xml feed"
        )
        raise ValueError(msg)
    return _Feed(entries=[], links=links)


def _entry_key(element: Element) -> tuple[str, str]:
    """What makes two entries the same book, so a title listed in several feeds indexes once."""
    if entry_id := _child_text(element, "id"):
        return ("id", fold(entry_id))
    return (
        "title-author",
        f"{fold(_child_text(element, 'title'))}|{fold(' '.join(_authors(element)))}",
    )


def _index_entry(element: Element, feed_has_acquisition: bool) -> tuple[str, LibraryEntry | None]:
    """One entry as ``(kind, entry)``; ``(kind, None)`` when it is not an owned ebook.

    An entry whose files are all audio is not an owned ebook, and an entry with no file to
    judge by is trusted only when its feed does list book files: a navigation feed's
    pseudo-entry would otherwise read as a book with no author.
    """
    kinds = {_format_of(type_, href) for type_, href in _acquisition_links(element)}
    if "ebook" in kinds:
        kind = "ebook"
    elif kinds and kinds <= {"audio"}:
        return "audio", None
    elif _has_preview_link(element):
        return "sample", None
    elif kinds or feed_has_acquisition:
        kind = "unknown"
    else:
        return "empty", None

    title = _child_text(element, "title")
    series = _series(element)
    identifiers = _identifiers(element)
    if not title and not identifiers:
        return "empty", None

    title_tokens = set(tokens(_NUMBERED_PARENTHETICAL.sub(" ", title)))
    context: set[str] = set()
    # Author and series words are context, not title: the shelf spells them into the title
    # far more often than the book is really named for them.
    for text in [*_authors(element), *series]:
        context |= set(tokens(text))
    if series and (label := _SERIES_LABEL.match(title)):
        context |= set(tokens(label.group("label")))

    isbns: set[str] = set()
    for value in identifiers:
        if match := (_ISBN_URN.search(value) or _BARE_ISBN.match(value)):
            isbns |= isbn_variants(match.group(1))

    # No external id: OPDS carries no id in a Shelfmark metadata provider's own id space,
    # and a URL that looks like one would name an unrelated book.
    return kind, LibraryEntry(
        frozenset(title_tokens | context),
        frozenset(isbns),
        frozenset(),
        frozenset(),
        frozenset(title_tokens),
        frozenset(context),
    )


def _crawl(config: _Config) -> _Crawl:
    """Walk the catalog and index every book that holds an ebook.

    Breadth-first from the configured feeds: each feed's own ``next`` page goes first, so a
    paginated collection is finished before the walk wanders into its neighbour. Every budget
    raises rather than returning what was gathered, because the caller cannot tell a partial
    index from an empty shelf. A page chain that stops short of the ``opensearch:TotalResults``
    its own pages reported is such a partial index, and fails the read too.
    """
    starts = _start_urls(config)
    session = _session(config)
    started = time.monotonic()
    crawl = _Crawl()
    seen_urls: set[str] = set()
    seen_books: set[tuple[tuple[str, str], str]] = set()
    # (url, depth, the entry keys of the page whose "next" led here; None for a feed's first
    # page, the entry keys listed so far in this page chain, and the count its pages reported)
    queue: deque[tuple[str, int, _PageKeys | None, _PageKeys, int]] = deque(
        (url, 0, None, frozenset(), 0) for url in starts
    )

    while queue:
        url, depth, previous_page, chain_keys, chain_total = queue.popleft()
        if url in seen_urls:
            continue
        seen_urls.add(url)
        if crawl.feeds >= _MAX_REQUESTS:
            msg = (
                f"the catalog needs more than {_MAX_REQUESTS} feeds; narrow it with OPDS Feed Paths"
            )
            raise ValueError(msg)
        if depth > _MAX_DEPTH:
            msg = f"the catalog nests its feeds more than {_MAX_DEPTH} levels below {config.url}"
            raise ValueError(msg)
        if time.monotonic() - started > _MAX_CRAWL_SECONDS:
            msg = f"reading {config.url} took more than {_MAX_CRAWL_SECONDS}s (a slow or looping server)"
            raise ValueError(msg)

        feed = _fetch_feed(session, url)
        crawl.feeds += 1
        page_keys = frozenset(_entry_key(element) for element in feed.entries)
        for element in feed.entries:
            key = _entry_key(element)
            kind, entry = _index_entry(element, feed.has_acquisition)
            if (key, kind) in seen_books:
                continue  # the same book again, from a feed that re-lists it
            seen_books.add((key, kind))
            if entry is None:
                if kind == "audio":
                    crawl.audio_only += 1
                elif kind == "sample":
                    crawl.samples += 1
                elif kind == "empty":
                    crawl.not_books += 1
                continue
            if kind == "unknown":
                crawl.unclassified += 1
            crawl.entries.append(entry)

        # A feed that lists no entry at all while reporting items is a broken answer. A feed
        # whose books another feed already indexed is not: catalogs re-list the same books
        # through their author, series and shelf views all the time.
        if not feed.entries and feed.total_results:
            msg = f"{url} reports {feed.total_results} books and listed none"
            raise ValueError(msg)
        if len(crawl.entries) > _MAX_ENTRIES:
            msg = (
                f"the catalog lists more than {_MAX_ENTRIES} books; narrow it with OPDS Feed Paths"
            )
            raise ValueError(msg)
        # A page that lists exactly what the page before it listed means the server ignores
        # its page parameter, so its "next" leads nowhere. A page that only adds nothing new is
        # not that: a later page of the same feed, or the sub-feeds it links, may still.
        listed = chain_keys | page_keys
        reported = chain_total
        if feed.total_results:
            if chain_total and feed.total_results < chain_total:
                msg = f"{url} reports {feed.total_results} books where an earlier page reported {chain_total}"
                raise ValueError(msg)
            reported = max(chain_total, feed.total_results)
        next_url = feed.next_url if page_keys != previous_page else ""
        if next_url:
            _check_origin(config, next_url)
            queue.appendleft((next_url, depth, page_keys, listed, reported))
        for rel, type_, href in feed.links:
            if _is_feed_link(rel, type_):
                _check_origin(config, href)
                queue.append((href, depth + 1, None, frozenset(), 0))

    if not crawl.entries:
        msg = (
            f"{config.url} listed no book the library check could use "
            f"({crawl.feeds} feed(s), {crawl.not_books} non-book item(s))"
        )
        raise ValueError(msg)
    return crawl


class OpdsLibrary:
    """Ebook ownership via an OPDS catalog served by the user's library software."""

    name = "opds"
    display_name = "OPDS catalog"
    content_types = frozenset({"ebook"})

    def __init__(self, overrides: Mapping[str, Any] | None = None) -> None:
        self._overrides = overrides

    def is_enabled(self) -> bool:
        config = _config(self._overrides)
        return config.enabled and bool(config.url)

    def describe(self) -> str:
        return _describe(_config(self._overrides))

    def fingerprint(self) -> str:
        """A token naming the catalog and how it is signed in.

        A catalog offers no cheap change token for its content, so a saved change of URL,
        credentials or feed list re-indexes at the next lookup instead of at the cache expiry.
        """
        config = _config(self._overrides)
        joined = "\n".join(
            (
                config.url,
                config.username,
                config.password,
                config.token,
                ",".join(config.feed_paths),
            )
        )
        return hashlib.sha256(joined.encode()).hexdigest()

    def fetch_entries(self) -> list[LibraryEntry]:
        return _crawl(_config(self._overrides)).entries


def check_connection(overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The Test button: walk the catalog with the form's values and report the numbers.

    Unlike the other libraries' buttons, which go through ``library_index.test_connection``,
    nothing read here is kept. The index is shared with the saved settings and
    ``library_index`` falls back to a provider's earlier entries whatever their fingerprint,
    so a catalog tested but never saved could answer for the saved one.
    """
    config = _config(overrides)
    if not config.url:
        return {"success": False, "message": "Set the OPDS catalog URL first."}
    try:
        crawl = _crawl(config)
    except Exception as exc:  # noqa: BLE001 - surface any error to the user
        return {"success": False, "message": f"{_describe(config)}: {exc}"}
    parts = [f"indexed {len(crawl.entries)} book(s) from {crawl.feeds} feed(s)"]
    if crawl.audio_only:
        parts.append(f"{crawl.audio_only} audio-only item(s) skipped")
    if crawl.samples:
        parts.append(f"{crawl.samples} item(s) only offered as a sample")
    if crawl.unclassified:
        parts.append(f"{crawl.unclassified} item(s) with a format Shelfmark does not recognize")
    if crawl.not_books:
        parts.append(f"{crawl.not_books} non-book item(s) skipped")
    return {"success": True, "message": f"{_describe(config)}: {', '.join(parts)}."}
