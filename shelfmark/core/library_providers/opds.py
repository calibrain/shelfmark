"""OPDS library provider.

Indexes the ebooks an OPDS catalog lists (Grimmory, Calibre, Kavita and others) for the
"In library" badge and the sync checks. Read only: it fetches catalog feeds and nothing else.

Reads the configured Feed Paths when set. Otherwise it reads the All Books feed when the
root names one, or else every feed the root links to on the catalog's address. Only OPDS 1.x
(Atom) is read; OPDS 2.0 (JSON) is refused.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import threading
from collections import deque
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urljoin, urlsplit

import gevent
from bs4 import BeautifulSoup
from defusedxml import ElementTree as DefusedElementTree
from defusedxml.common import DefusedXmlException
from requests.auth import HTTPBasicAuth

from shelfmark.core.config import config as app_config
from shelfmark.core.library_providers import LibraryEntry, setting
from shelfmark.core.text_match import fold, isbn_variants, tokens
from shelfmark.core.utils import normalize_http_url
from shelfmark.download.fs import run_blocking_io

if TYPE_CHECKING:
    from collections.abc import Mapping
    from xml.etree.ElementTree import Element

    import requests

_REQUEST_TIMEOUT = 15
_MAX_ENTRIES = 20_000  # Past this a feed walk is the wrong tool; a vendor API would fit.
# Enough for the entry budget on one feed at 20 books a page, the smallest a server serves.
# It counts feeds read; redirects have their own limit, and the time budget covers both.
_MAX_FEEDS = 1000
_MAX_CRAWL_SECONDS = 90  # A walk this long is hung or looping.
# One feed holding the whole entry budget on a single page still fits: a few KB an entry.
_MAX_FEED_BYTES = 64 * 1024 * 1024
_MAX_REDIRECTS = 10
_READ_CHUNK = 64 * 1024

_USER_AGENT = "Shelfmark (library check; OPDS)"
# text/html is accepted because a catalog's web page names its feeds in its head.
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
# to plain words. A sample or preview hands over part of the book and an offer to buy or
# subscribe none of it, so neither is ownership.
_ACQUISITION_PREFIX = f"{_OPDS}acquisition"
# "related" is not one: it links another page about the book (COPS: author and series
# feeds), followed when typed as a feed.
_ACQUISITION_RELS = frozenset({"acquisition", "download", "borrow"})
_NOT_OWNERSHIP_RELS = frozenset({"sample", "preview", "buy", "subscribe"})
_NOT_OWNERSHIP_SUFFIXES = tuple(f"/{rel}" for rel in _NOT_OWNERSHIP_RELS)
_PAGINATION_BACK_RELS = frozenset({"previous", "first", "last", "self"})
# rel values that are worth no request: the same page by another name, a facet (the same
# books in another order), an image, a login document, or the user's own shelf.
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
        *_ACQUISITION_RELS,
        *_NOT_OWNERSHIP_RELS,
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

# The file types that are the book itself. A container (application/zip) is not one: the
# spec puts the real format in its nested <opds:indirectAcquisition>, which is read too.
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
        "application/vnd.amazon.ebook",
        "application/x-ibooks+zip",
        "application/x-rtf",
        "application/rtf",
        "application/x-palm-database",
        "application/x-microsoft-reader",
    }
)
# Every audio/* type is audio too (``_format_of``); these are the audiobooks outside it.
_AUDIO_TYPES = frozenset(
    {"application/audiobook", "application/audiobook+json", "application/audiobook+zip"}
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
# "(Alex Cross Series #11)", "(Book 2)": a bracketed segment with a number in it.
_NUMBERED_PARENTHETICAL = re.compile(r"[(\[][^)\]]*\d[^)\]]*[)\]]")
# "Label NN: Title", a series label and number in front of the work's own title. The
# label often abbreviates the series ("HHG 5: Mostly Harmless" for The Hitchhiker's
# Guide to the Galaxy), so its words are in neither the series nor the author name.
_SERIES_LABEL = re.compile(r"^\s*(?P<label>[^:]{1,40}?)\s+\d+(?:\.\d+)?\s*:\s+\S")

# Some catalogs link one feed that lists every book, with the OPDS "crawlable" rel or a
# title such as "All Books" (Grimmory, Stump). When the root has one, only it is read.
# Broader titles such as "All" are left out because they could match a user's shelf.
_CRAWLABLE_REL = f"{_OPDS}crawlable"
# The start of an HTML document: a byte order mark, blank space and comments may come first.
# The atomic group ends each comment at its first "-->" and the possessive quantifiers never
# give back, so a mismatch costs one pass and no memory for each byte passed over.
_HTML_START = re.compile(
    rb"(?:\xef\xbb\xbf)?\s*+(?:(?><!--.*?-->)\s*+)*+<(?:!doctype\s+html|html)[\s>]",
    re.IGNORECASE | re.DOTALL,
)
_FULL_CATALOG_NAMES = ("all books", "all titles")
_PAGING_ADVICE = (
    "the server's paging skips books (Grimmory before v3.6.0: upgrade it), or it counts books "
    "this account cannot see (use an OPDS user without content restrictions); otherwise set "
    "OPDS Feed Paths to a feed that lists every book"
)


@dataclass(frozen=True)
class _Config:
    """What the settings say about the catalog."""

    enabled: bool
    url: str
    username: str
    password: str
    feed_paths: tuple[str, ...]


class _Link(NamedTuple):
    """A link of a feed or of one of its entries, as the walk reads it."""

    rel: str
    media_type: str
    href: str  # absolute
    title: str  # the link's own title, or the title of the entry that carries it


@dataclass
class _Feed:
    """One catalog feed, split into what the walk needs."""

    entries: list[Element]
    links: list[_Link]
    next_url: str = ""
    total_results: int | None = None  # opensearch:totalResults, when the feed reports one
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
    source: str = ""  # the full-catalog feed read alone, when the catalog names one


type _PageKeys = frozenset[tuple[str, str]]  # entry keys of one page or of a whole chain


class _Queued(NamedTuple):
    """A feed waiting in the walk's queue, with what its page chain has found so far."""

    url: str
    previous_page: _PageKeys | None = None  # keys of the page whose "next" led here
    chain_keys: _PageKeys = frozenset()  # keys listed so far in this chain
    chain_total: int | None = None  # the count the chain's pages reported
    after_repeat: bool = False  # the page that led here repeated the one before it
    chain_urls: frozenset[str] = frozenset()  # pages read so far in this chain


