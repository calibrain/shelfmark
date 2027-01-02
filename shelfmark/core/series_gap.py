"""Series-gap report: the volumes of a collected series that are not on the shelf.

For every series an enabled library holds (Calibre for ebooks, Audiobookshelf for
audiobooks), Hardcover's series listing is the reference for which volumes exist. Each
volume is then, per format, owned (the library matcher says so, or the library holds
that series at the same position), requested (a request exists in any status), or
missing. Chosen missing volumes are requested through the path shelf sync uses, so
automatic downloads, dedup and request policy apply unchanged.

Hardcover answers live in the metadata cache for a day, so the report costs one series
search and one series fetch per library series the first time and nothing after. Each
build also runs under a time budget and reports the series it did not get to as
pending; the caller asks again until nothing is pending. The Hardcover provider's own
pacing and 429 back-off apply to every call made here.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from shelfmark.core import library_index
from shelfmark.core.cache import get_metadata_cache
from shelfmark.core.hardcover_sync import _book_to_book_data, _build_provider, resolve_request_owner
from shelfmark.core.logger import setup_logger
from shelfmark.core.request_policy import normalize_content_type
from shelfmark.core.text_match import (
    author_surname,
    bundle_markers,
    canonical_numeral,
    is_bundle_title,
    isbn_variants,
    numeral_tokens,
    title_tokens_match,
    tokens,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from shelfmark.core.library_providers import LibraryEntry
    from shelfmark.core.user_db import UserDB
    from shelfmark.metadata_providers import BookMetadata

logger = setup_logger(__name__)

FORMATS = ("ebook", "audiobook")
VOLUME_CACHE_TTL = 24 * 60 * 60
# A series Hardcover does not know is asked about again after an hour, not a day: a
# library series renamed to match Hardcover should show up the same morning.
UNRESOLVED_CACHE_TTL = 60 * 60
BUILD_BUDGET_SECONDS = 20.0
MAX_REQUEST_ITEMS = 200
_MAX_VOLUMES = 500
_CACHE_PREFIX = "series-gap:"
# Words naming the packaging rather than the series: "Dune Series" and "Dune" are one.
_SERIES_NOISE = frozenset({"series", "the", "a", "an"})
# A bracketed tail on a library series name ("The Vampire Chronicles (Frank Muller)") is the
# narrator or the edition, which Hardcover's series name does not carry.
_BRACKETED = re.compile(r"\s*[(\[][^)\]]*[)\]]")
# Hardcover often lists the same series twice (a stray duplicate with no books, a spelling
# variant, a wrong credit), so a few candidates are tried before the answer is "not found".
MAX_CANDIDATES = 4

# Position ranges in Hardcover ``book_series.details`` ("1-3", "1–3", "0.5-3", "1 to 3").
_POSITION_RANGE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:-|\u2013|\u2014|\bto\b|\bthru\b|\bthrough\b)\s*(\d+(?:\.\d+)?)(?![\w.])",
    re.IGNORECASE,
)
_POSITION_NUMBER = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")
# Explicit range markers inside a compilation title when ``details`` is missing ("Books 1-3",
# "(#1-3)", "Vols. 1-3"). Narrower than ``_POSITION_RANGE`` so years in titles are not read.
_TITLE_RANGE = re.compile(
    r"(?:\b(?:books?|vols?\.?|volumes?)\s*|#\s*|\(\s*#?\s*)"
    r"(\d+(?:\.\d+)?)\s*(?:-|\u2013|\u2014|\bto\b|\bthru\b|\bthrough\b)\s*(\d+(?:\.\d+)?)(?!\d)",
    re.IGNORECASE,
)
# Leading series-label+number prefix like "First Law World 01: " or "DCC 1: "
# (aligned with audiobookshelf._SERIES_PREFIX).
_SERIES_TITLE_PREFIX = re.compile(
    r"^(?P<label>[^\d:]{1,40}?)\s+(?P<number>\d+(?:\.\d+)?)\s*:\s*(?=\S)"
)

_build_lock = threading.Lock()


# The fixed sentences the request route answers with. The detailed reason a SeriesGapError
# carries goes to the log, so no exception text reaches a response.
INVALID_ITEMS_MESSAGE = (
    "The volumes to request are not valid: send a non-empty list of at most "
    f"{MAX_REQUEST_ITEMS} items, each with series_id, provider_id and content_type "
    "('ebook' or 'audiobook')."
)
NO_OWNER_MESSAGE = "No admin user exists to own the requests"


class SeriesGapError(ValueError):
    """A request the report cannot act on, with the HTTP status it maps to."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def series_key(name: str | None) -> str:
    """The grouping key for a series name: its words, minus packaging words."""
    return " ".join(tok for tok in tokens(name) if tok not in _SERIES_NOISE)


