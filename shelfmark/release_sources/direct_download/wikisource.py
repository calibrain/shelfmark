"""Wikisource search and download.

Wikisource hosts public-domain texts, one wiki per language (``fr.wikisource.org``...).
This provider searches the wiki of each requested language through the MediaWiki API and
downloads EPUBs built by WS Export (https://ws-export.wmcloud.org), Wikisource's own export
tool. No mirror and no bypass are involved.

A full-text search mostly hits chapters ("Germinal/Partie I/Chapitre 4"), so hits are
folded into the work they belong to:

1. A hit is mapped to its top-level page ("Germinal") when that page exists and is not a
   disambiguation page, since exporting it exports the whole work.
2. When the top-level page does not exist (multi-volume editions are often only split into
   volumes), the hit is mapped to its first-level subpage ("Title (1889)/tome 2").
3. Works whose title has nothing to do with the searched title (an encyclopedia article
   that mentions the author) are dropped, and works that the search also reached through
   their chapters are listed first, since those are real texts rather than lists of
   editions.

Each search costs two API calls per language: the search itself and one lookup of the
top-level pages. Download URLs are rebuilt from the record ID, never taken from the
record, so a stored task cannot point the server at another host.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote, urlencode, urlparse

import requests

from shelfmark.core import search_deadline
from shelfmark.core.config import config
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

PROVIDER_ID = "wikisource"
EXPORT_URL = "https://ws-export.wmcloud.org/"
_EXPORT_HOST = "ws-export.wmcloud.org"
_WIKI_HOST_SUFFIX = ".wikisource.org"
_LANGUAGE_CODE_PATTERN = re.compile(r"^[a-z]{2,3}$")
# Wikisource has no English-only default; a reader with no language preference gets the
# English wiki, the largest one.
DEFAULT_LANGUAGE = "en"
SEARCH_LIMIT = 30
MAX_RESULTS_PER_LANGUAGE = 10
_EDITION_SUFFIX_PATTERN = re.compile(r"\s*\([^)]*\)\s*$")
_NON_ALNUM_PATTERN = re.compile(r"[^0-9a-z]+")


def api_url(language: str) -> str:
    return f"https://{language}{_WIKI_HOST_SUFFIX}/w/api.php"


def page_url(language: str, title: str) -> str:
    return f"https://{language}{_WIKI_HOST_SUFFIX}/wiki/{quote(title.replace(' ', '_'))}"


def export_url(language: str, title: str) -> str:
    return f"{EXPORT_URL}?{urlencode({'format': 'epub', 'lang': language, 'page': title})}"


def record_id(language: str, title: str) -> str:
    return f"{PROVIDER_ID}:{language}:{quote(title, safe='')}"


def parse_record_id(value: str) -> tuple[str, str] | None:
    """Return ``(language, title)`` from a record ID, or None if it is not one of ours."""
    prefix, _, rest = value.partition(":")
    language, _, quoted_title = rest.partition(":")
    title = unquote(quoted_title)
    if prefix != PROVIDER_ID or not _LANGUAGE_CODE_PATTERN.fullmatch(language) or not title:
        return None
    return language, title


def normalize_title(value: str) -> str:
    """Fold a title for comparison: no accents, case, punctuation or edition suffix."""
    base = _EDITION_SUFFIX_PATTERN.sub("", value)
    decomposed = unicodedata.normalize("NFKD", base.casefold())
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NON_ALNUM_PATTERN.sub(" ", stripped).strip()


def is_relevant(work_title: str, wanted_title: str) -> bool:
    """Whether a work's title matches the searched title, one containing the other."""
    work = normalize_title(work_title.split("/")[0])
    wanted = normalize_title(wanted_title)
    if not work or not wanted:
        return False
    return wanted in work or work in wanted


def display_title(title: str) -> str:
    """Show a volume page as "Title (1889) - tome 2" rather than with its slash."""
    return " - ".join(part.strip() for part in title.split("/") if part.strip())


@dataclass(frozen=True)
class _Work:
    title: str
    reached_through_subpage: bool


def pick_works(
    hits: list[dict[str, Any]],
    top_pages: dict[str, dict[str, Any]],
    redirects: dict[str, str],
    wanted_title: str,
) -> list[str]:
    """Fold search hits into the works they belong to, best first.

    ``hits`` are the search results in rank order, ``top_pages`` the API's view of each
    hit's top-level page (keyed by resolved title) and ``redirects`` maps a requested
    title to the one it redirects to.
    """
    works: dict[str, _Work] = {}
    for hit in sorted(hits, key=lambda page: page.get("index", 0)):
        title = str(hit.get("title") or "")
        if not title or "pageprops" in hit:  # a disambiguation hit leads nowhere
            continue
        parts = title.split("/")
        top = redirects.get(parts[0], parts[0])
        top_page = top_pages.get(top, {})
        if top_page and not top_page.get("missing") and "pageprops" not in top_page:
            work = top
        elif len(parts) > 1:
            work = "/".join(parts[:2])
        else:
            continue
        if not is_relevant(work, wanted_title):
            continue
        through_subpage = title != work  # the hit is a page inside the work
        previous = works.get(work)
        works[work] = _Work(
            work, through_subpage or (previous is not None and previous.reached_through_subpage)
        )
    ranked = sorted(works.values(), key=lambda work: not work.reached_through_subpage)
    return [work.title for work in ranked]