def _config(overrides: Mapping[str, Any] | None = None) -> _Config:
    """Read the OPDS settings, with unsaved form values winning.

    The URL goes through ``normalize_http_url``, which would drop a query string and read
    another feed. A URL with a query, or one that does not parse, is kept as typed, and
    ``start_urls`` refuses it: it fails the walk, never the listing of libraries.
    """
    raw_paths = _text_setting("OPDS_FEED_PATHS", overrides)
    url = _text_setting("OPDS_URL", overrides).strip()
    with contextlib.suppress(ValueError):
        if not urlsplit(url).query:
            url = normalize_http_url(url)
    return _Config(
        enabled=bool(setting(app_config, "LIBRARY_CHECK_OPDS_ENABLED", False, overrides)),
        url=url,
        username=_text_setting("OPDS_USERNAME", overrides).strip(),
        # A password is kept as typed: a space can be part of it. A blank one on the form
        # means "keep the saved secret", which ``setting`` does and the action route relies on.
        password=str(setting(app_config, "OPDS_PASSWORD", "", overrides) or ""),
        feed_paths=tuple(path.strip() for path in raw_paths.split(",") if path.strip()),
    )


def _text_setting(key: str, overrides: Mapping[str, Any] | None) -> str:
    """Read a text setting, preferring the form's value even when it is blank.

    ``setting`` ignores a blank form value, which is right for secrets. Here a cleared Feed
    Paths field means "read the whole catalog", so it must win over the saved value.
    """
    if overrides is not None and overrides.get(key) is not None:
        return str(overrides[key])
    return str(app_config.get(key, "") or "")


def _describe(config: _Config) -> str:
    """How to name the catalog to a user: the host, never the credentials.

    The error handlers call it, so it must work on any URL: it copies the host and port as
    written instead of parsing the port, and names no host when the URL does not parse.
    """
    host = ""
    with contextlib.suppress(ValueError):
        host = urlsplit(config.url).netloc.rpartition("@")[2]
    return f"OPDS catalog at {host}" if host else "OPDS catalog"


