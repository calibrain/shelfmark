"""Z-Library release source - searches Z-Library's own catalogue through its eAPI.

Anna's Archive is shelfmark's main web search source, and Z-Library appears there only as
a download mirror keyed by an AA md5. Books that reach Z-Library before AA ingests them
(new releases, most visibly) can therefore never be found. This source searches the
Z-Library catalogue directly; downloads resolve a link through the configured account
(see handler.py).
"""

from typing import TYPE_CHECKING, ClassVar
from urllib.parse import urlsplit

from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.core.utils import normalize_http_url
from shelfmark.download.postprocess.policy import get_supported_formats
from shelfmark.release_sources import (
    ColumnAlign,
    ColumnColorHint,
    ColumnRenderType,
    ColumnSchema,
    Release,
    ReleaseColumnConfig,
    ReleaseProtocol,
    ReleaseSource,
    SourceUnavailableError,
    register_source,
)
from shelfmark.release_sources.zlibrary.api import ZLibraryBook, ZLibraryClient, ZLibraryError

if TYPE_CHECKING:
    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata

logger = setup_logger(__name__)

_DEFAULT_MAX_RESULTS = 25
_MAX_RESULTS_LIMIT = 100


def _config_text(key: str) -> str:
    value = config.get(key, "")
    return value.strip() if isinstance(value, str) else ""


def normalize_domains(value: object) -> list[str]:
    """Turn a domain list, or comma-separated text, into unique https URLs, in order.

    Only text entries count: anything else in the list (a null, a number) is dropped
    rather than turned into a URL such as ``https://None``. So is text that cannot be
    parsed as a URL, so one typo does not take the other domains down with it.

    A domain typed with ``http://`` is used over https all the same: the password and the
    session cookies are sent to it.
    """
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list):
        return []
    domains: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        try:
            parts = urlsplit(normalize_http_url(item, default_scheme="https"))
        except ValueError:  # e.g. an unbalanced IPv6 bracket
            continue
        if not parts.hostname:
            continue
        domain = f"https://{parts.netloc}{parts.path}"
        if domain not in domains:
            domains.append(domain)
    return domains


def get_domains() -> list[str]:
    """Return the configured Z-Library domains as normalized https URLs, in order."""
    return normalize_domains(config.get("ZLIB_SEARCH_DOMAINS", []))


def build_client() -> ZLibraryClient:
    """A client for the configured domains and account."""
    password = config.get("ZLIB_PASSWORD", "")
    return ZLibraryClient(
        get_domains(),
        email=_config_text("ZLIB_EMAIL"),
        password=password if isinstance(password, str) else "",
        session_user_id=_config_text("ZLIB_SESSION_USER_ID"),
        session_key=_config_text("ZLIB_SESSION_KEY"),
    )


def _max_results() -> int:
    """The configured number of results, within the 1-100 the settings page allows.

    The environment variable is not held to that range and may be a fraction.
    """
    value = config.get("ZLIB_SEARCH_MAX_RESULTS", _DEFAULT_MAX_RESULTS)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return _DEFAULT_MAX_RESULTS
    return max(1, int(min(value, _MAX_RESULTS_LIMIT)))


def _build_query_candidates(
    plan: ReleaseSearchPlan, book: BookMetadata, *, expand_search: bool
) -> list[str]:
    """Ordered, de-duplicated queries: manual, else ISBN, title + author, then title.

    Z-Library matches an ISBN against the identifiers it holds for a file, which is the
    most precise query when the metadata has one. Many uploads carry no identifier, so
    the title queries follow when the ISBN finds nothing.
    """
    candidates: list[str] = []
    if plan.manual_query:
        candidates.append(plan.manual_query.strip())
    else:
        if not expand_search and plan.isbn_candidates:
            candidates.append(plan.isbn_candidates[0])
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


@register_source("zlibrary")
class ZLibrarySource(ReleaseSource):
    """Release source that searches the Z-Library catalogue for ebooks."""

    name = "zlibrary"
    display_name = "Z-Library"
    supported_content_types: ClassVar[list[str]] = ["ebook"]

    def is_available(self) -> bool:
        """Available only when enabled, with at least one domain and an account.

        Searching works without an account, but a result could then never be
        downloaded, so the account is required up front.
        """
        return (
            config.get("ZLIB_SEARCH_ENABLED", False) is True
            and bool(get_domains())
            and build_client().has_account
        )

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[Release]:
        """Search Z-Library for files of a book in the user's supported formats."""
        if content_type != "ebook" or not self.is_available():
            return []

        queries = _build_query_candidates(plan, book, expand_search=expand_search)
        if not queries:
            return []

        max_results = _max_results()
        extensions = list(get_supported_formats())
        client = build_client()

        for query in queries:
            logger.info("Searching Z-Library for: %s", query)
            try:
                books = client.search(query, extensions=extensions, limit=max_results)
            except ZLibraryError as exc:
                raise SourceUnavailableError(str(exc)) from exc
            if books:
                return [self._book_to_release(item) for item in books]
        return []

    def _book_to_release(self, book: ZLibraryBook) -> Release:
        """Normalize a Z-Library search hit into a Release.

        ``source_id`` is ``zlibrary:<id>:<hash>``: the eAPI needs both to resolve a file,
        and the prefix keeps the queue key apart from every other source's.
        """
        return Release(
            source="zlibrary",
            source_id=f"zlibrary:{book.id}:{book.hash}",
            title=book.title,
            format=book.extension,
            language=book.language,
            size=book.size,
            size_bytes=book.size_bytes,
            download_url=None,  # links are per account and time-limited; the handler resolves one
            info_url=book.info_url,
            protocol=ReleaseProtocol.HTTP,
            indexer="Z-Library",
            content_type="ebook",
            extra={
                "author": book.author,
                "year": book.year,
                "language": book.language,
                "zlibrary_id": book.id,
            },
        )

    def search_results_are_releases(self) -> bool:
        """Z-Library search rows are concrete, directly downloadable files."""
        return True

    def get_column_config(self) -> ReleaseColumnConfig:
        """Language, format and size badges, the same layout as Libgen."""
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
            grid_template="minmax(0,2fr) 60px 80px 80px",
            supported_filters=["format", "language"],
        )
