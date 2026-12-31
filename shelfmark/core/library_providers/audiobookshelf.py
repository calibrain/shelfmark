"""Audiobookshelf library provider.

Fetches the libraries of an Audiobookshelf (ABS) server over its REST API, with title,
author, ISBN and ASIN per item. ABS metadata is often messy (titles are raw folder
names, the author is frequently empty), so each item is tokenized from title, author and
folder path.

An item is held as an audiobook when it has audio files and as an ebook when it has an
ebook file - one item can carry both, and a server can keep its audiobooks and ebooks in
separate libraries. Each entry therefore records the formats it holds, so the ownership
check, series gaps and automatic downloads answer per format.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from shelfmark.core.config import config as app_config
from shelfmark.core.library_providers import LibraryEntry, setting
from shelfmark.core.text_match import isbn_variants, tokens
from shelfmark.core.utils import normalize_http_url

if TYPE_CHECKING:
    from collections.abc import Mapping

    import requests

_REQUEST_TIMEOUT = 15
_ITEMS_PAGE_LIMIT = 500

# "Alex Cross 02: ", "DCC 1: ", "Reacher 19.5: ": a short label, a number and a colon.
_SERIES_PREFIX = re.compile(r"^(?P<label>[^\d:]{1,40}?)\s+(?P<number>\d+(?:\.\d+)?)\s*:\s*(?=\S)")
# The media fields that report a format: counts on the item list, file objects on one item.
_AUDIO_MARKERS = ("numAudioFiles", "audioFiles", "numTracks")
_EBOOK_MARKERS = ("ebookFormat", "ebookFile", "numEbooks")


class _LibraryEntries(list[LibraryEntry]):
    """A listing that knows whether its empty result was explicitly confirmed."""

    def __init__(self, entries: list[LibraryEntry], *, authoritative_empty: bool) -> None:
        super().__init__(entries)
        self.authoritative_empty = authoritative_empty


def _selected_libraries(libraries: object, lib_ids: list[str]) -> list[dict[str, Any]]:
    """The book libraries to index: configured ids, or every book library."""
    if not isinstance(libraries, list):
        return []
    selected: list[dict[str, Any]] = []
    for lib in libraries:
        if not isinstance(lib, dict):
            continue
        lib_id = lib.get("id")
        if not lib_id:
            continue
        # Only book libraries: a podcast library has no audio or ebook files and its
        # items carry none of the format markers, so listing its id by hand must not
        # index its podcasts as books.
        if lib.get("mediaType") != "book":
            continue
        if lib_ids and lib_id not in lib_ids:
            continue
        selected.append(lib)
    return selected


def _timestamp(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _fetch_library_fingerprint(url: str, token: str, lib_ids: list[str]) -> tuple[Any, ...]:
    """A cheap change marker: item count plus scan/update times per selected library.

    Audiobookshelf updates an item count as soon as the watcher adds or deletes a book;
    ``lastScan`` / ``lastUpdate`` catch rescans and settings changes. The item request asks
    for one row only, so polling this is cheap compared with re-indexing the whole shelf.
    """
    session = _session(url, token)
    resp = session.get(f"{url}/api/libraries", timeout=_REQUEST_TIMEOUT)
    resp.raise_for_status()
    payload = resp.json()
    libraries = payload.get("libraries", []) if isinstance(payload, dict) else []
    selected = _selected_libraries(libraries, lib_ids)

    fingerprint: list[tuple[str, int | None, int | None, int | None]] = []
    for lib in selected:
        lib_id = str(lib["id"])
        resp = session.get(
            f"{url}/api/libraries/{lib_id}/items",
            params={"limit": 1, "page": 0},
            timeout=_REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        total = data.get("total") if isinstance(data, dict) else None
        item_count = total if isinstance(total, int) and not isinstance(total, bool) else None
        fingerprint.append(
            (
                lib_id,
                item_count,
                _timestamp(lib.get("lastScan")),
                _timestamp(lib.get("lastUpdate")),
            )
        )
    return tuple(fingerprint)


def _config(overrides: Mapping[str, Any] | None = None) -> tuple[bool, str, str, list[str]]:
    enabled = bool(setting(app_config, "LIBRARY_CHECK_AUDIOBOOKSHELF_ENABLED", False, overrides))
    url = normalize_http_url(str(setting(app_config, "AUDIOBOOKSHELF_URL", "", overrides) or ""))
    token = str(setting(app_config, "AUDIOBOOKSHELF_TOKEN", "", overrides) or "").strip()
    lib_ids_raw = str(setting(app_config, "AUDIOBOOKSHELF_LIBRARY_IDS", "", overrides) or "")
    lib_ids = [s.strip() for s in lib_ids_raw.split(",") if s.strip()]
    return enabled, url, token, lib_ids


def _session(url: str, token: str) -> requests.Session:
    """A session for one Audiobookshelf server, signed in with its API token.

    The proxy and certificate rules come from ``NetworkSession`` per request, so a LAN
    server goes direct and ``CERTIFICATE_VALIDATION=disabled_local`` covers it.
    """
    from shelfmark.download.network import NetworkSession

    del url  # the rules read each request's own URL
    session = NetworkSession()
    session.headers.update({"Authorization": f"Bearer {token}"})
    return session


# The minified item metadata carries the series as one string, "Name #sequence" per
# series joined with ", " (Audiobookshelf's Book.seriesName). Both parts are free text:
# a name can hold commas ("Love, Death & Robots #1") and a sequence can hold spaces
# ("Books 1-3"), so the first " #" ends the name and the next comma ends the sequence.
_FIRST_SERIES_WITH_SEQUENCE = re.compile(r"^(?P<name>.+?)\s+#(?P<sequence>[^,]*)")


def _parse_series_name(value: object) -> tuple[str | None, float | None]:
    """The first series in a ``seriesName`` string, and its position when numeric."""
    text = str(value or "").strip()
    if not text:
        return None, None
    match = _FIRST_SERIES_WITH_SEQUENCE.match(text)
    if not match:
        # No sequence anywhere, so the entries are bare names joined with ", ".
        first = text.split(", ", 1)[0].strip()
        return first or None, None
    name = match["name"].strip()
    try:
        position: float | None = float(match["sequence"].strip())
    except ValueError:
        position = None
    return name or None, position


def _count(value: object) -> int:
    """A count from a server payload; anything that is not a number is zero."""
    if isinstance(value, bool):
        return 0
    try:
        return int(value)  # type: ignore[arg-type]
    except TypeError, ValueError:
        return 0


def _item_content_types(media: dict[str, Any]) -> frozenset[str]:
    """The formats one Audiobookshelf item is held as.

    The item list carries ``numAudioFiles`` and ``ebookFormat``; a single-item read
    carries ``audioFiles`` and ``ebookFile`` instead, so either spelling counts. An item
    the server reports as holding no audio is not an audiobook: with no ebook marker
    either (an ebook whose file is not linked yet) it is kept as an ebook. Only a media
    payload with none of the markers at all (an older server, a sparse fixture) falls
    back to audiobook, which is all Shelfmark read from Audiobookshelf before ebooks
    were supported.
    """
    has_audio = (
        _count(media.get("numAudioFiles")) > 0
        or bool(media.get("audioFiles"))
        or _count(media.get("numTracks")) > 0
    )
    has_ebook = (
        bool(media.get("ebookFormat"))
        or bool(media.get("ebookFile"))
        or _count(media.get("numEbooks")) > 0
    )
    if has_audio or has_ebook:
        return frozenset(
            name for name, held in (("audiobook", has_audio), ("ebook", has_ebook)) if held
        )
    if any(key in media for key in (*_AUDIO_MARKERS, *_EBOOK_MARKERS)):
        return frozenset({"ebook"})
    return frozenset({"audiobook"})


def _item_to_entry(item: dict[str, Any]) -> LibraryEntry:
    media = item.get("media") or {}
    meta = media.get("metadata") or {}
    title = meta.get("title") or ""
    author = meta.get("authorName") or ""
    rel_path = item.get("relPath") or ""
    shown_title = title
    item_tags = frozenset(
        str(tag) for tag in (media.get("tags") or []) if isinstance(tag, str) and tag
    )

    context_tok = set(tokens(author))
    # Audiobookshelf keeps the subtitle out of the title, so a search that carries the
    # subtitle in its title ("The End of Craving: Recovering the Lost Wisdom of Eating
    # Well") finds the book only if its words are on the entry. As context they do not
    # make a title-only search for the book look like a different work.
    context_tok |= set(tokens(meta.get("subtitle") or ""))
    series_name, series_index = _parse_series_name(meta.get("seriesName"))
    # As in the Calibre provider, so a searched title that names the series still matches
    # a library whose folders don't.
    context_tok |= set(tokens(series_name or ""))
    # A book in a series is often titled "Alex Cross 02: Kiss the Girls" so players that
    # ignore the series number still show the order. Those leading words name the series,
    # not another work, so they go with the author as context.
    prefix = _SERIES_PREFIX.match(title) if series_name else None
    if prefix:
        context_tok |= set(tokens(f"{prefix['label']} {prefix['number']}"))
        title = title[prefix.end() :]
        if series_index is None:
            # No sequence in the series field; the label's number is the next best thing.
            series_index = float(prefix["number"])
    title_tok = set(tokens(title))
    tok = title_tok | context_tok | set(tokens(rel_path))

    asin = str(meta.get("asin") or "").strip().upper()
    return LibraryEntry(
        frozenset(tok),
        isbn_variants(meta.get("isbn")),
        frozenset({asin} if asin else set()),
        frozenset(),
        frozenset(title_tok),
        frozenset(context_tok),
        item_id=str(item.get("id") or ""),
        title=shown_title,
        author=str(author).strip() or None,
        tags=item_tags,
        series_name=series_name,
        series_index=series_index,
        content_types=_item_content_types(media),
    )


def _fetch_library_entries(url: str, token: str, lib_ids: list[str]) -> list[LibraryEntry]:
    session = _session(url, token)

    resp = session.get(f"{url}/api/libraries", timeout=_REQUEST_TIMEOUT)
    resp.raise_for_status()
    payload = resp.json()
    libraries = payload.get("libraries", []) if isinstance(payload, dict) else []
    selected = _selected_libraries(libraries, lib_ids)

    entries: list[LibraryEntry] = []
    saw_items = False
    confirmed_empty = 0
    for lib in selected:
        lib_id = str(lib["id"])
        page = 0
        while True:
            resp = session.get(
                f"{url}/api/libraries/{lib_id}/items",
                params={"limit": _ITEMS_PAGE_LIMIT, "page": page},
                timeout=_REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            data = resp.json()
            results = data.get("results") if isinstance(data, dict) else None
            if not isinstance(results, list):
                # An answer without an item list is not an empty library.
                msg = f"Audiobookshelf's item list for library {lib_id} has an unexpected shape"
                raise TypeError(msg)
            raw_total = data.get("total")
            total = (
                raw_total
                if isinstance(raw_total, int) and not isinstance(raw_total, bool)
                else None
            )
            if page == 0 and not results and total:
                msg = f"Audiobookshelf reports {total} items in library {lib_id} but listed none"
                raise ValueError(msg)
            if page == 0 and not results and total == 0:
                confirmed_empty += 1
            if results:
                saw_items = True
            # An item the server flags as missing has no file on disk: counting it as
            # owned would hide the book from the user who actually needs a copy.
            entries.extend(_item_to_entry(item) for item in results if not item.get("isMissing"))
            page += 1
            if not results:
                break
            if total is not None and total > 0:
                if page * _ITEMS_PAGE_LIMIT >= total:
                    break
            elif len(results) < _ITEMS_PAGE_LIMIT:
                # A page count the server omits or zeroes is not a reason to stop early:
                # only a short page says the library is exhausted.
                break

    return _LibraryEntries(
        entries,
        authoritative_empty=bool(selected)
        and not entries
        and (saw_items or confirmed_empty == len(selected)),
    )


def search_books(
    title: str,
    author: str,
    provider: str,
    *,
    timeout: float = _REQUEST_TIMEOUT,
    overrides: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Ask Audiobookshelf's metadata search (``GET /api/search/books``) about a book.

    ``provider`` names one of the server's metadata providers: ``audible`` is the US
    store, ``audible.uk`` the UK one. The result is the server's list of matches, best
    first, each with at least ``title``, ``author`` and (for Audible) ``asin``. Raises
    ValueError without a URL and token, and the requests error when the server or the
    store fails; the caller decides what an error means.
    """
    _enabled, url, token, _lib_ids = _config(overrides)
    if not url or not token:
        raise ValueError("Set the Audiobookshelf URL and token first.")
    resp = _session(url, token).get(
        f"{url}/api/search/books",
        params={"title": title, "author": author, "provider": provider},
        timeout=timeout,
    )
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, list):
        msg = "Audiobookshelf answered the book search with something other than a list"
        raise ValueError(msg)  # noqa: TRY004 - a bad answer from the server, not a bad argument
    return [item for item in payload if isinstance(item, dict)]