def _session(config: _Config) -> requests.Session:
    """A session for one catalog.

    ``NetworkSession`` applies the proxy and certificate rules. The credentials are sent as
    a header on every request, never in the URL, so the walk must stay on the catalog's
    address (see ``_Walk.check_origin``).
    """
    from shelfmark.download.network import NetworkSession

    session = NetworkSession()
    session.headers.update({"User-Agent": _USER_AGENT, "Accept": _ACCEPT})
    if config.username:
        # As UTF-8, which the servers decode: requests would encode Latin-1, fail on any
        # other character, and quote that character of the password in its error.
        session.auth = HTTPBasicAuth(config.username.encode(), config.password.encode())
    return session


def _absolute(base: str, href: str) -> str:
    """``href`` resolved against ``base``, minus any ``user:pass@``.

    The walk builds every URL it requests or reports here. ``_Walk.start_urls`` refuses
    settings that carry a password, and this drops the one in a server's URL, so no message
    shows a password and the session sends only the configured credentials.
    """
    url = urlsplit(urljoin(base, href))
    return url._replace(netloc=url.netloc.rpartition("@")[2]).geturl()


def _origin(url: str) -> tuple[str, str, int | None]:
    """Scheme, host and port, the default port spelled out so ``:80`` matches no port."""
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    return (
        scheme,
        (parsed.hostname or "").lower(),
        parsed.port or {"http": 80, "https": 443}.get(scheme),
    )


def _local(tag: object) -> str:
    """A tag without its namespace, so ``dc:``, ``calibre:`` and ``book:`` name one thing."""
    return str(tag).rsplit("}", 1)[-1].lower()


def _children(element: Element, name: str) -> list[Element]:
    return [child for child in element if _local(child.tag) == name]


def _child_text(element: Element, name: str) -> str:
    """The first non-blank text of a child, read through any markup (an XHTML title)."""
    for child in _children(element, name):
        if text := "".join(child.itertext()).strip():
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
    """The series this entry belongs to.

    Calibre writes ``<calibre:series>``, and Grimmory writes
    ``<meta property="belongs-to-collection">``. The book's number in the series is not read.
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
        return not rel.endswith(_NOT_OWNERSHIP_SUFFIXES)
    return rel in _ACQUISITION_RELS


def _acquisition_links(element: Element) -> list[tuple[str, str]]:
    """The ``(type, href)`` of each link that hands over the book.

    A nested ``<opds:indirectAcquisition>`` names what a container holds, possibly several
    levels deep; the innermost types count, so a zip of MP3s is audio. Atom-typed links are
    catalog pages, not the book.
    """
    found: list[tuple[str, str]] = []
    for link in _children(element, "link"):
        rel = (link.get("rel") or "").strip().lower()
        if not _is_acquisition_rel(rel):
            continue
        type_ = (link.get("type") or "").strip().lower()
        href = (link.get("href") or "").strip()
        if "atom+xml" in type_:
            continue
        contents = [
            content
            for node in link.iter()
            if _local(node.tag) == "indirectacquisition"
            and not any(_local(child.tag) == "indirectacquisition" for child in node)
            and (content := (node.get("type") or "").strip().lower())
        ]
        if contents:
            found.extend((content, "") for content in contents)
        elif type_ or href:
            found.append((type_, href))
    return found


def _has_preview_link(element: Element) -> bool:
    """Does this entry link a sample, a preview or an offer to buy or subscribe?"""
    return any(
        (rel := (link.get("rel") or "").strip().lower()) in _NOT_OWNERSHIP_RELS
        or rel.endswith(_NOT_OWNERSHIP_SUFFIXES)
        for link in _children(element, "link")
    )


def _links_a_feed(element: Element) -> bool:
    """Does this entry link another feed, as a section such as an author or a folder does?"""
    return any(
        _is_feed_link(
            (link.get("rel") or "").strip().lower(), (link.get("type") or "").strip().lower()
        )
        for link in _children(element, "link")
    )


def _series_index(element: Element) -> float | None:
    """The entry's position in its series, which Grimmory writes as ``group-position``."""
    for node in element.iter():
        if (
            _local(node.tag) == "meta"
            and (node.get("property") or "").strip().lower() == "group-position"
            and re.fullmatch(r"\d+(?:\.\d+)?", text := (node.text or "").strip())
        ):
            return float(text)
    return None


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
    """Should the walk fetch this link as another feed?

    Only links typed as Atom feeds are fetched. An untyped link may be the book itself or a
    web page, and an OPDS 2.0 (JSON) feed is skipped so it cannot fail the walk. Acquisition
    links and links to a single entry (``type=entry``) are never fetched.
    """
    if rel in _NEVER_FOLLOW_RELS or rel.startswith(_NEVER_FOLLOW_PREFIXES):
        return False
    return "atom+xml" in type_ and "type=entry" not in type_