@dataclass
class LibrarySeries:
    """One series as the libraries hold it, across formats."""

    key: str
    name: str
    author: str | None
    # Content type -> positions held. A format is collected when its key is present,
    # even with no positions (the library filed the books without numbering them).
    positions: dict[str, set[float]] = field(default_factory=dict)
    entries: dict[str, list[LibraryEntry]] = field(default_factory=dict)


def library_series(entries_by_type: Mapping[str, list[LibraryEntry]]) -> list[LibrarySeries]:
    """The series the libraries hold, grouped across formats by name, sorted by name.

    Two series with one name by different authors stay apart: merging them would pool both
    authors' positions under one of them and could show a missing volume as owned. An entry
    whose author is unknown joins the first series of that name.
    """
    by_name: dict[str, list[LibrarySeries]] = {}
    for content_type in FORMATS:
        for entry in entries_by_type.get(content_type, ()):
            name_key = series_key(entry.series_name)
            if not name_key or not entry.series_name:
                continue
            surname = author_surname(entry.author)
            groups = by_name.setdefault(name_key, [])
            series = next(
                (
                    group
                    for group in groups
                    if surname is None
                    or author_surname(group.author) is None
                    or author_surname(group.author) == surname
                ),
                None,
            )
            if series is None:
                key = f"{name_key}|{surname}" if groups else name_key
                series = LibrarySeries(key, entry.series_name.strip(), entry.author)
                groups.append(series)
            elif series.author is None and entry.author:
                series.author = entry.author
            held = series.positions.setdefault(content_type, set())
            series.entries.setdefault(content_type, []).append(entry)
            if entry.series_index is not None:
                held.add(float(entry.series_index))
    return sorted(
        (series for groups in by_name.values() for series in groups),
        key=lambda series: (series.name.casefold(), series.key),
    )


@dataclass
class SeriesCompilation:
    """One Hardcover compilation (omnibus / boxed set) belonging to a series."""

    book: BookMetadata
    details: str | None = None
    position: float | None = None
    isbns: frozenset[str] = frozenset()
    asins: frozenset[str] = frozenset()


@dataclass
class HardcoverSeries:
    """Hardcover's listing for a series: one volume per position, released only."""

    id: int
    name: str
    volumes: list[BookMetadata]
    compilations: list[SeriesCompilation] = field(default_factory=list)

    @property
    def author(self) -> str | None:
        for book in self.volumes:
            if book.authors:
                return book.authors[0]
        return None


@dataclass
class Listing:
    """Hardcover's answer for a library series.

    ``series`` when Hardcover lists it, else ``message`` says why not. ``pending`` means
    the answer is not cached and this build did not have time to fetch it.
    """

    series: HardcoverSeries | None = None
    message: str | None = None
    pending: bool = False


def hardcover_provider() -> Any | None:
    """The Hardcover provider on the app-level token, or None when none is configured."""
    return _build_provider()


def clear_cache() -> int:
    """Forget every cached Hardcover answer; returns how many entries were dropped."""
    return get_metadata_cache().invalidate_prefix(_CACHE_PREFIX)


def _resolution_key(series: LibrarySeries) -> str:
    return f"{_CACHE_PREFIX}resolve:{series.key}|{author_surname(series.author) or ''}"


def _volumes_key(series_id: int) -> str:
    return f"{_CACHE_PREFIX}volumes:{series_id}"


def _compilations_key(series_id: int) -> str:
    return f"{_CACHE_PREFIX}compilations:{series_id}"


def _hit_document(hit: object) -> dict[str, Any] | None:
    if not isinstance(hit, dict):
        return None
    document = hit.get("document", hit)
    return document if isinstance(document, dict) else None


def _int(value: object) -> int:
    try:
        return int(str(value))
    except TypeError, ValueError:
        return 0


def _series_keys(name: str) -> set[str]:
    """The keys a series name goes by: whole, and without a bracketed narrator or edition."""
    return {key for key in (series_key(name), series_key(_BRACKETED.sub("", name))) if key}


