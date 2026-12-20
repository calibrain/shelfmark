"""Alexandria release source - searches a self-hosted Alexandria index.

Alexandria (https://github.com/jasperweiss/alexandria) is a local SQLite index of Anna's
Archive metadata with its own HTTP API. Each hit maps to one Anna's Archive record whose
file is a member of a collection torrent; the download handler delegates fetching that
single file to Alexandria instead of handing the whole torrent to Shelfmark's torrent
client (see handler.py).
"""

import math
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, ClassVar

import requests

from shelfmark.core import search_deadline
from shelfmark.core.config import config
from shelfmark.core.formats import get_supported_formats
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import normalize_format
from shelfmark.core.utils import normalize_http_url, transform_cover_url
from shelfmark.download import network
from shelfmark.release_sources import (
    ColumnAlign,
    ColumnColorHint,
    ColumnRenderType,
    ColumnSchema,
    LeadingCellConfig,
    LeadingCellType,
    Release,
    ReleaseColumnConfig,
    ReleaseProtocol,
    ReleaseSource,
    SourceUnavailableError,
    register_source,
)

if TYPE_CHECKING:
    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata
    from shelfmark.release_sources import BrowseRecord

logger = setup_logger(__name__)

_DEFAULT_URL = "http://localhost:8473"
_DEFAULT_MAX_RESULTS = 25
_MAX_RESULTS_LIMIT = 100
_SEARCH_TIMEOUT = (5, 15)
_HEALTH_TIMEOUT = (2, 4)
_HTTP_URL_PREFIXES = ("http://", "https://")


def get_base_url() -> str:
    """Return the configured Alexandria base URL without a trailing slash, or ""."""
    raw = config.get("ALEXANDRIA_URL", _DEFAULT_URL)
    if not isinstance(raw, str):
        raw = _DEFAULT_URL
    url = normalize_http_url(raw)
    if not url.startswith(_HTTP_URL_PREFIXES):
        return ""
    return url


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
    """Return a positive integer config value or the provided default.

    Rejects non-finite floats (``1.0e400`` parses to ``inf`` and ``int(inf)`` raises
    OverflowError) and values that truncate to zero (``0.5``), which would otherwise be
    sent to ``/api/search`` as ``limit=0``.
    """
    if isinstance(value, bool):
        return default
    # Handle ints before floats: math.isfinite(10**400) raises OverflowError, while
    # _max_results() caps any positive int safely.
    if isinstance(value, int):
        return value if value > 0 else default
    if isinstance(value, float) and math.isfinite(value) and value > 0:
        converted = int(value)
        if converted > 0:
            return converted
    return default


def _max_results() -> int:
    """Configured result limit, clamped to what Alexandria's search endpoint accepts."""
    configured = config.get("ALEXANDRIA_MAX_RESULTS", _DEFAULT_MAX_RESULTS)
    return min(_coerce_positive_int(configured, _DEFAULT_MAX_RESULTS), _MAX_RESULTS_LIMIT)


def _single_language(languages: list[str] | None) -> str | None:
    """Return the language filter to send when the plan names exactly one code."""
    if not languages or len(languages) != 1:
        return None
    code = _normalize_language_code(languages[0])
    return code or None


def _normalize_language_code(value: object) -> str:
    """Lower-case a language code, or "" when it is not a safe query value."""
    code = str(value).strip().lower()
    if not code or len(code) > 16 or not all(ch.isalnum() or ch == "-" for ch in code):
        return ""
    return code


def _budget_bounded_timeout(
    deadline: search_deadline.SearchDeadline | None,
) -> tuple[float, float]:
    """Cap the search request timeout to the release search budget still remaining.

    Without this an in-flight request could run to the full read timeout after the
    budget expired, overshooting the deadline by up to one request.
    """
    if deadline is None:
        return _SEARCH_TIMEOUT
    remaining = max(deadline.remaining, 0.05)
    connect, read = _SEARCH_TIMEOUT
    return (min(connect, remaining), min(read, remaining))


def _selected_languages(languages: list[str] | None) -> set[str]:
    """All valid language codes the plan asks for (empty when unfiltered)."""
    return {code for lang in (languages or []) if (code := _normalize_language_code(lang))}