def _html_feed_links(html: str | bytes, base: str) -> list[str]:
    """The absolute URLs of the feeds a web page advertises as ``<link rel="alternate">``.

    Relative ones resolve against the page's ``<base href>`` when it has one. Like a browser, it
    ignores a base that does not parse.
    """
    soup = BeautifulSoup(html, "html.parser")
    if base_tag := soup.find("base", href=True):
        with contextlib.suppress(ValueError):
            base = _absolute(base, str(base_tag.get("href") or ""))
    hrefs: list[str] = []
    for tag in soup.find_all("link", href=True):
        rels = {str(rel).lower() for rel in tag.get_attribute_list("rel") if rel}
        type_ = str(tag.get("type") or "").lower()
        href = str(tag.get("href") or "").strip()
        if href and "alternate" in rels and ("opds-catalog" in type_ or "atom+xml" in type_):
            hrefs.append(_absolute(base, href))
    return hrefs


def _parse_feed(root: Element, base: str) -> _Feed:
    """Split an Atom feed into entries and the links to follow.

    Relative hrefs resolve against ``base``. Entry links count too: Grimmory's root lists
    its sub-catalogs as entries.
    """
    entries = _children(root, "entry")
    links: list[_Link] = []
    next_url = ""
    elements = [root, *entries]
    for element in elements:
        element_title = _child_text(element, "title") if element is not root else ""
        for link in _children(element, "link"):
            rel = (link.get("rel") or "").strip().lower()
            type_ = (link.get("type") or "").strip().lower()
            href = (link.get("href") or "").strip()
            if not href:
                continue
            absolute = _absolute(base, href)
            # An untyped next link is still the next page; a typed one must be a feed.
            if rel == "next" and not next_url and (not type_ or _is_feed_link(rel, type_)):
                next_url = absolute
            title = (link.get("title") or "").strip() or element_title
            links.append(_Link(rel, type_, absolute, title))

    totals = _descendant_texts(root, _TOTAL_TAGS)
    return _Feed(
        entries=entries,
        links=links,
        next_url=next_url,
        total_results=int(totals[0]) if totals and totals[0].isdecimal() else None,
        has_acquisition=any(_acquisition_links(entry) for entry in entries),
    )


def _close_redirect(response: requests.Response, **_kwargs: Any) -> None:
    """Close a redirect before requests reads its body.

    Even with ``allow_redirects=False`` requests reads the whole body of a redirect, past the
    size cap. A closed response has no body left to read.
    """
    if response.is_redirect:
        response.close()


def _html_page_feed(body: bytes, base: str, url: str, reason: str) -> _Feed:
    """A web page as a feed with no books, linking every feed it advertises.

    Users often paste the catalog's page rather than its feed.
    """
    links = [
        _Link("subsection", "application/atom+xml", href, "")
        for href in _html_feed_links(body, base)
    ]
    if not links:
        msg = (
            f"{url} is not an OPDS Atom feed ({reason}); "
            "set the OPDS URL to the catalog's application/atom+xml feed"
        )
        raise ValueError(msg)
    return _Feed(entries=[], links=links)


def _read_document(body: bytes, base: str, url: str, content_type: str) -> _Feed:
    """A feed's body as Atom, or a web page's as the feeds it advertises.

    Only an answer typed as HTML that starts as an HTML document is read as a web page: a
    feed that does not parse fails, because its page's links would stand in for its books.
    The walk runs this through ``run_blocking_io``: a 64 MB parse must not stall the server.
    """
    try:
        # A PHP server often sends a line break before the XML declaration.
        root = DefusedElementTree.fromstring(body.lstrip())
    except (DefusedElementTree.ParseError, DefusedXmlException, ValueError) as exc:
        if "html" in content_type.lower() and _HTML_START.match(body):
            return _html_page_feed(body, base, url, reason="it is a web page")
        msg = f"{url} does not parse as XML ({exc})"
        raise ValueError(msg) from None
    if _local(root.tag) == "html":
        # XHTML is well-formed XML, so it parses and still is not a catalog.
        return _html_page_feed(body, base, url, reason="it is a web page")
    if _local(root.tag) != "feed":
        msg = f"{url} answered a <{_local(root.tag)}> document, not an OPDS Atom feed"
        raise ValueError(msg)
    return _parse_feed(root, base)