def _search_series(provider: Any, series: LibrarySeries) -> list[dict[str, Any]]:
    """Hardcover's series that could be this one, best first, as ``{"id", "name"}`` dicts.

    A name that matches exactly (packaging words and a bracketed narrator aside) comes before
    one that merely holds the library's words ("Dungeon Crawler Carl" finds "Dungeon Crawler
    Carl (DCC)"), and within each the series with the most primary books first, which puts the
    real listing ahead of an empty duplicate. A candidate credited to another author is never
    offered. The caller checks the volumes, so the first candidate that holds up wins.
    """
    from shelfmark.metadata_providers.hardcover import (
        SERIES_SEARCH_FIELDS,
        SERIES_SEARCH_SORT,
        SERIES_SEARCH_WEIGHTS,
    )

    hits = provider._search_field_hits(
        query=series.name,
        query_type="Series",
        limit=10,
        sort=SERIES_SEARCH_SORT,
        fields=SERIES_SEARCH_FIELDS,
        weights=SERIES_SEARCH_WEIGHTS,
    )
    surname = author_surname(series.author)
    wanted = _series_keys(series.name) | {series.key}
    bare_words = set(tokens(_BRACKETED.sub("", series.name)))
    exact: list[tuple[int, dict[str, Any]]] = []
    partial: list[tuple[int, dict[str, Any]]] = []
    for hit in hits or []:
        document = _hit_document(hit)
        if document is None:
            continue
        series_id = _int(document.get("id"))
        name = str(document.get("name") or "").strip()
        if series_id < 1 or not name:
            continue
        author_name = document.get("author_name")
        if not author_name and isinstance(document.get("author"), dict):
            author_name = document["author"].get("name")
        if surname and author_name and surname not in tokens(str(author_name)):
            continue
        candidate = {"id": series_id, "name": name}
        weight = _int(document.get("primary_books_count")) or _int(document.get("books_count"))
        if series_key(name) in wanted:
            exact.append((weight, candidate))
        elif title_tokens_match(series.name, set(tokens(name))) or title_tokens_match(
            " ".join(sorted(bare_words)), set(tokens(name))
        ):
            partial.append((weight, candidate))
    # sorted() is stable, so equal weights keep Hardcover's own ranking.
    ranked = sorted(exact, key=lambda item: -item[0]) + sorted(partial, key=lambda item: -item[0])
    return [candidate for _weight, candidate in ranked]


def _position(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value))
    except ValueError:
        return None


def _fetch_volumes(provider: Any, series_id: int) -> list[BookMetadata]:
    """Hardcover's released, non-compilation volumes for a series, in series order."""
    result = provider._fetch_series_books_by_id(
        series_id,
        1,
        _MAX_VOLUMES,
        exclude_compilations=True,
        exclude_unreleased=True,
    )
    volumes: list[BookMetadata] = []
    for book in result.books or []:
        position = _position(book.series_position)
        if position is None:
            continue
        book.series_position = position
        volumes.append(book)
    return volumes


def _volumes_by_author(volumes: list[BookMetadata], author: str | None) -> bool:
    """True when some volume is credited to the library's author (or none is known)."""
    surname = author_surname(author)
    if surname is None:
        return True
    return any(surname in tokens(name) for book in volumes for name in book.authors)


def _cached_volumes(provider: Any, series_id: int, *, fetch: bool) -> list[BookMetadata] | None:
    """Cached volumes for a Hardcover series id, fetched when allowed and not cached.

    An empty answer is not cached: Hardcover answering nothing is a failed call (rate
    limit, outage) far more often than an empty series, and a day of that would hide
    the series.
    """
    cache = get_metadata_cache()
    cached = cache.get(_volumes_key(series_id))
    if isinstance(cached, list):
        return list(cached)
    if not fetch:
        return None
    volumes = _fetch_volumes(provider, series_id)
    if volumes:
        cache.set(_volumes_key(series_id), volumes, VOLUME_CACHE_TTL)
    return volumes


def _fetch_compilations(provider: Any, series_id: int) -> list[SeriesCompilation] | None:
    """Hardcover's compilations (omnibuses / boxed sets) for a series, if supported.

    Returns ``None`` when the provider lookup failed so callers avoid caching failures.
    """
    fetcher = getattr(provider, "_fetch_series_compilations_by_id", None)
    if not callable(fetcher):
        return []
    raw_items = fetcher(series_id)
    if not isinstance(raw_items, list):
        return None
    compilations: list[SeriesCompilation] = []
    for item in raw_items:
        if isinstance(item, SeriesCompilation):
            compilations.append(item)
            continue
        if not isinstance(item, dict):
            continue
        book = item.get("book")
        if book is None:
            continue
        raw_details = item.get("details")
        details = str(raw_details).strip() if raw_details is not None else None
        raw_isbns = item.get("isbns") or ()
        parsed_isbns: set[str] = set()
        if isinstance(raw_isbns, (list, set, frozenset, tuple)):
            for raw_isbn in raw_isbns:
                parsed_isbns.update(isbn_variants(raw_isbn))
        raw_asins = item.get("asins") or ()
        parsed_asins: set[str] = set()
        if isinstance(raw_asins, (list, set, frozenset, tuple)):
            for raw_asin in raw_asins:
                normalized_asin = str(raw_asin or "").strip().upper()
                if normalized_asin:
                    parsed_asins.add(normalized_asin)
        compilations.append(
            SeriesCompilation(
                book=book,
                details=details or None,
                position=_position(item.get("position")),
                isbns=frozenset(parsed_isbns),
                asins=frozenset(parsed_asins),
            )
        )
    return compilations