def _caused_by_timeout(exc: BaseException, _seen: set[int] | None = None) -> bool:
    """Whether ``exc`` is a timeout or wraps one.

    A body-read timeout surfaces as ``requests.ConnectionError`` caused by urllib3's
    ``ReadTimeoutError`` (a ``TimeoutError``), so the plain ``Timeout`` handler misses it.
    """
    seen = _seen if _seen is not None else set()
    if id(exc) in seen:
        return False
    seen.add(id(exc))
    if isinstance(exc, TimeoutError | requests.exceptions.Timeout):
        return True
    candidates = (
        exc.__cause__,
        exc.__context__,
        getattr(exc, "reason", None),
        *exc.args,
    )
    return any(
        isinstance(candidate, BaseException) and _caused_by_timeout(candidate, seen)
        for candidate in candidates
    )


def _budget_spent_on_timeout(exc: BaseException) -> bool:
    """Whether a request failed on a timeout after the search budget already expired."""
    return search_deadline.expired() and _caused_by_timeout(exc)


def _hit_language(hit: dict[str, Any]) -> str | None:
    """The hit's language code, normalized for comparison."""
    value = hit.get("language")
    if not isinstance(value, str):
        return None
    return value.strip().lower() or None


def _build_query_candidates(
    plan: ReleaseSearchPlan, book: BookMetadata, *, expand_search: bool = False
) -> list[str]:
    """Build ordered, de-duplicated search queries from the plan (mirrors Libgen).

    ISBN candidates come first: Alexandria's ``/api/search`` detects an ISBN-13 in ``q``
    and looks it up in its ``record_isbns`` table, which is far more precise than title
    words. ``expand_search`` skips them so the user can see every title+author edition.
    """
    candidates: list[str] = []
    if plan.manual_query:
        candidates.append(plan.manual_query.strip())
    else:
        if not expand_search:
            candidates.extend(str(isbn or "").strip() for isbn in plan.isbn_candidates)
        if plan.title_variants:
            # Every variant (base title first, then localized titles) is tried in order.
            for variant in plan.title_variants:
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


def _book_preview(book: BookMetadata) -> str | None:
    """Return a same-origin cached cover URL for the book, or None when unavailable.

    Release rows have no per-release covers, so they reuse the book cover. External URLs
    are dropped: the CSP only allows same-origin images, so they would render the
    "No Cover" fallback anyway.
    """
    cover_url = book.cover_url
    if not cover_url:
        return None
    preview = transform_cover_url(cover_url, f"{book.provider}_{book.provider_id}")
    if not preview or not preview.startswith("/"):
        return None
    return preview


