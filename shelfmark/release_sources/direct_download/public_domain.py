"""Shared helpers for the public-domain Direct Download providers.

Project Gutenberg and Wikisource both search through a public API and serve EPUB files
directly, with no mirror to configure and no Cloudflare in front. They share how a search
plan becomes queries and languages, the User-Agent sent to those APIs, and how a
downloaded file is checked before it is saved.
"""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from shelfmark.config.env import RELEASE_VERSION
from shelfmark.core.languages import normalize_language
from shelfmark.core.logger import setup_logger
from shelfmark.download import network
from shelfmark.release_sources.direct_download.common import (
    MIN_VALID_FILE_SIZE,
    get_supported_formats,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from threading import Event

    from shelfmark.core.models import SearchFilters
    from shelfmark.core.search_plan import ReleaseSearchPlan

logger = setup_logger(__name__)

# Wikimedia asks API clients to identify themselves with a way to reach the project
# (https://meta.wikimedia.org/wiki/User-Agent_policy); Gutenberg gets the same courtesy.
API_USER_AGENT = f"Shelfmark/{RELEASE_VERSION} (+https://github.com/calibrain/shelfmark)"
API_HEADERS = {"User-Agent": API_USER_AGENT, "Accept-Language": "en"}
API_TIMEOUT = (10, 30)
# WS Export builds the EPUB while the request waits, which takes a while for long works.
DOWNLOAD_TIMEOUT = (10, 300)
DOWNLOAD_CHUNK_SIZE = 64 * 1024
# Illustrated Gutenberg editions reach ~100 MB; anything far past that is not a book.
MAX_EPUB_SIZE = 500 * 1024 * 1024

# Each language costs one or two API calls per query, so a reader with a long language
# list does not fan a single search out into dozens of requests.
MAX_SEARCH_LANGUAGES = 3

EPUB_FORMAT = "epub"
# An EPUB is a ZIP whose first entry is an uncompressed "mimetype" file holding exactly
# "application/epub+zip", so both markers sit in the first few dozen bytes.
_ZIP_SIGNATURE = b"PK\x03\x04"
_EPUB_MIMETYPE_ENTRY = b"mimetypeapplication/epub+zip"
_LANGUAGE_CODE_PATTERN = re.compile(r"^[a-z]{2,3}$")


def epub_is_wanted(filters: SearchFilters | None) -> bool:
    """Whether EPUB, the only format these sources serve, passes the format settings."""
    if EPUB_FORMAT not in get_supported_formats():
        return False
    if filters is not None and filters.format:
        return EPUB_FORMAT in {str(fmt).strip().lower() for fmt in filters.format}
    return True


def language_codes(values: list[str] | None) -> list[str]:
    """Normalize languages to ISO 639-1/639-2 codes, keeping order and dropping "all"."""
    codes: list[str] = []
    for value in values or []:
        code = normalize_language(value)
        if code and _LANGUAGE_CODE_PATTERN.fullmatch(code) and code not in codes:
            codes.append(code)
    return codes[:MAX_SEARCH_LANGUAGES]


@dataclass(frozen=True)
class SearchQuery:
    """One query to send: its text, the title it looks for, and the languages to search."""

    text: str
    title: str
    languages: tuple[str, ...]


def search_queries(plan: ReleaseSearchPlan) -> list[SearchQuery]:
    """Return the queries to try, in order.

    A manual search is sent as typed, in the filter's languages or the plan's. Otherwise
    each localized title is tried with the author's surname first, then bare, in the
    languages that title belongs to.
    """
    filters = plan.source_filters
    if plan.manual_query:
        languages = language_codes(filters.lang if filters and filters.lang else plan.languages)
        return [SearchQuery(plan.manual_query, plan.manual_query, tuple(languages))]

    author_words = plan.author.split()
    surname = author_words[-1] if author_words else ""
    queries: list[SearchQuery] = []
    for variant in plan.grouped_title_variants:
        title = variant.title.strip()
        languages = tuple(language_codes(variant.languages or plan.languages))
        for text in (f"{title} {surname}".strip(), title):
            query = SearchQuery(text, title, languages)
            if text and query not in queries:
                queries.append(query)
    return queries


def looks_like_epub(head: bytes) -> bool:
    """Whether the first bytes of a file are those of an EPUB container."""
    return head.startswith(_ZIP_SIGNATURE) and _EPUB_MIMETYPE_ENTRY in head[:128]


def download_epub(
    url: str,
    book_path: Path,
    *,
    source_name: str,
    progress_callback: Callable[[float], None] | None,
    cancel_flag: Event | None,
    status_callback: Callable[[str, str | None], None] | None,
) -> bool:
    """Download ``url`` to ``book_path`` if it really is an EPUB. Returns True on success.

    Not ``http.download_url``: that sends a browser User-Agent, and WS Export sits behind
    an anti-bot wall (Anubis) that challenges browsers but lets identified API clients
    through. The file is streamed to a ``.part`` file next to ``book_path`` and only moved
    into place once it is complete and looks like an EPUB.
    """
    if cancel_flag is not None and cancel_flag.is_set():
        return False
    if status_callback:
        status_callback("resolving", f"Fetching EPUB from {source_name}")

    partial = book_path.with_name(book_path.name + ".part")
    try:
        with network.get_session().get(
            url, headers=API_HEADERS, timeout=DOWNLOAD_TIMEOUT, stream=True
        ) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            if status_callback:
                status_callback("downloading", "")
            size = 0
            with partial.open("wb") as f:
                for chunk in response.iter_content(DOWNLOAD_CHUNK_SIZE):
                    if cancel_flag is not None and cancel_flag.is_set():
                        return False
                    f.write(chunk)
                    size += len(chunk)
                    if size > MAX_EPUB_SIZE:
                        logger.warning("%s file is over %s bytes: %s", source_name, size, url)
                        return False
                    if progress_callback and total:
                        progress_callback(min(100.0, size * 100.0 / total))

        with partial.open("rb") as f:
            head = f.read(128)
        if size < MIN_VALID_FILE_SIZE or not looks_like_epub(head):
            logger.warning(
                "%s returned something other than an EPUB (%s bytes) for %s", source_name, size, url
            )
            return False
        partial.replace(book_path)
        return True
    finally:
        partial.unlink(missing_ok=True)