def _cached_compilations(
    provider: Any, series_id: int, *, fetch: bool
) -> list[SeriesCompilation] | None:
    cache = get_metadata_cache()
    cached = cache.get(_compilations_key(series_id))
    if isinstance(cached, list):
        return list(cached)
    if not fetch:
        return None
    compilations = _fetch_compilations(provider, series_id)
    if compilations is not None:
        cache.set(_compilations_key(series_id), compilations, VOLUME_CACHE_TTL)
    return compilations


def _positions_in_range(
    start: float, end: float, volume_positions: Collection[float]
) -> set[float]:
    if end < start:
        return set()
    # Integer-bounded ranges ("1-3") cover main numbered volumes (1, 2, 3) and do not
    # claim separate fractional novellas (2.5) unless a fractional bound or explicit
    # position names them.
    if start.is_integer() and end.is_integer():
        return {pos for pos in volume_positions if start <= pos <= end and pos.is_integer()}
    return {pos for pos in volume_positions if start <= pos <= end}


def _parse_position_spec(spec: str | None, volume_positions: Collection[float]) -> set[float]:
    """Parse Hardcover ``book_series.details`` (e.g. ``"1-3"``, ``"0.5, 1–3"``) into positions."""
    if not spec or not volume_positions:
        return set()
    covered: set[float] = set()
    remainder = spec
    for match in _POSITION_RANGE.finditer(spec):
        start = _position(match.group(1))
        end = _position(match.group(2))
        if start is not None and end is not None:
            covered.update(_positions_in_range(start, end, volume_positions))
    remainder = _POSITION_RANGE.sub(" ", remainder)
    for match in _POSITION_NUMBER.finditer(remainder):
        pos = _position(match.group(1))
        if pos is not None and pos in volume_positions:
            covered.add(pos)
    return covered


def _compilation_positions(
    compilation: SeriesCompilation, volume_positions: Collection[float]
) -> set[float]:
    """Series volume positions covered by ``compilation``."""
    covered = _parse_position_spec(compilation.details, volume_positions)
    if covered:
        return covered
    title = compilation.book.title or ""
    for match in _TITLE_RANGE.finditer(title):
        start = _position(match.group(1))
        end = _position(match.group(2))
        if start is not None and end is not None:
            covered.update(_positions_in_range(start, end, volume_positions))
    if covered:
        return covered
    if compilation.position is not None and compilation.position in volume_positions:
        return {compilation.position}
    return set()


def _extract_range_pairs(text: str | None) -> tuple[set[tuple[float, float]], str]:
    """Extract book-number ranges (e.g. ``1-3``, ``0.5-3``) and return text with ranges stripped."""
    if not text:
        return set(), ""
    ranges: set[tuple[float, float]] = set()
    stripped_parts: list[str] = []
    last_end = 0
    for match in _POSITION_RANGE.finditer(text):
        start = _position(match.group(1))
        end = _position(match.group(2))
        if start is not None and end is not None and 0 <= start <= end < 1000:
            ranges.add((start, end))
            stripped_parts.append(text[last_end : match.start()])
            stripped_parts.append(" ")
            last_end = match.end()
    stripped_parts.append(text[last_end:])
    return ranges, "".join(stripped_parts)


def _compilation_ranges(compilation: SeriesCompilation) -> set[tuple[float, float]]:
    details_ranges, _ = _extract_range_pairs(compilation.details)
    if details_ranges:
        return details_ranges
    title_ranges, _ = _extract_range_pairs(compilation.book.title)
    return title_ranges


def _standalone_numbers(text: str) -> set[str]:
    return {tok for tok in numeral_tokens(text) if tok.isdigit()}


