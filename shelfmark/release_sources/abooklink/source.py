"""abook.link release source - searches the abook.link catalogue for audiobooks.

Searching only uses the catalogue:read scope (no unlocks). Per-result detail
lookups are free too; unlocking happens in the download handler, once per grab.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, ClassVar

from shelfmark.core import search_deadline
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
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
from shelfmark.release_sources.abooklink.api import AbookLinkApiError, AbookLinkClient

if TYPE_CHECKING:
    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata

logger = setup_logger(__name__)

SOURCE_NAME = "abooklink"
DEFAULT_LIMIT = 20
# The catalogue API rejects q/title/author text longer than 120 characters.
SEARCH_TEXT_MAX_LEN = 120
# Detail lookups (format/narrator/size/cover) cost one free GET /books/{id} each.
DETAIL_LOOKUP_LIMIT = 12
# Raised when the release search budget runs out (search_deadline) mid-catalogue call.
DEADLINE_MESSAGE = "The abook.link search ran out of time; try again shortly"

_FORMAT_RE = re.compile(r"(m4b|mp3|m4a|flac|aac|ogg|opus|zip|rar)", re.IGNORECASE)
_BOOK_FIELDS = (
    "format",
    "narrator",
    "series",
    "seriesNumber",
    "year",
    "author",
    "title",
    "publisher",
)


def _api_key() -> str:
    """The configured abook.link API key."""
    return str(config.get("ABOOKLINK_API_KEY", "") or "").strip()


def _search_limit() -> int:
    """Configured result count per search, clamped to 1-100 (accepts whole floats)."""
    raw = config.get("ABOOKLINK_SEARCH_LIMIT", DEFAULT_LIMIT)
    if isinstance(raw, bool):
        return DEFAULT_LIMIT
    try:
        number = float(str(raw))
    except TypeError, ValueError:
        return DEFAULT_LIMIT
    if not math.isfinite(number) or not number.is_integer():
        return DEFAULT_LIMIT
    return max(1, min(int(number), 100))


def _extract_format(raw_format: object) -> str | None:
    """Normalize an abook.link format string (e.g. "SPLIT M4B") to a format badge."""
    raw = str(raw_format or "").strip()
    if not raw:
        return None
    match = _FORMAT_RE.search(raw)
    if match:
        return match.group(1).lower()
    return raw.lower()


def _board_name(item: dict) -> str | None:
    """The board's display name (the API sends an object with slug/name/child)."""
    board = item.get("board")
    if isinstance(board, dict):
        child = board.get("child")
        for candidate in (
            child.get("name") if isinstance(child, dict) else None,
            board.get("name"),
            board.get("slug"),
        ):
            if candidate:
                return str(candidate).strip() or None
        return None
    if isinstance(board, str):
        return board.strip() or None
    return None


def _human_size(value: object) -> str | None:
    """Format a byte count for the Size column."""
    if value is None or isinstance(value, bool):
        return None
    try:
        size = float(str(value))
    except TypeError, ValueError:
        return None
    if size <= 0:
        return None
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


def _coerce_size_bytes(value: object) -> int | None:
    """Positive byte count as int, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value))
    except TypeError, ValueError:
        return None
    if not math.isfinite(parsed):
        return None
    number = int(parsed)
    return number if number > 0 else None


def _parse_position(value: object) -> float | None:
    """Series position (e.g. "2" or "#2.5") as float, else None."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().lstrip("#")
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _title_with_year(meta: dict, fallback_subject: str) -> str:
    """Book title with its year, falling back to the post subject."""
    title = str(meta.get("title") or fallback_subject or "Unknown").strip()
    year = str(meta.get("year") or "").strip()
    if year and year not in title:
        return f"{title} ({year})"
    return title


