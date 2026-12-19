"""Alexandria release source - searches a self-hosted Alexandria index.

Alexandria (https://github.com/jasperweiss/alexandria) is a local SQLite index of Anna's
Archive metadata with its own HTTP API. Each hit maps to one Anna's Archive record whose
file is a member of a collection torrent; the download handler delegates fetching that
single file to Alexandria instead of handing the whole torrent to Shelfmark's torrent
client (see handler.py).
"""

from http import HTTPStatus
from typing import TYPE_CHECKING, Any, ClassVar

import requests

from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import normalize_format
from shelfmark.core.utils import normalize_http_url
from shelfmark.download import network
from shelfmark.release_sources import (
    Release,
    ReleaseProtocol,
    ReleaseSource,
    SourceUnavailableError,
    register_source,
)

if TYPE_CHECKING:
    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata

logger = setup_logger(__name__)

_DEFAULT_URL = "http://localhost:8473"
_DEFAULT_MAX_RESULTS = 25
_MAX_RESULTS_LIMIT = 100
_SEARCH_TIMEOUT = (5, 15)
_HEALTH_TIMEOUT = (2, 4)


def get_base_url() -> str:
    """Return the configured Alexandria base URL without a trailing slash, or ""."""
    raw = config.get("ALEXANDRIA_URL", _DEFAULT_URL)
    if not isinstance(raw, str):
        raw = _DEFAULT_URL
    return normalize_http_url(raw)


def check_health(base_url: str) -> dict[str, Any] | None:
    """Return Alexandria's ``/api/health`` payload, or None when it cannot be read."""
    try:
        response = network.get_session().get(
            f"{base_url.rstrip('/')}/api/health", timeout=_HEALTH_TIMEOUT
        )
    except requests.exceptions.RequestException as exc:
        logger.debug("Alexandria health check failed for %s: %s", base_url, exc)
        return None
    if response.status_code != HTTPStatus.OK:
        logger.debug("Alexandria health check returned %s", response.status_code)
        return None
    try:
        payload: object = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _is_enabled() -> bool:
    """Whether the user explicitly enabled the Alexandria source."""
    return config.get("ALEXANDRIA_ENABLED", False) is True


def _coerce_positive_int(value: object, default: int) -> int:
    """Return a positive integer config value or the provided default."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float) and value > 0:
        return int(value)
    return default


def _max_results() -> int:
    """Configured result limit, clamped to what Alexandria's search endpoint accepts."""
    configured = config.get("ALEXANDRIA_MAX_RESULTS", _DEFAULT_MAX_RESULTS)
    return min(_coerce_positive_int(configured, _DEFAULT_MAX_RESULTS), _MAX_RESULTS_LIMIT)


def _single_language(languages: list[str] | None) -> str | None:
    """Return the language filter to send when the plan names exactly one code."""
    if not languages or len(languages) != 1:
        return None
    code = str(languages[0]).strip().lower()
    if not code or len(code) > 16 or not all(ch.isalnum() or ch == "-" for ch in code):
        return None
    return code


def _build_query_candidates(plan: ReleaseSearchPlan, book: BookMetadata) -> list[str]:
    """Build ordered, de-duplicated search queries from the plan (mirrors Libgen).

    ISBN candidates come first: Alexandria's ``/api/search`` detects an ISBN-13 in ``q``
    and looks it up in its ``record_isbns`` table, which is far more precise than title
    words.
    """
    candidates: list[str] = []
    if plan.manual_query:
        candidates.append(plan.manual_query.strip())
    else:
        candidates.extend(str(isbn or "").strip() for isbn in plan.isbn_candidates)
        if plan.title_variants:
            variant = plan.title_variants[0]
            combined = f"{variant.title} {variant.author}".strip()
            title_only = (variant.title or "").strip()
            if combined:
                candidates.append(combined)
            if title_only and title_only.lower() != combined.lower():
                candidates.append(title_only)
        elif book.title:
            candidates.append(book.title.strip())

    deduped: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = candidate.strip()
        if not normalized or normalized.lower() in seen:
            continue
        seen.add(normalized.lower())
        deduped.append(normalized)
    return deduped