def _strip_series_prefix(title: str | None, *, has_series: bool) -> str:
    """Strip leading series-label+number prefixes like ``First Law World 01: ``.

    Preserves prefixes that themselves carry bundle/collection wording (such as
    ``The First Law Box Set 2: Books 4-6``) so set numbers are never discarded.
    """
    if not title or not has_series:
        return title or ""
    match = _SERIES_TITLE_PREFIX.match(title)
    if not match:
        return title
    label = match.group("label")
    if bundle_markers(set(tokens(label))) or is_bundle_title(label):
        return title
    return title[match.end() :]


def _compilation_query(
    compilation: SeriesCompilation, *, title: str | None = None
) -> library_index.MatchQuery:
    book = compilation.book
    external_ids = (
        frozenset({(book.provider, str(book.provider_id))}) if book.provider_id else frozenset()
    )
    isbns = isbn_variants(book.isbn_13) | isbn_variants(book.isbn_10) | compilation.isbns
    return library_index.MatchQuery(
        title=title if title is not None else (book.title or book.search_title or ""),
        surname=author_surname(book.search_author or (book.authors[0] if book.authors else "")),
        isbns=isbns,
        asins=compilation.asins,
        external_ids=external_ids,
    )


def _entry_matches_compilation(entry: LibraryEntry, compilation: SeriesCompilation) -> bool:
    """True when ``entry`` is the owned copy of ``compilation``.

    Identifiers (Hardcover ID, edition ISBNs, edition ASINs) match unconditionally. When
    no identifier matches, fall back to title+author matching against the full compilation
    title only when the entry has no conflicting Hardcover ID, carries bundle/collection
    wording, and has no conflicting set number or volume range.
    """
    full_query = _compilation_query(compilation)
    if (
        full_query.external_ids & entry.external_ids
        or full_query.isbns & entry.isbns
        or full_query.asins & entry.asins
    ):
        return True
    if any(provider == "hardcover" for provider, _value in entry.external_ids):
        return False
    if not (bundle_markers(entry.title_tokens) or is_bundle_title(entry.title)):
        return False

    comp_ranges = _compilation_ranges(compilation)
    comp_title = _strip_series_prefix(
        compilation.book.title, has_series=bool(compilation.book.series_name)
    )
    _, comp_title_without_ranges = _extract_range_pairs(comp_title)

    if entry.title:
        entry_title = _strip_series_prefix(entry.title, has_series=bool(entry.series_name))
        entry_ranges, entry_without_ranges = _extract_range_pairs(entry_title)
        if entry_ranges and comp_ranges and entry_ranges != comp_ranges:
            return False
        if entry_ranges and not comp_ranges:
            return False
        if _standalone_numbers(entry_without_ranges) != _standalone_numbers(
            comp_title_without_ranges
        ):
            return False
    else:
        entry_ranges = set()
        entry_token_numbers = {
            num for tok in entry.title_tokens if (num := canonical_numeral(tok)).isdigit()
        }
        comp_title_numbers = _standalone_numbers(comp_title)
        if entry_token_numbers != comp_title_numbers:
            return False

    if library_index.find_match(full_query, [entry]) is not None:
        return True

    search_title = compilation.book.search_title
    if (
        entry_ranges
        and entry_ranges == comp_ranges
        and search_title
        and search_title != full_query.title
    ):
        search_query = _compilation_query(compilation, title=search_title)
        return library_index.find_match(search_query, [entry]) is not None
    return False


def _series_format_positions(
    series: LibrarySeries | None,
    content_type: str,
    *,
    entries: list[LibraryEntry],
    volumes: list[BookMetadata],
    compilations: list[SeriesCompilation],
) -> tuple[set[float], set[float]]:
    """Return ``(individual_positions, collection_positions)`` for one series and format."""
    volume_positions = {
        pos for book in volumes if (pos := _position(book.series_position)) is not None
    }
    matched_entries: set[LibraryEntry] = set()
    collection_positions: set[float] = set()
    for compilation in compilations:
        covered = _compilation_positions(compilation, volume_positions)
        if not covered:
            continue
        for entry in entries:
            if _entry_matches_compilation(entry, compilation):
                matched_entries.add(entry)
                collection_positions.update(covered)

    if series is None:
        individual_positions: set[float] = set()
    elif series.entries:
        individual_positions = {
            float(entry.series_index)
            for entry in series.entries.get(content_type, ())
            if entry.series_index is not None and entry not in matched_entries
        }
    else:
        individual_positions = set(series.positions.get(content_type, ()))
    return individual_positions, collection_positions