def _build_search_params(plan: ReleaseSearchPlan, book: BookMetadata) -> list[dict]:
    """Candidate API queries, most specific first (title+author, then title)."""
    candidates: list[dict] = []

    def add(params: dict) -> None:
        cleaned: dict[str, str] = {}
        for key, value in params.items():
            text = str(value or "").strip()
            if len(text) > SEARCH_TEXT_MAX_LEN:
                # Stay within abook.link's text-field limit and avoid cutting a word in half.
                shortened = text[:SEARCH_TEXT_MAX_LEN].rstrip()
                if " " in shortened:
                    shortened = shortened.rsplit(" ", 1)[0].rstrip(" ,;:-")
                text = shortened or text[:SEARCH_TEXT_MAX_LEN]
            if text:
                cleaned[key] = text
        if cleaned and cleaned not in candidates:
            candidates.append(cleaned)

    if plan.manual_query:
        add({"query": plan.manual_query})

    variants = plan.title_variants or []
    for variant in variants[:3]:
        title = str(variant.title or "").strip()
        author = str(variant.author or "").strip()
        if title and author:
            add({"title": title, "author": author})
        if title:
            add({"title": title})

    if not variants:
        title = str(book.search_title or book.title or "").strip()
        author = str(book.search_author or (book.authors[0] if book.authors else "") or "").strip()
        if title and author:
            add({"title": title, "author": author})
        if title:
            add({"title": title})

    return candidates


def _collect_details(client: AbookLinkClient, items: list[dict]) -> list[tuple[dict, dict, dict]]:
    """Fetch free per-release details for the top results.

    Returns (item, book_meta, details) triples. Detail lookups stop early on a
    rate-limit response; those rows keep the fields from the search payload.
    """
    collected: list[tuple[dict, dict, dict]] = []
    lookups_left = DETAIL_LOOKUP_LIMIT
    seen_ids: set[str] = set()
    for item in items:
        abook_id = item.get("id")
        source_id = str(abook_id) if abook_id is not None else None
        if source_id is not None:
            if source_id in seen_ids:
                continue  # duplicate result rows would only burn detail budget
            seen_ids.add(source_id)
        meta = dict(item.get("book") or {}) if isinstance(item.get("book"), dict) else {}
        raw_search_details = item.get("details")
        details = dict(raw_search_details) if isinstance(raw_search_details, dict) else {}
        if lookups_left > 0 and source_id is not None:
            # The budget counts attempts, not successes: a failing endpoint must not
            # turn the 12-lookup cap into one request per result.
            lookups_left -= 1
            try:
                detail_item = client.get_book(source_id, wait_for_rate_limit=False)
            except AbookLinkApiError as exc:
                if exc.code == "cancelled":
                    raise
                if exc.status == 429:
                    logger.info("abook.link: stopping detail lookups early (rate limited)")
                    lookups_left = 0
                else:
                    logger.debug("abook.link detail lookup failed for %s: %s", abook_id, exc)
            else:
                detail_meta = detail_item.get("book")
                if isinstance(detail_meta, dict):
                    for field in _BOOK_FIELDS:
                        if not meta.get(field) and detail_meta.get(field):
                            meta[field] = detail_meta[field]
                raw_details = detail_item.get("details")
                if isinstance(raw_details, dict):
                    details.update(raw_details)
        collected.append((item, meta, details))
    return collected


