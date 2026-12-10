"""Direct Download search and release-source integration."""

import contextlib
import math
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

import requests

from shelfmark.core import search_deadline
from shelfmark.core.logger import setup_logger
from shelfmark.core.utils import get_aa_content_type_dir
from shelfmark.core.utils import is_audiobook as check_audiobook
from shelfmark.download.http import parse_size_string
from shelfmark.release_sources import (
    BrowseRecord,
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
from shelfmark.release_sources.direct_download import registry
from shelfmark.release_sources.direct_download.common import (
    DirectDownloadUnavailableError,
    RecordLookupProvider,
)

if TYPE_CHECKING:
    from pathlib import Path

    from shelfmark.core.models import DownloadTask
    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata

logger = setup_logger(__name__)


def _extract_info_count(record: BrowseRecord, key: str) -> int | None:
    """Extract a count (Downloads, Lists, Reports) from record info for Release.extra."""
    count = None
    if record.info and key in record.info:
        value = record.info[key]
        if isinstance(value, list) and len(value) > 0:
            with contextlib.suppress(ValueError, TypeError):
                count = int(value[0])
        elif isinstance(value, (int, float)):
            count = int(value)
    return count


def _size_to_bytes(size: str | None) -> int | None:
    """Parse a display size such as "1.0MB" into bytes, so the Size column sorts numerically."""
    parsed = parse_size_string(size) if size else None
    # "NaN" or "inf MB" parse to a float that int() rejects; such a size just stays unsorted.
    return int(parsed) if parsed is not None and math.isfinite(parsed) else None


def _browse_record_to_release(record: BrowseRecord) -> Release:
    """Convert a browse record to a Release object.

    This bridges the direct source's browse data to the generic release model.
    """
    provider = registry.provider_for_record(record)
    provider_id = provider.id if provider is not None else None
    return Release(
        source=record.source,
        source_id=record.id,
        title=record.title,
        format=record.format,
        language=record.language,  # Top-level language for filtering
        size=record.size,
        size_bytes=_size_to_bytes(record.size),
        download_url=record.source_url
        or (record.download_urls[0] if record.download_urls else None),
        info_url=record.source_url,
        protocol=ReleaseProtocol.HTTP,
        indexer="Direct Download",
        content_type=record.content,  # Preserve content type from source
        extra={
            "author": record.author,
            "publisher": record.publisher,
            "year": record.year,
            "language": record.language,
            "preview": record.preview,
            "description": record.description,
            "download_urls": record.download_urls,
            "info": record.info,
            "direct_download_provider": provider_id,
            "downloads": _extract_info_count(record, "Downloads"),
            "lists": _extract_info_count(record, "Lists"),
            "reports": _extract_info_count(record, "Reports"),
            # Kept for older frontends and persisted request payloads.
            "web_provider": provider_id if provider_id != "annas_archive" else None,
        },
    )


@register_source("direct_download")
class DirectDownloadSource(ReleaseSource):
    """Direct download source - searches web sources for books.

    This wraps the search_books() functionality to provide releases
    via the plugin interface.
    """

    name = "direct_download"
    display_name = "Direct Download"
    supported_content_types: ClassVar[list[str]] = ["ebook"]  # Direct downloads only support ebooks

    def __init__(self) -> None:
        """Initialize per-instance search state for direct downloads."""
        self._providers = registry.create_providers()

    @property
    def last_search_type(self) -> str:
        """Returns the search type used in the last search() call."""
        provider = registry.provider_by_id("annas_archive", self._providers)
        return str(getattr(provider, "last_search_type", "title_author"))

    @property
    def total_results(self) -> int | None:
        """Returns the total result count from the last search."""
        provider = registry.provider_by_id("annas_archive", self._providers)
        return getattr(provider, "total_results", None)

    def get_column_config(self) -> ReleaseColumnConfig:
        """Column configuration for Direct Download source.

        Shows language, format, size, downloads, and AA list / reported-issue counts for each
        release. Size and downloads can be sorted. Language, format, size, and downloads are
        all shown on mobile.
        """
        return ReleaseColumnConfig(
            columns=[
                ColumnSchema(
                    key="extra.language",
                    label="Language",
                    render_type=ColumnRenderType.BADGE,
                    align=ColumnAlign.CENTER,
                    width="60px",
                    hide_mobile=False,  # Language shown on mobile
                    color_hint=ColumnColorHint(type="map", value="language"),
                    uppercase=True,
                ),
                ColumnSchema(
                    key="format",
                    label="Format",
                    render_type=ColumnRenderType.BADGE,
                    align=ColumnAlign.CENTER,
                    width="80px",
                    hide_mobile=False,  # Format shown on mobile
                    color_hint=ColumnColorHint(type="map", value="format"),
                    uppercase=True,
                ),
                ColumnSchema(
                    key="size",
                    label="Size",
                    render_type=ColumnRenderType.SIZE,
                    align=ColumnAlign.CENTER,
                    width="80px",
                    hide_mobile=False,  # Size shown on mobile
                    sortable=True,
                    sort_key="size_bytes",
                ),
                ColumnSchema(
                    key="extra.downloads",
                    label="Downloads",
                    render_type=ColumnRenderType.NUMBER,
                    align=ColumnAlign.CENTER,
                    width="80px",
                    hide_mobile=False,  # Downloads shown on mobile
                    sortable=True,
                ),
                ColumnSchema(
                    key="extra.lists",
                    label="Lists and issues",
                    render_type=ColumnRenderType.LIST_ISSUE_COUNTS,
                    align=ColumnAlign.CENTER,
                    width="90px",
                    hide_mobile=True,
                    fallback="",
                ),
            ],
            grid_template="minmax(0,2fr) 60px 80px 80px 80px 90px",
            supported_filters=["format", "language"],  # AA has reliable language metadata
        )

    def get_record(
        self,
        record_id: str,
        *,
        fetch_download_count: bool = True,
    ) -> BrowseRecord | None:
        """Resolve a direct-download record for direct-mode info/download flows."""
        provider = registry.provider_for_record_id(record_id, self._providers)
        if provider is None or not isinstance(provider, RecordLookupProvider):
            return None
        native_id = record_id.partition(":")[2] or record_id
        return provider.get_record(native_id, fetch_download_count=fetch_download_count)

    def search_results_are_releases(self) -> bool:
        """Direct search results already represent concrete downloadable releases."""
        return True

    def get_destination_override(self, task: DownloadTask) -> Path | None:
        """Apply Anna's Archive content-type routing when configured."""
        if check_audiobook(task.content_type):
            return None
        return get_aa_content_type_dir(task.content_type)

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[Release]:
        """Search every enabled provider through the shared provider lifecycle."""
        unavailable_reason = registry.get_unavailable_reason(self._providers)
        if unavailable_reason:
            raise DirectDownloadUnavailableError(unavailable_reason)

        releases: list[Release] = []
        failures: list[Exception] = []
        providers = registry.enabled_providers(self._providers)
        for index, provider in enumerate(providers):
            try:
                # Each provider gets its own slice of the search budget, so a bypass that
                # burns its whole share on the first one still leaves the next a chance.
                with search_deadline.unit_deadline(waiting=len(providers) - index - 1):
                    records = provider.search(
                        book,
                        plan,
                        expand_search=expand_search,
                        content_type=content_type,
                    )
            except SourceUnavailableError as exc:
                failures.append(exc)
                continue
            except (
                RuntimeError,
                TypeError,
                ValueError,
                requests.exceptions.RequestException,
            ) as exc:
                logger.warning("%s search failed: %s", provider.display_name, exc)
                failures.append(exc)
                continue
            releases.extend(_browse_record_to_release(record) for record in records)

        # A provider failure is only quiet when another provider answered. Otherwise the
        # caller has to see it, or a failed search reads as a search with no hits.
        if failures and not releases:
            raise failures[0]
        return releases

    def is_available(self) -> bool:
        """Check if Direct Download has been explicitly enabled and configured."""
        return registry.get_unavailable_reason(self._providers) is None