def lookup(provider: Any, series: LibrarySeries, *, fetch: bool = True) -> Listing:
    """Hardcover's listing for ``series``, from the cache or (when ``fetch``) Hardcover."""
    cache = get_metadata_cache()
    resolution = cache.get(_resolution_key(series))
    if not isinstance(resolution, dict):
        if not fetch:
            return Listing(pending=True)
        candidates = _search_series(provider, series)
        if not candidates:
            cache.set(_resolution_key(series), {"id": None}, UNRESOLVED_CACHE_TTL)
            return Listing(message="Not found on Hardcover")
        message: str | None = None
        refused: str | None = None
        for found in candidates[:MAX_CANDIDATES]:
            volumes = _cached_volumes(provider, found["id"], fetch=True) or []
            if not volumes:
                message = message or f"Hardcover listed no released volumes for '{found['name']}'"
                continue
            if not _volumes_by_author(volumes, series.author):
                credited = next(
                    (book.authors[0] for book in volumes if book.authors), "another author"
                )
                refused = (
                    refused
                    or f"Hardcover's '{found['name']}' is by {credited}, not {series.author}"
                )
                continue
            cache.set(_resolution_key(series), dict(found), VOLUME_CACHE_TTL)
            compilations = _cached_compilations(provider, found["id"], fetch=True)
            if compilations is None:
                return Listing(message=f"Hardcover compilation lookup failed for '{found['name']}'")
            return Listing(
                series=HardcoverSeries(found["id"], found["name"], volumes, compilations)
            )
        # Only a refusal is remembered: an empty answer is more often a failed call than an
        # empty series, and a stale "no volumes" would hide the series for the cache's life.
        if refused:
            cache.set(
                _resolution_key(series), {"id": None, "message": refused}, UNRESOLVED_CACHE_TTL
            )
            return Listing(message=refused)
        return Listing(message=message)

    series_id = _int(resolution.get("id"))
    if series_id < 1:
        return Listing(message=str(resolution.get("message") or "Not found on Hardcover"))
    volumes = _cached_volumes(provider, series_id, fetch=fetch)
    if volumes is None:
        return Listing(pending=True)
    name = str(resolution.get("name") or "")
    if not volumes:
        return Listing(message=f"Hardcover listed no released volumes for '{name}'")
    compilations = _cached_compilations(provider, series_id, fetch=fetch)
    if compilations is None:
        if not fetch:
            return Listing(pending=True)
        return Listing(message=f"Hardcover compilation lookup failed for '{name}'")
    return Listing(series=HardcoverSeries(series_id, name, volumes, compilations))


@dataclass
class RequestedIndex:
    """Every request in any status, keyed the two ways a volume can match one."""

    # (provider, provider_id, content_type): ids are only unique within one provider
    keys: set[tuple[str, str, str]] = field(default_factory=set)
    titles: set[tuple[str, str, str]] = field(default_factory=set)  # (title, author, type)


def _match_text(value: object) -> str:
    return " ".join(tokens(str(value or "")))


def _author_of(book: BookMetadata) -> str:
    return book.search_author or (book.authors[0] if book.authors else "")


def requested_index(user_db: UserDB) -> RequestedIndex:
    index = RequestedIndex()
    for row in user_db.list_requests():
        book_data = row.get("book_data") or {}
        if not isinstance(book_data, dict):
            continue
        content_type = normalize_content_type(
            row.get("content_type") or book_data.get("content_type")
        )
        provider_id = book_data.get("provider_id") or book_data.get("id")
        if provider_id is not None:
            index.keys.add((str(book_data.get("provider") or ""), str(provider_id), content_type))
        title = _match_text(book_data.get("title"))
        if title:
            index.titles.add((title, _match_text(book_data.get("author")), content_type))
    return index


def _is_requested(index: RequestedIndex, book: BookMetadata, content_type: str) -> bool:
    if (str(book.provider or ""), str(book.provider_id), content_type) in index.keys:
        return True
    return (_match_text(book.title), _match_text(_author_of(book)), content_type) in index.titles


def volume_status(
    book: BookMetadata,
    content_type: str,
    *,
    entries: list[LibraryEntry],
    positions: set[float],
    requested: RequestedIndex,
    collection_positions: set[float] | None = None,
) -> str:
    """``owned``, ``collection``, ``requested`` or ``missing`` for one volume and format.

    Owned when the library matcher finds the book, or the library holds this series at
    the volume's position under whatever title it gave it. A collection (an omnibus
    holding the volume, matched either by title or through Hardcover's compilation
    metadata) is reported as such. Requested counts any status, so a rejected or
    cancelled request still stops the volume from being offered again.
    """
    holding = library_index.match_entries(book, entries)
    if holding == "owned" or book.series_position in positions:
        return "owned"
    if holding == "collection" or (
        collection_positions is not None and book.series_position in collection_positions
    ):
        return "collection"
    if _is_requested(requested, book, content_type):
        return "requested"
    return "missing"


