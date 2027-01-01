"""Grimmory library provider.

Lists the books of a Grimmory (formerly BookLore) server over its REST API, signed in
with the same URL, username and password as the Grimmory upload output
(``BOOKLORE_HOST``, ``BOOKLORE_USERNAME``, ``BOOKLORE_PASSWORD``). Each book is matched
on ISBN, then on title and author like the Calibre provider.

Grimmory titles often come from file names and carry more than the work's name:
"The Lost Metal--A Mistborn Novel", "Old Kingdom 01 - Sabriel", "Fire with Fire,
Second Edition". Those extra words name a subtitle, a series or an edition, not
another work, so they go with the author as context instead of into the title set.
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

_REQUEST_TIMEOUT = 30

# "Title--Subtitle", the way Calibre-style file names join the two.
_SUBTITLE_SEPARATOR = re.compile(r"\s*--\s*")
# A numbered parenthetical is series or volume metadata by convention, as in the Calibre
# provider: "Of Shadow and Sea (The Elder Empire: Shadow Book 1)".
_NUMBERED_PARENTHETICAL = re.compile(r"[(\[][^)\]]*\d[^)\]]*[)\]]")
# "Fire with Fire, Second Edition": an edition named after the title.
_EDITION_SUFFIX = re.compile(
    r",?\s+(?P<edition>(?:\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|revised|"
    r"expanded|updated|anniversary)\s+edition)\s*$",
    re.IGNORECASE,
)
# "Old Kingdom 01 - Sabriel": a series label and number before a spaced dash.
_SERIES_PREFIX = re.compile(r"^(?P<label>[^\d:]{1,40}?)\s+(?P<number>\d+(?:\.\d+)?)\s+-\s+(?=\S)")


def _config(overrides: Mapping[str, Any] | None = None) -> tuple[bool, str, str, str, str]:
    enabled = bool(setting(app_config, "LIBRARY_CHECK_GRIMMORY_ENABLED", False, overrides))
    # The login lives on the Downloads tab, so it is always the saved one: unsaved form
    # values never redirect the saved password to another address.
    url = normalize_http_url(str(app_config.get("BOOKLORE_HOST", "") or ""))
    username = str(app_config.get("BOOKLORE_USERNAME", "") or "").strip()
    password = str(app_config.get("BOOKLORE_PASSWORD", "") or "")
    # Unlike ``setting()``, a blank form value counts here: blank means every library.
    if overrides is not None and "GRIMMORY_LIBRARY_IDS" in overrides:
        ids_raw = str(overrides["GRIMMORY_LIBRARY_IDS"] or "")
    else:
        ids_raw = str(app_config.get("GRIMMORY_LIBRARY_IDS", "") or "")
    return enabled, url, username, password, ids_raw


def _library_ids(ids_raw: str) -> set[int]:
    """The library IDs in a comma-separated setting; an empty set means every library.

    A part that is not a number is an error rather than skipped: dropping it could leave
    no IDs at all, which would quietly widen a restriction to every library.
    """
    parts = [part.strip() for part in ids_raw.split(",") if part.strip()]
    invalid = [part for part in parts if not part.isdigit()]
    if invalid:
        msg = f"Grimmory library IDs must be numbers; not {', '.join(invalid)}"
        raise ValueError(msg)
    return {int(part) for part in parts}


def _session(url: str) -> requests.Session:
    """A session for one Grimmory server.

    The proxy and certificate rules come from ``NetworkSession`` per request, so a LAN
    server goes direct and ``CERTIFICATE_VALIDATION=disabled_local`` covers it.
    """
    from shelfmark.download.network import NetworkSession

    del url  # the rules read each request's own URL
    return NetworkSession()


def _login(session: requests.Session, url: str, username: str, password: str) -> str:
    resp = session.post(
        f"{url}/api/v1/auth/login",
        json={"username": username, "password": password},
        timeout=_REQUEST_TIMEOUT,
    )
    if resp.status_code in {401, 403}:
        msg = "Grimmory rejected the username or password"
        raise ValueError(msg)
    resp.raise_for_status()
    payload = resp.json()
    token = payload.get("accessToken") if isinstance(payload, dict) else None
    if not token:
        msg = "Grimmory did not return an access token"
        raise ValueError(msg)
    return str(token)


def _author_names(value: object) -> list[str]:
    """Author names from Grimmory's ``authors``, a list of names or of ``{"name": ...}``."""
    if not isinstance(value, list):
        return []
    names = [item.get("name") if isinstance(item, dict) else item for item in value]
    return [str(name).strip() for name in names if name and str(name).strip()]