def _entry_key(element: Element) -> tuple[str, str]:
    """What makes two entries the same book, so a title listed in several feeds indexes once."""
    if entry_id := _child_text(element, "id"):
        return ("id", entry_id)  # Atom compares ids character by character, case included
    return (
        "title-author",
        f"{fold(_child_text(element, 'title'))}|{fold(' '.join(_authors(element)))}",
    )


def _index_entry(element: Element, feed_has_acquisition: bool) -> tuple[str, LibraryEntry | None]:
    """One entry as ``(kind, entry)``; ``entry`` is set only for an entry that counts as owned.

    A sample counts only when the entry offers nothing more. An entry with no download link
    is a book when its feed has download links for other entries and it links no feed of its
    own; otherwise it is a section, such as an author, a series or a folder.
    """
    kinds = {_format_of(type_, href) for type_, href in _acquisition_links(element)}
    if "ebook" in kinds:
        kind = "ebook"
    elif kinds and kinds <= {"audio"}:
        return "audio", None
    elif kinds:
        kind = "unknown"
    elif _has_preview_link(element):
        return "sample", None
    elif feed_has_acquisition and not _links_a_feed(element):
        kind = "unknown"
    else:
        return "empty", None

    title = _child_text(element, "title")
    authors = _authors(element)
    series = _series(element)
    identifiers = _identifiers(element)
    if not title and not identifiers:
        return "empty", None

    title_tokens = set(tokens(_NUMBERED_PARENTHETICAL.sub(" ", title)))
    context: set[str] = set()
    # Author and series words are context: shelves add them to titles far more often
    # than books are named after them.
    for text in [*authors, *series]:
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
        item_id=_child_text(element, "id"),
        title=title,
        author=authors[0] if authors else None,
        series_name=series[0] if series else None,
        series_index=_series_index(element) if series else None,
    )


def _name(text: str) -> str:
    """Plain lowercase words, so "All Books", "all-books" and "ALL_BOOKS" name one feed."""
    return " ".join(tokens(text))


def _full_catalog_link(feed: _Feed) -> _Link | None:
    """The feed this catalog offers as its flat list of every book, if it names one."""
    links = [link for link in feed.links if _is_feed_link(link.rel, link.media_type)]
    crawlable = [link for link in links if link.rel == _CRAWLABLE_REL]
    named = [link for link in links if _name(link.title) in _FULL_CATALOG_NAMES]
    return next(iter(crawlable + named), None)