@register_source("alexandria")
class AlexandriaSource(ReleaseSource):
    """Release source that searches a self-hosted Alexandria index for ebooks."""

    name = "alexandria"
    display_name = "Alexandria"
    supported_content_types: ClassVar[list[str]] = ["ebook"]

    def __init__(self) -> None:
        self.last_search_type: str | None = None

    def is_available(self) -> bool:
        """Available when explicitly enabled and given a valid HTTP base URL.

        Config-only like the other networked sources: probing ``/api/health`` here would
        run Alexandria's full record count on every source listing and hide the tab on a
        transient hiccup. Live probing belongs to the settings Test Connection button.
        """
        return _is_enabled() and bool(get_base_url())

    def get_record(
        self,
        record_id: str,
        *,
        fetch_download_count: bool = True,
    ) -> BrowseRecord | None:
        """Alexandria has no source-native browse records, so lookup yields None (404).

        Search rows are concrete releases, not browse records, and every field the UI
        needs is already on the Release. Returning None makes the records route answer
        404 "Record not found" instead of letting the base class's NotImplementedError
        surface as a 500.
        """
        return None

    def get_column_config(self) -> ReleaseColumnConfig:
        """Release table columns: language, format, year and size beside the book cover."""
        return ReleaseColumnConfig(
            columns=[
                ColumnSchema(
                    key="extra.language",
                    label="Language",
                    render_type=ColumnRenderType.BADGE,
                    align=ColumnAlign.CENTER,
                    width="60px",
                    color_hint=ColumnColorHint(type="map", value="language"),
                    uppercase=True,
                ),
                ColumnSchema(
                    key="format",
                    label="Format",
                    render_type=ColumnRenderType.BADGE,
                    align=ColumnAlign.CENTER,
                    width="80px",
                    color_hint=ColumnColorHint(type="map", value="format"),
                    uppercase=True,
                    sortable=True,
                ),
                ColumnSchema(
                    key="extra.year",
                    label="Year",
                    render_type=ColumnRenderType.TEXT,
                    align=ColumnAlign.CENTER,
                    width="60px",
                    hide_mobile=True,
                    sortable=True,
                ),
                ColumnSchema(
                    key="size",
                    label="Size",
                    render_type=ColumnRenderType.SIZE,
                    align=ColumnAlign.CENTER,
                    width="80px",
                    sortable=True,
                    sort_key="size_bytes",
                ),
            ],
            grid_template="minmax(0,2fr) 60px 80px 60px 80px",
            leading_cell=LeadingCellConfig(type=LeadingCellType.THUMBNAIL),
            supported_filters=["format", "language"],
        )

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[Release]:
        """Search Alexandria for records of a book that can be fetched as one file."""
        self.last_search_type = None
        if content_type not in self.supported_content_types or not _is_enabled():
            return []

        preview = _book_preview(book)
        queries = _build_query_candidates(plan, book, expand_search=expand_search)
        if not queries:
            return []
        base_url = get_base_url()
        if not base_url:
            msg = "Alexandria URL is not configured"
            raise SourceUnavailableError(msg)

        supported_formats = {
            fmt for fmt in (normalize_format(item) for item in get_supported_formats()) if fmt
        }
        extension = next(iter(supported_formats)) if len(supported_formats) == 1 else None
        isbn_queries = (
            {str(isbn).strip().lower() for isbn in plan.isbn_candidates if str(isbn).strip()}
            if not plan.manual_query and not expand_search
            else set()
        )
        max_results = _max_results()
        language = _single_language(plan.languages)
        selected_languages = _selected_languages(plan.languages)
        deadline = search_deadline.current()
        for query in queries:
            if search_deadline.expired():
                logger.info("Release search budget spent; skipping remaining Alexandria queries")
                break
            logger.info("Searching Alexandria for: %s", query)
            hits = self._search_hits(
                base_url,
                query,
                max_results,
                language,
                extension,
                timeout=_budget_bounded_timeout(deadline),
            )
            releases: list[Release] = []
            for hit in hits:
                if not _is_downloadable(hit):
                    continue
                if selected_languages and _hit_language(hit) not in selected_languages:
                    continue
                if normalize_format(hit.get("extension")) not in supported_formats:
                    continue
                release = self._hit_to_release(hit, preview)
                if release is not None:
                    releases.append(release)
            if releases:
                self.last_search_type = "isbn" if query.lower() in isbn_queries else "title_author"
                return releases
        self.last_search_type = "title_author"
        return []

    def _search_hits(
        self,
        base_url: str,
        query: str,
        limit: int,
        language: str | None,
        extension: str | None = None,
        timeout: tuple[float, float] = _SEARCH_TIMEOUT,
    ) -> list[dict[str, Any]]:
        """Query Alexandria's search endpoint and return its raw hit objects."""
        params: dict[str, str | int] = {"q": query, "limit": limit}
        if language:
            params["language"] = language
        if extension:
            params["extension"] = extension
        try:
            response = network.get_session().get(
                f"{base_url}/api/search", params=params, timeout=timeout
            )
        except requests.exceptions.RequestException as exc:
            if _budget_spent_on_timeout(exc):
                logger.info("Release search budget spent during Alexandria request")
                return []
            msg = f"Alexandria search failed: {exc}"
            raise SourceUnavailableError(msg) from exc

        if response.status_code != HTTPStatus.OK:
            detail = _error_text(response) or f"Alexandria returned HTTP {response.status_code}"
            msg = f"Alexandria search failed: {detail}"
            raise SourceUnavailableError(msg)

        try:
            payload: object = response.json()
        except requests.exceptions.RequestException as exc:
            # The body is read here; a stalled body raises ConnectionError wrapping a
            # read timeout, which must not surface as a source failure once budget is gone.
            if _budget_spent_on_timeout(exc):
                logger.info("Release search budget spent while reading Alexandria response")
                return []
            msg = f"Alexandria search failed: {exc}"
            raise SourceUnavailableError(msg) from exc
        except ValueError as exc:
            msg = "Alexandria returned an invalid search response"
            raise SourceUnavailableError(msg) from exc
        if not isinstance(payload, list):
            msg = "Alexandria returned an unexpected search response"
            raise SourceUnavailableError(msg)
        return [hit for hit in payload if isinstance(hit, dict)]

    def _hit_to_release(self, hit: dict[str, Any], preview: str | None = None) -> Release | None:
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
        extra: dict[str, Any] = {
            "author": author,
            "year": year,
            "language": language,
            "large_piece": hit.get("large_piece") is True,
        }
        if preview:
            extra["preview"] = preview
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
            extra=extra,
        )
