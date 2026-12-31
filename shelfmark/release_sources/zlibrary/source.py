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


def _config_text(key: str) -> str:
    value = config.get(key, "")
    return value.strip() if isinstance(value, str) else ""


def normalize_domains(value: object) -> list[str]:
    """Turn a domain list, or comma-separated text, into unique https URLs, in order.

    Only text entries count: anything else in the list (a null, a number) is dropped
    rather than turned into a URL such as ``https://None``. So is one that is not a URL.
    ``http://`` becomes ``https://``: the account must not travel in clear text.
    """
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list):
        return []
    domains: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        try:
            domain = normalize_http_url(item, default_scheme="https")
        except ValueError:  # e.g. an unbalanced IPv6 bracket
            continue
        if domain.lower().startswith("http://"):
            domain = "https://" + domain[len("http://") :]
        if domain and domain not in domains:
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
    """The configured number of results, kept within 1-100: a variable can hold any number."""
    value = config.get("ZLIB_SEARCH_MAX_RESULTS", _DEFAULT_MAX_RESULTS)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return _DEFAULT_MAX_RESULTS
    return int(min(max(1, value), 100))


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

        found: dict[str, ZLibraryBook] = {}
        for query in queries:
            logger.info("Searching Z-Library for: %s", query)
            try:
                books = client.search(query, extensions=extensions, limit=max_results)
            except ZLibraryError as exc:
                if found:
                    break
                raise SourceUnavailableError(str(exc)) from exc
            for item in books:
                found.setdefault(item.id, item)
            # An ISBN is one edition in one language: the title query adds the others.
            if len(found) >= max_results or (books and query not in plan.isbn_candidates):
                break
        return [self._book_to_release(item) for item in list(found.values())[:max_results]]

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
                "rating": book.rating,
                "rating_display": f"★ {book.rating:.1f}" if book.rating else None,
                "domain": urlsplit(book.info_url or "").hostname,
                "zlibrary_id": book.id,
            },
        )

    def search_results_are_releases(self) -> bool:
        """Z-Library search rows are concrete, directly downloadable files."""
        return True

    def get_column_config(self) -> ReleaseColumnConfig:
        """Domain that answered and readers' rating, then the same columns as Libgen."""
        return ReleaseColumnConfig(
            columns=[
                ColumnSchema(key="extra.domain", label="Source", width="100px"),
                ColumnSchema(
                    key="extra.rating_display",
                    label="Rating",
                    render_type=ColumnRenderType.NUMBER,
                    align=ColumnAlign.CENTER,
                    width="50px",
                    sortable=True,
                    sort_key="extra.rating",
                ),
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
            grid_template="minmax(0,2fr) 100px 50px 60px 80px 80px",
            supported_filters=["format", "language"],
        )