class _Walk:
    """One read of a catalog: its requests, its budgets, and its results so far."""

    def __init__(self, config: _Config) -> None:
        self.config = config
        self.session = _session(config)
        self.crawl = _Crawl()
        self.error: BaseException | None = None
        self.abandoned = threading.Event()
        self.greenlet: gevent.Greenlet | None = None
        self.seen_urls: set[str] = set()
        # Each book indexed, by entry key and kind, with its place in ``crawl.entries``
        # (None when the kind indexes nothing).
        self.seen_books: dict[tuple[tuple[str, str], str], int | None] = {}

    def run(self) -> None:
        """Read the catalog in the worker thread of ``_crawl``, keeping any error for it."""
        current = gevent.getcurrent()
        if isinstance(current, gevent.Greenlet):  # what a thread is once gevent patches threading
            self.greenlet = current
        try:
            self.read_catalog()
        except BaseException as exc:  # noqa: BLE001 - ``_crawl`` raises it in the caller
            self.error = exc
        finally:
            self.greenlet = None  # nothing is left to interrupt
            self.session.close()

    def abandon(self) -> None:
        """End the walk: its caller has stopped waiting for it.

        The server runs under gevent, where the walk's thread is a greenlet. Killing it ends
        whatever wait it is in (a name lookup, a connect, the headers, the body), and requests
        then closes the connection. ``GreenletExit`` is not an ``Exception``, so no handler on
        the way, such as a resolver that retries on ``OSError``, takes it for a failure of its
        own. A plain thread cannot be interrupted, so there the walk ends where it next checks
        the flag: before a request or a chunk.
        """
        self.abandoned.set()
        if self.greenlet is not None:
            self.greenlet.kill(block=False)  # does nothing to a walk that has ended

    def read_catalog(self) -> None:
        """Read the catalog's All Books feed alone when the root names one, otherwise every feed.

        It always walks the configured Feed Paths whole. It raises on a spent request or book
        budget, or on a page chain short of its reported total, because a partial index would
        let the sync download books the library holds.
        """
        starts = self.start_urls()
        if self.config.feed_paths:
            self.walk(starts)
            return

        root_url = starts[0]
        root = self.fetch(root_url)
        full = None if root.has_acquisition else _full_catalog_link(root)
        if full is None:
            self.walk([root_url], fetched={root_url: root})
            return
        first = self.fetch(full.href)
        if not first.has_acquisition:
            # Named like the full list, but a navigation feed: read the catalog the general way.
            self.walk([root_url], fetched={root_url: root, full.href: first})
            return

        self.crawl.source = full.title or full.href
        self.walk([full.href], follow_links=False, fetched={full.href: first})

    def start_urls(self) -> list[str]:
        """Where the walk begins: the configured feeds, or the catalog URL itself."""
        config = self.config
        if not config.url:
            msg = "set the OPDS URL first"
            raise ValueError(msg)
        try:
            parts = [urlsplit(url) for url in (config.url, *config.feed_paths)]
        except ValueError:
            # Not the parser's message: it can quote the host, password and all.
            msg = "check the OPDS URL and OPDS Feed Paths: one is not a valid URL"
            raise ValueError(msg) from None
        if any("@" in part.netloc for part in parts):
            # Error messages quote these URLs, so they must hold no password.
            msg = "put the username and password in their own fields, not in a URL"
            raise ValueError(msg)
        if parts[0].query:
            msg = "a feed whose URL has a query string goes in OPDS Feed Paths, not in the OPDS URL"
            raise ValueError(msg)
        # A feed on another address fails at its first request (``fetch``), before it is sent.
        base = f"{config.url.rstrip('/')}/"
        return [_absolute(base, path) for path in (config.feed_paths or (config.url,))]

    def check_origin(self, url: str) -> None:
        """Refuse a feed on another address: the session would hand it the catalog's credentials."""
        if _origin(url) != _origin(self.config.url):
            # Show both full URLs: when the catalog is reached over http and its feeds link to
            # https (or another port), the host names alone would look the same.
            msg = (
                f"{url} is not on the OPDS URL's address ({self.config.url}); set the OPDS URL "
                "to the address the catalog links to, or correct OPDS Feed Paths"
            )
            raise ValueError(msg)

    def stop_if_abandoned(self) -> None:
        """End a walk whose caller has stopped waiting for it (``abandon``)."""
        if self.abandoned.is_set():
            raise TimeoutError  # nobody reads it: the caller has already failed the read

    def fetch(self, url: str) -> _Feed:
        """One feed, within the request budget."""
        if self.crawl.feeds >= _MAX_FEEDS:
            msg = (
                f"the catalog needs more than {_MAX_FEEDS} feeds; set OPDS Feed Paths to a "
                "feed that lists every book"
            )
            raise ValueError(msg)
        self.check_origin(url)
        feed = self.read_feed(url)
        self.crawl.feeds += 1
        return feed

    def read_feed(self, url: str) -> _Feed:
        """One feed as Atom, or an HTML page as the feeds it advertises.

        Anything unreadable raises: an empty result would let the sync download a book again.
        """
        response = self.get(url)
        try:
            if response.status_code in (401, 403):
                msg = f"{url} answered {response.status_code}: check the OPDS username and password"
                raise ValueError(msg)
            response.raise_for_status()
            if "opds+json" in response.headers.get("Content-Type", "").lower():
                msg = (
                    f"{url} serves OPDS 2.0 (JSON), which the library check does not read; set "
                    "the OPDS URL to the server's OPDS 1.x (Atom) feed"
                )
                raise ValueError(msg)
            body = self.read_body(response, url)
        finally:
            response.close()
        # Relative hrefs are relative to where the feed was finally served from, after redirects.
        return run_blocking_io(
            _read_document, body, response.url or url, url, response.headers.get("Content-Type", "")
        )

    def get(self, url: str) -> requests.Response:
        """GET ``url``, following redirects only on the catalog's address.

        requests would send the next request before the walk could check where it goes.
        """
        for _ in range(_MAX_REDIRECTS + 1):
            self.stop_if_abandoned()
            response = self.session.get(
                url,
                timeout=_REQUEST_TIMEOUT,
                stream=True,
                allow_redirects=False,
                hooks={"response": _close_redirect},
            )
            if not response.is_redirect:
                return response
            target = _absolute(response.url or url, response.headers.get("Location", ""))
            response.close()
            if _origin(target) != _origin(self.config.url):
                msg = (
                    f"{url} redirects to {target}, which is not on the OPDS URL's address "
                    f"({self.config.url}); set the OPDS URL to the address it redirects to"
                )
                raise ValueError(msg)
            url = target
        msg = f"{url} redirects more than {_MAX_REDIRECTS} times"
        raise ValueError(msg)

    def read_body(self, response: requests.Response, url: str) -> bytes:
        """Read the decoded body up to the size cap.

        ``read1`` returns what has arrived without waiting for a full chunk, so an abandoned
        walk stops after its next chunk, even when the server trickles its answer.
        """
        body = bytearray()
        while True:
            self.stop_if_abandoned()
            chunk = response.raw.read1(_READ_CHUNK, decode_content=True)
            if not chunk:
                return bytes(body)
            body += chunk
            if len(body) > _MAX_FEED_BYTES:
                msg = f"{url} is larger than {_MAX_FEED_BYTES // (1024 * 1024)} MB"
                raise ValueError(msg)

    def index(self, url: str, feed: _Feed) -> _PageKeys:
        """Add a feed's books to the crawl, each book once however many feeds list it.

        Returns the feed's entry keys, for the page-chain checks in ``walk``.
        """
        crawl = self.crawl
        keys: set[tuple[str, str]] = set()
        for element in feed.entries:
            key = _entry_key(element)
            keys.add(key)
            kind, entry = _index_entry(element, feed.has_acquisition)
            if (key, kind) in self.seen_books:
                # The same book again, from a feed that re-lists it. It may show an ISBN the
                # first copy did not, and the ISBN match comes before the title match.
                place = self.seen_books[key, kind]
                if entry is not None and place is not None:
                    indexed = crawl.entries[place]
                    if not entry.isbns <= indexed.isbns:
                        crawl.entries[place] = replace(indexed, isbns=indexed.isbns | entry.isbns)
                continue
            self.seen_books[key, kind] = len(crawl.entries) if entry is not None else None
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

        if len(crawl.entries) > _MAX_ENTRIES:
            msg = (
                f"the catalog lists more than {_MAX_ENTRIES} books; list only some of its feeds "
                "in OPDS Feed Paths"
            )
            raise ValueError(msg)
        return frozenset(keys)

    def walk(
        self,
        starts: list[str],
        *,
        follow_links: bool = True,
        fetched: Mapping[str, _Feed] | None = None,
    ) -> None:
        """Breadth-first from ``starts``; each feed's own ``next`` page goes first.

        ``follow_links`` off reads ``starts`` and their next pages only, not the feeds they
        link. ``fetched`` holds feeds already read, so they are not requested twice. A page
        chain that stops short of the count its pages reported fails the read.
        """
        prefetched = dict(fetched or {})
        queue = deque(_Queued(url) for url in starts)
        while queue:
            url, previous_page, chain_keys, chain_total, after_repeat, chain_urls = queue.popleft()
            if url in self.seen_urls:
                continue
            self.seen_urls.add(url)
            feed = prefetched.pop(url, None) or self.fetch(url)
            # Off the event loop, like the parse: 20,000 books must not stall the server.
            page_keys = run_blocking_io(self.index, url, feed)

            # A page with nothing new does not end the chain: later pages may still add books.
            # Re-listing books another feed indexed is normal: catalogs list them by author
            # and series.
            listed = chain_keys | page_keys
            reported = chain_total
            if feed.total_results is not None:
                if chain_total is not None and feed.total_results < chain_total:
                    msg = f"{url} reports {feed.total_results} books where an earlier page reported {chain_total}"
                    raise ValueError(msg)
                reported = feed.total_results
            next_url = "" if feed.next_url in self.seen_urls else feed.next_url
            # A "next" back to a page already read ends the chain; back to one of this chain's
            # own pages, it is a loop. A server that ignores its page parameter serves one page
            # again and again: the chain reads on past one repeat and ends at a second.
            chain_urls |= {url}
            loop = feed.next_url in chain_urls
            repeat = bool(page_keys) and page_keys == previous_page
            if next_url and not (repeat and after_repeat):
                queue.appendleft(_Queued(next_url, page_keys, listed, reported, repeat, chain_urls))
            elif reported and len(listed) < reported:
                # The chain ended short of its total. Distinct books are counted because
                # overlapping pages repeat some books, drop others and still add up
                # (Grimmory before v3.6.0).
                msg = (
                    f"the pages of {url} list {len(listed)} different books but report "
                    f"{reported}: {_PAGING_ADVICE}"
                )
                raise ValueError(msg)
            elif (repeat or loop) and not reported:
                # With no total to check, the repeated pages may be all the chain ever served.
                msg = (
                    f"the pages of {url} repeat earlier pages, so the server ignores its "
                    "paging; set OPDS Feed Paths to a feed that lists every book"
                )
                raise ValueError(msg)
            if not follow_links:
                continue
            for link in feed.links:
                # The next page belongs to this chain, handled above.
                if link.rel != "next" and _is_feed_link(link.rel, link.media_type):
                    queue.append(_Queued(link.href))

    def result(self) -> _Crawl:
        """What the finished walk found; raises the walk's error, or when it found no book."""
        if self.error is not None:
            raise self.error
        if not self.crawl.entries:
            msg = (
                f"{self.config.url} listed no book the library check could use "
                f"({self.crawl.feeds} feed(s), {self.crawl.not_books} non-book item(s))"
            )
            raise ValueError(msg)
        return self.crawl