def _format_size(size_bytes: int | None) -> str | None:
    """Human-readable file size in binary units."""
    if size_bytes is None:
        return None
    units = ("B", "KB", "MB", "GB", "TB")
    size = float(size_bytes)
    for unit in units[:-1]:
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _non_negative_int(value: object) -> int | None:
    """Return ``value`` as a non-negative int, or None if it is not a number."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return int(value)


def _is_downloadable(hit: dict[str, Any]) -> bool:
    """Whether Alexandria can serve this hit as one file.

    ``downloadable`` is also true for single-file archive packs (``archive_bytes`` set),
    which ``POST /api/downloads`` refuses with HTTP 400 - those cannot be queued.
    """
    return hit.get("downloadable") is True and hit.get("archive_bytes") is None


def _error_text(response: requests.Response) -> str | None:
    """Read Alexandria's JSON ``error`` message from a failed response, if present."""
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:300] or None
    if isinstance(payload, dict):
        detail = payload.get("error")
        if isinstance(detail, str) and detail.strip():
            return detail.strip()
    return None


@register_source("alexandria")
class AlexandriaSource(ReleaseSource):
    """Release source that searches a self-hosted Alexandria index for ebooks."""

    name = "alexandria"
    display_name = "Alexandria"
    supported_content_types: ClassVar[list[str]] = ["ebook"]

    def is_available(self) -> bool:
        """Available only when explicitly enabled and its health endpoint answers."""
        if not _is_enabled():
            return False
        base_url = get_base_url()
        return bool(base_url) and check_health(base_url) is not None

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[Release]:
        """Search Alexandria for records of a book that can be fetched as one file."""
        if content_type not in self.supported_content_types or not _is_enabled():
            return []

        queries = _build_query_candidates(plan, book)
        if not queries:
            return []
        base_url = get_base_url()
        if not base_url:
            msg = "Alexandria URL is not configured"
            raise SourceUnavailableError(msg)

        max_results = _max_results()
        language = _single_language(plan.languages)
        for query in queries:
            logger.info("Searching Alexandria for: %s", query)
            hits = self._search_hits(base_url, query, max_results, language)
            releases = [
                release
                for release in (self._hit_to_release(hit) for hit in hits if _is_downloadable(hit))
                if release is not None
            ]
            if releases:
                return releases
        return []

    def _search_hits(
        self,
        base_url: str,
        query: str,
        limit: int,
        language: str | None,
    ) -> list[dict[str, Any]]:
        """Query Alexandria's search endpoint and return its raw hit objects."""
        params: dict[str, str | int] = {"q": query, "limit": limit}
        if language:
            params["language"] = language
        try:
            response = network.get_session().get(
                f"{base_url}/api/search", params=params, timeout=_SEARCH_TIMEOUT
            )
        except requests.exceptions.RequestException as exc:
            msg = f"Alexandria search failed: {exc}"
            raise SourceUnavailableError(msg) from exc

        if response.status_code != HTTPStatus.OK:
            detail = _error_text(response) or f"Alexandria returned HTTP {response.status_code}"
            msg = f"Alexandria search failed: {detail}"
            raise SourceUnavailableError(msg)

        try:
            payload: object = response.json()
        except ValueError as exc:
            msg = "Alexandria returned an invalid search response"
            raise SourceUnavailableError(msg) from exc
        if not isinstance(payload, list):
            msg = "Alexandria returned an unexpected search response"
            raise SourceUnavailableError(msg)
        return [hit for hit in payload if isinstance(hit, dict)]

    def _hit_to_release(self, hit: dict[str, Any]) -> Release | None:
        """Normalize an Alexandria search hit into a Release.

        ``source_id`` is namespaced ``alexandria:<record id>`` so it can never collide
        with another source's queue key; the handler strips the prefix back.
        """
        record_id = hit.get("id")
        if not isinstance(record_id, str) or not record_id.strip():
            return None
        record_id = record_id.strip()
        title = str(hit.get("title") or "").strip() or record_id
        author_value = hit.get("author")
        author = (
            author_value.strip() if isinstance(author_value, str) and author_value.strip() else None
        )
        year_value = hit.get("year")
        year = (
            str(year_value).strip() if year_value is not None and str(year_value).strip() else None
        )
        language_value = hit.get("language")
        language = (
            language_value.strip()
            if isinstance(language_value, str) and language_value.strip()
            else None
        )
        filesize = _non_negative_int(hit.get("filesize"))
        return Release(
            source="alexandria",
            source_id=f"alexandria:{record_id}",
            title=title,
            format=normalize_format(hit.get("extension")),
            language=language,
            size=_format_size(filesize),
            size_bytes=filesize,
            download_url=None,  # the handler asks Alexandria to prepare the fetch on demand
            info_url=None,
            protocol=ReleaseProtocol.TORRENT,
            indexer="Alexandria",
            content_type="ebook",
            extra={
                "author": author,
                "year": year,
                "language": language,
                "large_piece": hit.get("large_piece") is True,
            },
        )

    def search_results_are_releases(self) -> bool:
        """Alexandria search rows are individual records that map to one file each."""
        return True