FORBIDDEN_MESSAGE = (
    "Audiobookshelf refused the request (403): the API token's user needs access to "
    "the library and the 'Can update' permission to change tags."
)


class AudiobookshelfForbiddenError(PermissionError):
    """Audiobookshelf answered 403: the token's user may not read or update library items."""


def _item_tags(payload: dict[str, Any]) -> list[str]:
    media = payload.get("media") or {}
    return [tag for tag in (media.get("tags") or []) if isinstance(tag, str) and tag]


class AudiobookshelfTagClient:
    """Read and replace one item's tag list over the REST API.

    ``PATCH /api/items/<id>/media`` takes a Book payload whose ``tags`` is the whole
    list, so a write always starts from a fresh ``GET /api/items/<id>`` rather than
    the cached index: a tag someone added in Audiobookshelf a minute ago survives. A tag added
    between that read and the write is replaced, because the API takes the whole list and has
    no version precondition.
    Audiobookshelf refuses the PATCH with 403 when the token's user lacks the update
    permission, and refuses the GET when it lacks access to the item's library; both
    surface as :class:`AudiobookshelfForbiddenError`.
    """

    def __init__(self, overrides: Mapping[str, Any] | None = None) -> None:
        _enabled, url, token, _lib_ids = _config(overrides)
        if not url or not token:
            raise ValueError("Set the Audiobookshelf URL and token first.")
        self._url = url
        self._session = _session(url, token)

    def tags(self, item_id: str) -> list[str]:
        resp = self._session.get(f"{self._url}/api/items/{item_id}", timeout=_REQUEST_TIMEOUT)
        if resp.status_code == 403:
            raise AudiobookshelfForbiddenError(FORBIDDEN_MESSAGE)
        resp.raise_for_status()
        return _item_tags(resp.json())

    def set_tags(self, item_id: str, tags: list[str]) -> None:
        resp = self._session.patch(
            f"{self._url}/api/items/{item_id}/media",
            json={"tags": list(tags)},
            timeout=_REQUEST_TIMEOUT,
        )
        if resp.status_code == 403:
            raise AudiobookshelfForbiddenError(FORBIDDEN_MESSAGE)
        resp.raise_for_status()