def _crawl(config: _Config) -> _Crawl:
    """Index every ebook in the catalog, or raise when the walk outlasts its time budget.

    The walk runs in a worker thread, so the caller waits no longer than the budget, whatever
    the walk is waiting for. At the deadline this fails the read and abandons the walk
    (``_Walk.abandon``).
    """
    walk = _Walk(config)
    worker = threading.Thread(target=walk.run, name="opds-walk", daemon=True)
    worker.start()
    try:
        worker.join(_MAX_CRAWL_SECONDS)
        if worker.is_alive():
            msg = (
                f"reading {config.url} took more than {_MAX_CRAWL_SECONDS} seconds; set OPDS Feed "
                "Paths to a feed that lists every book"
            )
            raise ValueError(msg)
    finally:
        walk.abandon()  # also when the caller itself is interrupted while it waits
    return walk.result()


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

        It changes with the URL, credentials or feed paths, so saving new settings
        re-indexes at once. OPDS has no cheap token for content changes.
        """
        config = _config(self._overrides)
        joined = "\n".join(
            (
                config.url,
                config.username,
                config.password,
                ",".join(config.feed_paths),
            )
        )
        return hashlib.sha256(joined.encode()).hexdigest()

    def fetch_entries(self) -> list[LibraryEntry]:
        return _crawl(_config(self._overrides)).entries


def check_connection(overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The Test button: read the catalog with the form's values and report counts.

    Unlike the other libraries' Test buttons, it does not store what it reads in the shared
    index. Otherwise a catalog that was tested but never saved could answer lookups meant
    for the saved one.
    """
    config = _config(overrides)
    try:
        crawl = _crawl(config)
    except Exception as exc:  # noqa: BLE001 - surface any error to the user
        return {"success": False, "message": f"{_describe(config)}: {exc}"}
    parts = [f"indexed {len(crawl.entries)} book(s) from {crawl.feeds} feed(s)"]
    if crawl.source:
        parts[0] += f" through its {crawl.source} feed"
    if crawl.audio_only:
        parts.append(f"{crawl.audio_only} audio-only item(s) skipped")
    if crawl.samples:
        parts.append(f"{crawl.samples} sample- or purchase-only item(s) skipped")
    if crawl.unclassified:
        parts.append(
            f"{crawl.unclassified} item(s) in a format Shelfmark does not recognize counted as owned"
        )
    if crawl.not_books:
        parts.append(f"{crawl.not_books} non-book item(s) skipped")
    return {"success": True, "message": f"{_describe(config)}: {', '.join(parts)}."}
