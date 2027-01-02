"""Shared release-search helpers.

Extracted from the ``/api/releases`` route so the same per-source search logic can
be reused outside the HTTP route (for example by background automation) without
going through Flask. Behaviour for the HTTP route is preserved: the route delegates
its inner per-source search to :func:`search_source_releases`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from typing import TYPE_CHECKING

from shelfmark.core.logger import setup_logger
from shelfmark.core.redaction import redact_secrets
from shelfmark.core.search_plan import build_release_search_plan

if TYPE_CHECKING:
    from shelfmark.core.models import SearchFilters
    from shelfmark.metadata_providers import BookMetadata
    from shelfmark.release_sources import Release, ReleaseSource

logger = setup_logger(__name__)

# Mirror of main._OPERATIONAL_ERRORS so a misbehaving source can't crash a caller.
_OPERATIONAL_ERRORS = (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error)


def _failed(
    source_name: str, exc: Exception, *, include_error_detail: bool
) -> tuple[None, list[Release], str]:
    from shelfmark.release_sources import SourceUnavailableError

    logger.warning("Release search failed for source %s: %s", source_name, exc)
    if include_error_detail or isinstance(exc, SourceUnavailableError):
        return None, [], redact_secrets(f"{source_name}: {exc!s}")
    return None, [], f"{source_name}: search failed"


def search_source_releases(
    source_name: str,
    search_book: BookMetadata,
    *,
    languages: list[str] | None = None,
    manual_query: str | None = None,
    indexers: list[str] | None = None,
    expand_search: bool = False,
    keep_categories: bool = False,
    content_type: str = "ebook",
    source_filters: SearchFilters | None = None,
    user_id: int | None = None,
    include_error_detail: bool = True,
) -> tuple[ReleaseSource | None, list[Release], str | None]:
    """Search a single release source, returning any error instead of raising.

    Returns ``(source, releases, error_message)``. On failure ``source`` is ``None``
    and ``error_message`` describes the problem. ``user_id`` lets the search plan
    pick up that user's default languages when no explicit filter is given.
    ``keep_categories`` holds an expanded search to the content-type categories on the
    sources that have them, and leaves what ``expand_search`` means elsewhere alone.
    ``include_error_detail=False`` keeps the text of an unexpected error out of the returned
    message, for callers that hand it to a non-admin. It is still logged in full. The message
    of a ``SourceUnavailableError`` is written for the user and is always kept.
    """
    from shelfmark.providers import is_provider_source
    from shelfmark.release_sources import SourceUnavailableError, get_source, is_source_registered

    caught: type[Exception] | tuple[type[Exception], ...] = (
        Exception
        if is_provider_source(source_name)
        else (SourceUnavailableError, *_OPERATIONAL_ERRORS)
    )

    try:
        source = get_source(source_name)
    except caught as exc:
        if isinstance(exc, ValueError) and not is_source_registered(source_name):
            return None, [], f"Unknown source: {source_name}"
        return _failed(source_name, exc, include_error_detail=include_error_detail)

    try:
        plan = build_release_search_plan(
            search_book,
            languages=languages,
            manual_query=manual_query,
            indexers=indexers,
            source_filters=source_filters,
            user_id=user_id,
            content_type=content_type,
        )
        if keep_categories:
            plan = replace(plan, keep_categories=True)

        if plan.source_filters is not None:
            planned_query = plan.manual_query or plan.primary_query
            planned_query_type = "query"
        elif plan.manual_query:
            planned_query = plan.manual_query
            planned_query_type = "manual"
        elif not expand_search and plan.isbn_candidates:
            planned_query = plan.isbn_candidates[0]
            planned_query_type = "isbn"
        else:
            planned_query = plan.primary_query
            planned_query_type = "title_author"

        logger.debug(
            "Searching %s: %s='%s' (title='%s', authors=%s, expand=%s, content_type=%s)",
            source_name,
            planned_query_type,
            planned_query,
            search_book.title,
            search_book.authors,
            expand_search,
            content_type,
        )

        releases = source.search(
            search_book, plan, expand_search=expand_search, content_type=content_type
        )
    except caught as exc:
        return _failed(source_name, exc, include_error_detail=include_error_detail)
    else:
        return source, releases, None