class AudiobookshelfLibrary:
    """Audiobook and ebook ownership via the Audiobookshelf REST API."""

    name = "audiobookshelf"
    display_name = "Audiobookshelf"
    content_types = frozenset({"audiobook", "ebook"})
    # Checking the item count costs one request per library, so search pages reuse it briefly.
    fingerprint_cache_seconds = 5

    def __init__(self, overrides: Mapping[str, Any] | None = None) -> None:
        self._overrides = overrides

    def is_enabled(self) -> bool:
        enabled, url, token, _lib_ids = _config(self._overrides)
        return enabled and bool(url) and bool(token)

    def describe(self) -> str:
        _enabled, url, _token, _lib_ids = _config(self._overrides)
        return f"Audiobookshelf at {url}" if url else "Audiobookshelf"

    def fingerprint(self) -> object | None:
        enabled, url, token, lib_ids = _config(self._overrides)
        if not enabled or not url or not token:
            return None
        return _fetch_library_fingerprint(url, token, lib_ids)

    def fetch_entries(self) -> list[LibraryEntry]:
        _enabled, url, token, lib_ids = _config(self._overrides)
        if not url or not token:
            msg = "Set the Audiobookshelf URL and token first."
            raise ValueError(msg)
        return _fetch_library_entries(url, token, lib_ids)
