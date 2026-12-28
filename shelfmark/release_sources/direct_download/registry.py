"""Provider composition and dispatch for the Direct Download release source."""

import re
from typing import TYPE_CHECKING

from shelfmark.core.config import config
from shelfmark.release_sources.direct_download.annas_archive import AnnasArchiveProvider
from shelfmark.release_sources.direct_download.gutenberg import GutenbergProvider
from shelfmark.release_sources.direct_download.oceanofpdf import OceanofPDFProvider
from shelfmark.release_sources.direct_download.wikisource import WikisourceProvider

if TYPE_CHECKING:
    from collections.abc import Sequence

    from shelfmark.release_sources import BrowseRecord
    from shelfmark.release_sources.direct_download.common import DirectDownloadProvider


PROVIDER_TYPES = (
    AnnasArchiveProvider,
    OceanofPDFProvider,
    GutenbergProvider,
    WikisourceProvider,
)
_AA_MD5_PATTERN = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)


def create_providers() -> tuple[DirectDownloadProvider, ...]:
    """Create request-local providers so mutable search state is not shared."""
    return tuple(provider_type() for provider_type in PROVIDER_TYPES)


def enabled_providers(
    providers: Sequence[DirectDownloadProvider] | None = None,
) -> tuple[DirectDownloadProvider, ...]:
    if not config.get("DIRECT_DOWNLOAD_ENABLED", False):
        return ()
    candidates = providers if providers is not None else create_providers()
    return tuple(provider for provider in candidates if provider.is_enabled())


def get_unavailable_reason(
    providers: Sequence[DirectDownloadProvider] | None = None,
) -> str | None:
    if not config.get("DIRECT_DOWNLOAD_ENABLED", False):
        return "Direct Download is disabled. Enable the source in Settings."
    if not enabled_providers(providers):
        return (
            "Direct Download is not configured. Add at least one Anna's Archive or OceanofPDF mirror URL "
            "in Settings, or enable Project Gutenberg or Wikisource. Z-Library, LibGen and Welib "
            "mirrors only download results found through Anna's Archive."
        )
    return None


def provider_by_id(
    provider_id: str | None,
    providers: Sequence[DirectDownloadProvider] | None = None,
) -> DirectDownloadProvider | None:
    if not provider_id:
        return None
    candidates = providers if providers is not None else create_providers()
    return next((provider for provider in candidates if provider.id == provider_id), None)


def provider_for_record(
    record: BrowseRecord,
    providers: Sequence[DirectDownloadProvider] | None = None,
) -> DirectDownloadProvider | None:
    """Resolve a record explicitly, retaining safe compatibility with legacy tasks."""
    candidates = providers if providers is not None else create_providers()
    prefix, separator, _remainder = record.id.partition(":")
    if separator:
        provider = provider_by_id(prefix, candidates)
        if provider is not None:
            return provider

    if record.source_url:
        provider = next(
            (provider for provider in candidates if provider.handles(record.source_url)),
            None,
        )
        if provider is not None:
            return provider

    # Anna's Archive records historically carried only their raw MD5. Preserve those
    # persisted tasks without treating arbitrary unknown URLs as Anna's Archive.
    if _AA_MD5_PATTERN.fullmatch(record.id):
        return provider_by_id("annas_archive", candidates)
    return None


def provider_for_record_id(
    record_id: str,
    providers: Sequence[DirectDownloadProvider] | None = None,
) -> DirectDownloadProvider | None:
    candidates = providers if providers is not None else create_providers()
    prefix, separator, _remainder = record_id.partition(":")
    if separator:
        return provider_by_id(prefix, candidates)
    # Record lookup predates provider-qualified IDs, so unqualified IDs are AA IDs.
    return provider_by_id("annas_archive", candidates)