def _volume_row(
    book: BookMetadata,
    *,
    entries_by_type: Mapping[str, list[LibraryEntry]],
    positions_by_type: Mapping[str, tuple[set[float], set[float]]],
    requested: RequestedIndex,
) -> dict[str, Any]:
    statuses: dict[str, str | None] = {}
    for content_type, entries in entries_by_type.items():
        # A format the series is not collected in still gets a status (nothing held, so
        # missing unless requested), so its volumes can be picked one by one.
        positions, collection_positions = positions_by_type.get(content_type, (set(), set()))
        statuses[content_type] = volume_status(
            book,
            content_type,
            entries=entries,
            positions=positions,
            collection_positions=collection_positions,
            requested=requested,
        )
    return {
        "position": book.series_position,
        "title": book.search_title or book.title,
        "provider_id": str(book.provider_id),
        "year": book.publish_year,
        "statuses": statuses,
    }


def _series_row(
    series: LibrarySeries,
    listing: Listing,
    *,
    entries_by_type: Mapping[str, list[LibraryEntry]],
    requested: RequestedIndex,
) -> dict[str, Any]:
    volumes: list[dict[str, Any]] = []
    hardcover: dict[str, Any] | None = None
    if listing.series is not None:
        hardcover = {
            "id": listing.series.id,
            "name": listing.series.name,
            "author": listing.series.author,
        }
        positions_by_type = {
            content_type: _series_format_positions(
                series,
                content_type,
                entries=entries,
                volumes=listing.series.volumes,
                compilations=listing.series.compilations,
            )
            for content_type, entries in entries_by_type.items()
        }
        volumes = [
            _volume_row(
                book,
                entries_by_type=entries_by_type,
                positions_by_type=positions_by_type,
                requested=requested,
            )
            for book in listing.series.volumes
        ]
    formats: dict[str, dict[str, Any]] = {}
    for content_type in entries_by_type:
        counts = {"owned": 0, "requested": 0, "missing": 0}
        for volume in volumes:
            status = volume["statuses"].get(content_type)
            if status in ("owned", "collection"):
                counts["owned"] += 1
            elif status in counts:
                counts[status] += 1
        formats[content_type] = {"collected": content_type in series.positions, **counts}
    if listing.pending:
        status = "pending"
    elif listing.series is None:
        status = "unresolved"
    else:
        status = "ok"
    return {
        "key": series.key,
        "name": series.name,
        "author": series.author,
        "status": status,
        "message": listing.message,
        "hardcover": hardcover,
        "formats": formats,
        "volumes": volumes,
    }


def _library_entries() -> dict[str, list[LibraryEntry]]:
    """Entries per enabled content type; raises LibraryUnavailableError when one is down."""
    return {
        content_type: library_index.entries_for_content_type(content_type, strict=True)
        for content_type in library_index.enabled_content_types()
    }