def _split_title(title: str) -> tuple[str, list[str]]:
    """The work's own title, and the subtitle, series and edition words cut from it."""
    extra: list[str] = []
    original = title.strip()
    head, *rest = _SUBTITLE_SEPARATOR.split(title.strip(), maxsplit=1)
    if rest and head:
        title, extra = head, [*extra, *rest]
    if (edition := _EDITION_SUFFIX.search(title)) and edition.start() > 0:
        extra.append(edition["edition"])
        title = title[: edition.start()]
    if prefix := _SERIES_PREFIX.match(title):
        extra.append(f"{prefix['label']} {prefix['number']}")
        title = title[prefix.end() :]
    work = _NUMBERED_PARENTHETICAL.sub(" ", title).strip()
    if not tokens(work):
        # Nothing outside the brackets, so they name the work itself. An empty title set
        # would let any shorter search by the same author match.
        return original, []
    extra.extend(_NUMBERED_PARENTHETICAL.findall(title))
    return work, extra


def _series_index(value: object) -> float | None:
    """Grimmory's ``seriesNumber``, the book's position in its series."""
    return float(value) if isinstance(value, int | float) else None


def _has_ebook_file(book: dict[str, Any]) -> bool:
    """Whether a book has a file to read, not only audio or a physical copy."""
    files = [book.get("primaryFile"), *(book.get("alternativeFormats") or [])]
    return any(isinstance(file, dict) and file.get("bookType") != "AUDIOBOOK" for file in files)


def _book_to_entry(book: dict[str, Any]) -> LibraryEntry:
    meta = book.get("metadata") or {}
    shown_title = str(meta.get("title") or book.get("title") or "")
    title, extra = _split_title(shown_title)
    authors = _author_names(meta.get("authors"))
    series_name = str(meta.get("seriesName") or "").strip() or None

    title_tok = set(tokens(title))
    context_tok = set(tokens(" ".join([*authors, *extra, series_name or ""])))
    isbns = isbn_variants(meta.get("isbn13")) | isbn_variants(meta.get("isbn10"))
    return LibraryEntry(
        frozenset(title_tok | context_tok),
        frozenset(isbns),
        frozenset(),
        frozenset(),
        frozenset(title_tok),
        frozenset(context_tok),
        item_id=str(book.get("id") or ""),
        title=shown_title,
        author=authors[0] if authors else None,
        series_name=series_name,
        series_index=_series_index(meta.get("seriesNumber")) if series_name else None,
    )


def _fetch_entries(
    url: str, username: str, password: str, library_ids: set[int]
) -> list[LibraryEntry]:
    session = _session(url)
    token = _login(session, url, username, password)
    resp = session.get(
        f"{url}/api/v1/books",
        headers={"Authorization": f"Bearer {token}"},
        timeout=_REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    books = resp.json()
    if not isinstance(books, list):
        # An answer without a book list is not an empty library.
        msg = "Grimmory's book list has an unexpected shape"
        raise TypeError(msg)
    return [
        _book_to_entry(book)
        for book in books
        if isinstance(book, dict)
        and (not library_ids or book.get("libraryId") in library_ids)
        and _has_ebook_file(book)
    ]


class GrimmoryLibrary:
    """Ebook ownership via the Grimmory REST API."""

    name = "grimmory"
    display_name = "Grimmory"
    content_types = frozenset({"ebook"})

    def __init__(self, overrides: Mapping[str, Any] | None = None) -> None:
        self._overrides = overrides

    def is_enabled(self) -> bool:
        enabled, url, username, password, _ids_raw = _config(self._overrides)
        return enabled and bool(url) and bool(username) and bool(password)

    def describe(self) -> str:
        _enabled, url, _username, _password, _ids_raw = _config(self._overrides)
        return f"Grimmory at {url}" if url else "Grimmory"

    def fingerprint(self) -> tuple[str, str, tuple[int, ...]]:
        """The server, user and libraries the index answers for.

        Grimmory has no cheap change token, so this names the selection instead: saving
        another server, user or set of libraries re-indexes at once rather than after the
        cache expires.
        """
        _enabled, url, username, _password, ids_raw = _config(self._overrides)
        return url, username, tuple(sorted(_library_ids(ids_raw)))

    def fetch_entries(self) -> list[LibraryEntry]:
        _enabled, url, username, password, ids_raw = _config(self._overrides)
        if not url or not username or not password:
            msg = "Set the Grimmory URL, username and password first (Downloads > Grimmory)."
            raise ValueError(msg)
        return _fetch_entries(url, username, password, _library_ids(ids_raw))