@register_source(SOURCE_NAME)
class AbookLinkSource(ReleaseSource):
    """Release source for abook.link audiobook posts."""

    name = SOURCE_NAME
    display_name = "abook.link"
    supported_content_types: ClassVar[list[str]] = ["audiobook"]

    def is_available(self) -> bool:
        """Enabled and given an API key."""
        return config.get("ABOOKLINK_ENABLED", False) is True and bool(_api_key())

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[Release]:
        """Search the abook.link catalogue (audiobooks only, no unlocks spent)."""
        if content_type != "audiobook":
            return []
        if not self.is_available():
            logger.debug("abook.link source is disabled or has no API key")
            return []
        api_key = _api_key()
        if not api_key:
            logger.debug("abook.link API key is not configured")
            return []

        candidates = _build_search_params(plan, book)
        if not candidates:
            logger.debug("abook.link: no search query available")
            return []

        client = AbookLinkClient(api_key, cancel_flag=search_deadline.cancel_event())
        limit = _search_limit()
        items: list[dict] = []
        for params in candidates:
            logger.info(
                "Searching abook.link: %s",
                ", ".join(f"{k}={v!r}" for k, v in params.items()),
            )
            try:
                resp = client.search_books(limit=limit, **params)
            except AbookLinkApiError as exc:
                if exc.code == "cancelled":
                    raise SourceUnavailableError(DEADLINE_MESSAGE) from None
                if exc.status in (401, 403):
                    msg = (
                        "abook.link rejected the API key. Create a fresh key under "
                        "abook.link Settings -> Security -> API keys."
                    )
                    raise SourceUnavailableError(msg) from None
                logger.warning("abook.link search failed: %s", exc)
                msg = f"abook.link search failed: {exc}"
                raise SourceUnavailableError(msg) from None
            found = resp.get("items")
            if isinstance(found, list) and found:
                items = found
                break

        items = [item for item in items if isinstance(item, dict) and item.get("id") is not None]
        try:
            collected = _collect_details(client, items)
        except AbookLinkApiError as exc:
            if exc.code == "cancelled":
                raise SourceUnavailableError(DEADLINE_MESSAGE) from None
            msg = f"abook.link search failed: {exc}"
            raise SourceUnavailableError(msg) from None

        releases: list[Release] = []
        seen_ids: set[str] = set()
        for item, meta, details in collected:
            source_id = str(item.get("id"))
            if source_id in seen_ids:
                continue
            seen_ids.add(source_id)

            author = str(meta.get("author") or "").strip()
            title = _title_with_year(meta, str(item.get("subject") or ""))
            display_title = f"{author} - {title}" if author else title
            created = str(item.get("createdAt") or "")
            posted_date = created[:10] if created else None

            raw_format = details.get("format") or meta.get("format")
            narrator = str(details.get("narrator") or meta.get("narrator") or "").strip() or None
            size_bytes = _coerce_size_bytes(details.get("sizeBytes"))
            description = details.get("description")
            cover_url = details.get("coverUrl")

            releases.append(
                Release(
                    source=SOURCE_NAME,
                    source_id=source_id,
                    title=display_title,
                    format=_extract_format(raw_format),
                    language="en",
                    size=_human_size(size_bytes),
                    size_bytes=size_bytes,
                    download_url=None,
                    info_url=item.get("url") or None,
                    protocol=ReleaseProtocol.NZB,
                    indexer="abook.link",
                    seeders=None,
                    peers=None,
                    content_type="audiobook",
                    extra={
                        "author": author or None,
                        "year": str(meta.get("year")) if meta.get("year") else None,
                        "narrator": narrator,
                        "series_name": str(meta.get("series") or "").strip() or None,
                        "series_position": _parse_position(meta.get("seriesNumber")),
                        "posted_date": posted_date,
                        "board": _board_name(item),
                        "subject": item.get("subject"),
                        "detail_url": item.get("url"),
                        "preview": str(cover_url).strip() if cover_url else None,
                        "description": str(description).strip() if description else None,
                        "duration": details.get("duration"),
                        "publisher": meta.get("publisher"),
                        "language": "en",
                        "content_type": "audiobook",
                    },
                )
            )

        logger.info("Found %s releases from abook.link", len(releases))
        return releases

    def get_column_config(self) -> ReleaseColumnConfig:
        """Release list columns: format, size, board, posted date."""
        return ReleaseColumnConfig(
            columns=[
                ColumnSchema(
                    key="format",
                    label="Format",
                    render_type=ColumnRenderType.BADGE,
                    align=ColumnAlign.CENTER,
                    width="80px",
                    color_hint=ColumnColorHint(type="map", value="format"),
                    uppercase=True,
                    fallback="",
                ),
                ColumnSchema(
                    key="size",
                    label="Size",
                    render_type=ColumnRenderType.SIZE,
                    align=ColumnAlign.CENTER,
                    width="80px",
                    hide_mobile=False,
                    sortable=True,
                    sort_key="size_bytes",
                ),
                ColumnSchema(
                    key="extra.board",
                    label="Board",
                    render_type=ColumnRenderType.TEXT,
                    align=ColumnAlign.LEFT,
                    width="120px",
                    hide_mobile=True,
                    fallback="",
                ),
                ColumnSchema(
                    key="extra.posted_date",
                    label="Posted",
                    render_type=ColumnRenderType.TEXT,
                    align=ColumnAlign.CENTER,
                    width="96px",
                    hide_mobile=True,
                    fallback="",
                ),
            ],
            grid_template="minmax(0,2fr) 80px 80px 120px 96px",
            leading_cell=LeadingCellConfig(type=LeadingCellType.THUMBNAIL, key="extra.preview"),
            supported_filters=["format"],
        )