def build_report(
    user_db: UserDB,
    provider: Any,
    *,
    budget_seconds: float = BUILD_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """The report: every library series with its Hardcover volumes and their statuses.

    Series whose Hardcover answer is cached cost nothing. Uncached ones are fetched
    until ``budget_seconds`` is spent; the rest come back with status ``pending`` and
    are counted in ``pending`` so the caller knows to ask again.
    """
    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    entries_by_type = _library_entries()
    if not entries_by_type:
        return {"formats": [], "series": [], "pending": 0, "generated_at": generated_at}
    requested = requested_index(user_db)
    deadline = clock() + budget_seconds
    rows: list[dict[str, Any]] = []
    pending = 0
    with _build_lock:
        for series in library_series(entries_by_type):
            try:
                listing = lookup(provider, series, fetch=clock() < deadline)
            except Exception as exc:  # noqa: BLE001 - one series failing must not hide the rest
                logger.warning("series-gap: Hardcover lookup failed for '%s': %s", series.name, exc)
                listing = Listing(message="Hardcover lookup failed")
            if listing.pending:
                pending += 1
            rows.append(
                _series_row(series, listing, entries_by_type=entries_by_type, requested=requested)
            )
    return {
        "formats": list(entries_by_type),
        "series": rows,
        "pending": pending,
        "generated_at": generated_at,
    }


def _parse_item(raw: object) -> tuple[int, str, str]:
    if not isinstance(raw, dict):
        raise SeriesGapError("Each item must be an object")
    series_id = _int(raw.get("series_id"))
    provider_id = str(raw.get("provider_id") or "").strip()
    content_type = str(raw.get("content_type") or "").strip().lower()
    if series_id < 1:
        raise SeriesGapError("series_id must be a positive integer")
    if not provider_id:
        raise SeriesGapError("provider_id is required")
    if content_type not in FORMATS:
        raise SeriesGapError("content_type must be 'ebook' or 'audiobook'")
    return series_id, provider_id, content_type


def _note(book: BookMetadata) -> str:
    position = book.series_position
    number = f"{position:g}" if isinstance(position, (int, float)) else "?"
    return f"Series gap: {book.series_name or 'series'} #{number}"


def request_volumes(user_db: UserDB, provider: Any, items: object) -> dict[str, Any]:
    """Create a book-level request for each chosen volume, the way shelf sync does.

    Requests are owned by the lowest-id admin (the same owner as synced requests, so
    automatic downloads approve them). A volume the library already holds, or that any
    request already names, is skipped and reported as such; so is a duplicate the
    request service refuses. Raises SeriesGapError for a malformed payload and
    LibraryUnavailableError when a library cannot be read.
    """
    if not isinstance(items, list) or not items:
        raise SeriesGapError("items must be a non-empty list")
    if len(items) > MAX_REQUEST_ITEMS:
        raise SeriesGapError(f"At most {MAX_REQUEST_ITEMS} volumes per call")
    parsed = [_parse_item(raw) for raw in items]

    owner = resolve_request_owner(user_db)
    if owner is None:
        raise SeriesGapError(NO_OWNER_MESSAGE, status_code=503)
    entries_by_type = _library_entries()
    requested = requested_index(user_db)

    from shelfmark.core.requests_service import RequestServiceError, create_request

    summary: dict[str, Any] = {"created": 0, "skipped": 0, "errors": 0, "items": []}
    for series_id, provider_id, content_type in parsed:
        outcome: dict[str, Any] = {
            "series_id": series_id,
            "provider_id": provider_id,
            "content_type": content_type,
            "title": None,
            "result": None,
        }
        summary["items"].append(outcome)
        volumes = _cached_volumes(provider, series_id, fetch=True) or []
        book = next((b for b in volumes if str(b.provider_id) == provider_id), None)
        if book is None:
            outcome["result"] = "unknown_volume"
            summary["errors"] += 1
            continue
        outcome["title"] = book.search_title or book.title
        entries = entries_by_type.get(content_type)
        if entries is not None:
            compilations = _cached_compilations(provider, series_id, fetch=True)
            if compilations is None:
                logger.warning(
                    "series-gap: could not verify compilations for '%s' (series_id=%s)",
                    book.title,
                    series_id,
                )
                outcome["result"] = "error"
                outcome["message"] = "Could not check Hardcover compilations; please retry"
                summary["errors"] += 1
                continue
            _individual, collection_positions = _series_format_positions(
                None,
                content_type,
                entries=entries,
                volumes=volumes,
                compilations=compilations,
            )
            status = volume_status(
                book,
                content_type,
                entries=entries,
                positions=set(),
                collection_positions=collection_positions,
                requested=requested,
            )
        else:
            status = "requested" if _is_requested(requested, book, content_type) else "missing"
        if status != "missing":
            outcome["result"] = "owned" if status == "collection" else status
            summary["skipped"] += 1
            continue
        try:
            row = create_request(
                user_db,
                user_id=owner,
                source_hint=None,
                content_type=content_type,
                request_level="book",
                policy_mode="request_book",
                book_data=_book_to_book_data(book, content_type),
                note=_note(book),
            )
        except RequestServiceError as exc:
            if exc.code == "duplicate_pending_request":
                outcome["result"] = "requested"
                summary["skipped"] += 1
            else:
                logger.warning("series-gap: could not request '%s': %s", book.title, exc)
                outcome["result"] = "error"
                outcome["message"] = "The request could not be created"
                summary["errors"] += 1
            continue
        requested.keys.add((str(book.provider or ""), provider_id, content_type))
        outcome["result"] = "created"
        outcome["request_id"] = row.get("id")
        summary["created"] += 1
        logger.info(
            "series-gap: requested %s '%s' (%s #%s)",
            content_type,
            outcome["title"],
            book.series_name,
            book.series_position,
        )
    return summary