class WikisourceProvider:
    """Wikisource provider: public-domain texts exported to EPUB by WS Export."""

    id = PROVIDER_ID
    display_name = "Wikisource"

    def is_enabled(self) -> bool:
        return bool(config.get("WIKISOURCE_ENABLED", False))

    def handles(self, url: str) -> bool:
        hostname = (urlparse(url).hostname or "").lower().rstrip(".")
        return hostname == _EXPORT_HOST or (
            hostname.endswith(_WIKI_HOST_SUFFIX)
            and bool(_LANGUAGE_CODE_PATTERN.fullmatch(hostname.removesuffix(_WIKI_HOST_SUFFIX)))
        )

    @staticmethod
    def _api(language: str, params: dict[str, Any]) -> dict[str, Any]:
        response = network.get_session().get(
            api_url(language),
            params={**params, "format": "json", "formatversion": 2},
            headers=API_HEADERS,
            timeout=API_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        if "error" in payload:
            msg = f"Wikisource API error: {payload['error'].get('info', payload['error'])}"
            raise requests.exceptions.RequestException(msg)
        return payload

    def _search_language(self, query: str, language: str, wanted_title: str) -> list[str]:
        result = self._api(
            language,
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrnamespace": 0,
                "gsrlimit": SEARCH_LIMIT,
                "prop": "pageprops",
                "ppprop": "disambiguation",
            },
        )
        hits = result.get("query", {}).get("pages", [])
        if not hits:
            return []

        tops = sorted({str(hit.get("title", "")).split("/")[0] for hit in hits} - {""})
        lookup = self._api(
            language,
            {
                "action": "query",
                "titles": "|".join(tops[:50]),
                "prop": "pageprops",
                "ppprop": "disambiguation",
                "redirects": 1,
            },
        ).get("query", {})
        redirects = {item["from"]: item["to"] for item in lookup.get("redirects", [])}
        top_pages = {page["title"]: page for page in lookup.get("pages", []) if "title" in page}
        return pick_works(hits, top_pages, redirects, wanted_title)[:MAX_RESULTS_PER_LANGUAGE]

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[BrowseRecord]:
        """Search each query on each language's wiki, stopping at the first that finds works."""
        del book, expand_search
        if content_type != "ebook" or not epub_is_wanted(plan.source_filters):
            return []

        failures: list[Exception] = []
        for query in search_queries(plan):
            if search_deadline.expired():
                logger.info("Release search budget spent; skipping remaining Wikisource queries")
                break
            records: list[BrowseRecord] = []
            for language in query.languages or (DEFAULT_LANGUAGE,):
                try:
                    works = self._search_language(query.text, language, query.title)
                except (requests.exceptions.RequestException, ValueError) as e:
                    logger.warning("Wikisource (%s) search failed: %s", language, e)
                    failures.append(e)
                    continue
                records.extend(
                    BrowseRecord(
                        id=record_id(language, work),
                        title=display_title(work),
                        source="direct_download",
                        publisher="Wikisource",
                        language=language,
                        content="book (unknown)",
                        format=EPUB_FORMAT,
                        source_url=page_url(language, work),
                    )
                    for work in works
                )
            if records:
                logger.info("Found %s Wikisource releases for %r", len(records), query.text)
                return records

        if failures:
            msg = f"Unable to reach Wikisource: {failures[0]}"
            raise DirectDownloadUnavailableError(msg) from failures[0]
        return []

    def download(
        self,
        book_info: BrowseRecord,
        book_path: Path,
        progress_callback: Callable[[float], None] | None,
        cancel_flag: Event | None,
        status_callback: Callable[[str, str | None], None] | None,
    ) -> str | None:
        """Export the work to EPUB with WS Export. Returns the export URL, or None."""
        parsed = parse_record_id(book_info.id)
        if parsed is None:
            msg = f"Not a Wikisource record: {book_info.id!r}"
            raise RuntimeError(msg)
        if not self.is_enabled():
            msg = "Wikisource is not enabled"
            raise RuntimeError(msg)

        url = export_url(*parsed)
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
            logger.warning("Wikisource export failed for %s: %s", url, e)
            return None
        return url if saved else None
