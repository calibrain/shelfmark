"""Project Gutenberg search and download.

Gutenberg's books are public domain, so this provider needs no mirror and no bypass. It
searches the site's OPDS catalog, which takes a ``l.<code>`` term to restrict a search to
one language, and downloads the EPUB 3 (with images) the site builds for every book.

Download URLs are rebuilt from the numeric book ID in the record, never taken from the
record itself, so a stored task cannot point the server at another host.
"""

import re
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import requests
from defusedxml import ElementTree as DefusedElementTree
from defusedxml.common import DefusedXmlException

from shelfmark.core import search_deadline
from shelfmark.core.config import config
from shelfmark.core.languages import normalize_language
from shelfmark.core.logger import setup_logger
from shelfmark.download import network
from shelfmark.release_sources import BrowseRecord
from shelfmark.release_sources.direct_download.common import DirectDownloadUnavailableError
from shelfmark.release_sources.direct_download.public_domain import (
    API_HEADERS,
    API_TIMEOUT,
    EPUB_FORMAT,
    download_epub,
    epub_is_wanted,
    search_queries,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from threading import Event

    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata

logger = setup_logger(__name__)

PROVIDER_ID = "gutenberg"
BASE_URL = "https://www.gutenberg.org"
_HOSTS = frozenset({"www.gutenberg.org", "gutenberg.org"})
_ATOM = "{http://www.w3.org/2005/Atom}"
_BOOK_ID_PATTERN = re.compile(r"/ebooks/(\d+)(?:\.opds)?$")
# Gutenberg suffixes non-English titles with the language's English name: "Germinal (French)".
_LANGUAGE_SUFFIX_PATTERN = re.compile(r"\s*\(([A-Za-z][A-Za-z ]+)\)\s*$")
MAX_RESULTS = 25


def search_url() -> str:
    return f"{BASE_URL}/ebooks/search.opds/"


def book_page_url(book_id: str) -> str:
    return f"{BASE_URL}/ebooks/{book_id}"


def epub_url(book_id: str) -> str:
    return f"{BASE_URL}/ebooks/{book_id}.epub3.images"


def cover_url(book_id: str) -> str:
    return f"{BASE_URL}/cache/epub/{book_id}/pg{book_id}.cover.medium.jpg"


def split_language_suffix(title: str) -> tuple[str, str | None]:
    """Return the title without Gutenberg's language suffix, and that language's code."""
    match = _LANGUAGE_SUFFIX_PATTERN.search(title)
    if match:
        code = normalize_language(match.group(1))
        if code:
            return title[: match.start()].strip(), code
    return title.strip(), None


def parse_opds_search(content: bytes) -> list[BrowseRecord]:
    """Parse an OPDS search feed into one EPUB record per book.

    Navigation entries ("sort by...", "next page") carry no ``/ebooks/<id>`` link and are
    skipped. A title without a language suffix is English on Gutenberg, but that is left
    unset rather than assumed.
    """
    try:
        root = DefusedElementTree.fromstring(content)
    except (DefusedElementTree.ParseError, DefusedXmlException) as e:
        msg = f"Project Gutenberg returned an unreadable search feed: {e}"
        raise DirectDownloadUnavailableError(msg) from e

    records: list[BrowseRecord] = []
    for entry in root.iter(f"{_ATOM}entry"):
        match = _BOOK_ID_PATTERN.search((entry.findtext(f"{_ATOM}id") or "").strip())
        if not match:
            continue
        book_id = match.group(1)
        title, language = split_language_suffix(entry.findtext(f"{_ATOM}title") or "")
        if not title:
            continue
        records.append(
            BrowseRecord(
                id=f"{PROVIDER_ID}:{book_id}",
                title=title,
                source="direct_download",
                author=(entry.findtext(f"{_ATOM}content") or "").strip() or None,
                publisher="Project Gutenberg",
                language=language,
                content="book (unknown)",
                format=EPUB_FORMAT,
                preview=cover_url(book_id),
                source_url=book_page_url(book_id),
            )
        )
        if len(records) >= MAX_RESULTS:
            break
    return records


class GutenbergProvider:
    """Project Gutenberg provider: public-domain EPUBs, searched through OPDS."""

    id = PROVIDER_ID
    display_name = "Project Gutenberg"

    def is_enabled(self) -> bool:
        return bool(config.get("GUTENBERG_ENABLED", False))

    def handles(self, url: str) -> bool:
        return (urlparse(url).hostname or "").lower().rstrip(".") in _HOSTS

    def _search_once(self, query: str, language: str | None) -> list[BrowseRecord]:
        terms = f"{query} l.{language}" if language else query
        try:
            response = network.get_session().get(
                search_url(), params={"query": terms}, headers=API_HEADERS, timeout=API_TIMEOUT
            )
            response.raise_for_status()
        except requests.exceptions.RequestException as e:
            msg = f"Unable to reach Project Gutenberg: {e}"
            raise DirectDownloadUnavailableError(msg) from e
        return parse_opds_search(response.content)

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[BrowseRecord]:
        """Search each query in its languages, stopping at the first query that finds books."""
        del book, expand_search
        if content_type != "ebook" or not epub_is_wanted(plan.source_filters):
            return []

        for query in search_queries(plan):
            if search_deadline.expired():
                logger.info("Release search budget spent; skipping remaining Gutenberg queries")
                break
            records: dict[str, BrowseRecord] = {}
            for language in query.languages or (None,):
                for record in self._search_once(query.text, language):
                    records.setdefault(record.id, record)
            if records:
                logger.info("Found %s Project Gutenberg releases for %r", len(records), query.text)
                return list(records.values())
        return []

    def download(
        self,
        book_info: BrowseRecord,
        book_path: Path,
        progress_callback: Callable[[float], None] | None,
        cancel_flag: Event | None,
        status_callback: Callable[[str, str | None], None] | None,
    ) -> str | None:
        """Download the book's EPUB. Returns the file URL, or None on failure."""
        prefix, _, book_id = book_info.id.partition(":")
        if prefix != PROVIDER_ID or not book_id.isdigit():
            msg = f"Not a Project Gutenberg record: {book_info.id!r}"
            raise RuntimeError(msg)
        if not self.is_enabled():
            msg = "Project Gutenberg is not enabled"
            raise RuntimeError(msg)

        url = epub_url(book_id)
        try:
            saved = download_epub(
                url,
                book_path,
                source_name=self.display_name,
                progress_callback=progress_callback,
                cancel_flag=cancel_flag,
                status_callback=status_callback,
            )
        except (requests.exceptions.RequestException, OSError) as e:
            logger.warning("Project Gutenberg download failed for %s: %s", url, e)
            return None
        return url if saved else None
