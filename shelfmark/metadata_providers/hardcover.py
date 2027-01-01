"""Hardcover.app metadata provider. Requires API key."""

import math
import random
import re
import threading
import time
import unicodedata
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from shelfmark.core.cache import cache_key, cacheable, get_metadata_cache
from shelfmark.core.config import config as app_config
from shelfmark.core.languages import normalize_language
from shelfmark.core.logger import setup_logger
from shelfmark.core.request_helpers import coerce_bool, coerce_int, normalize_optional_text
from shelfmark.core.settings_registry import (
    ActionButton,
    CheckboxField,
    HeadingField,
    PasswordField,
    SelectField,
    SettingsField,
    register_settings,
)
from shelfmark.core.text_match import is_genre_descriptor, strip_alternate_title
from shelfmark.download.network import NetworkSession
from shelfmark.metadata_providers import (
    BookMetadata,
    DisplayField,
    DynamicSelectSearchField,
    MetadataCapability,
    MetadataProvider,
    MetadataSearchOptions,
    SearchField,
    SearchResult,
    SearchType,
    SimilarBook,
    SortOrder,
    TextSearchField,
    register_provider,
    register_provider_kwargs,
)

logger = setup_logger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable

HARDCOVER_API_URL = "https://api.hardcover.app/v1/graphql"
HARDCOVER_PAGE_SIZE = 25  # Hardcover API returns max 25 results per page
HARDCOVER_RATING_POOL_PAGES = 1  # fixed block so weighted pages stay disjoint and stable
# Hardcover reading formats: 2 = audiobook, 4 = ebook. Physical editions are not release aliases.
_RELEASE_FORMATS = {2: "audiobook", 4: "ebook"}
HARDCOVER_MIN_AUTHOR_PARTS = 2
HARDCOVER_MIN_TYPEAHEAD_QUERY_LENGTH = 2
HARDCOVER_MAX_SERIES_OPTIONS = 7
# Hardcover hands out short opaque tokens now ("hc_pat_...") instead of the ~500 char
# JWTs it used to, so the length floor only applies to keys without that prefix.
HARDCOVER_API_KEY_PREFIX = "hc_pat_"
HARDCOVER_BEARER_PREFIX_PATTERN = re.compile(r"^bearer\s+", re.IGNORECASE)
HARDCOVER_API_KEY_MIN_LENGTH = 100
HARDCOVER_LIST_URL_PATTERN = re.compile(
    r"^/(?:@([\w.-]+)/)?lists?/([\w-]+)/?$",
    re.IGNORECASE,
)

# A user's own Hardcover account by API key: (user id, username). Kept in memory only.
_OWN_ACCOUNT_IDENTITIES: dict[str, tuple[str, str | None]] = {}

LIST_LOOKUP_QUERY = """
query LookupListsBySlug($slug: String!) {
    lists(where: {slug: {_eq: $slug}}, limit: 20) {
        id
        slug
        user {
            username
        }
    }
}
"""

LIST_BOOKS_BY_ID_QUERY = """
query GetListBooksById($id: Int!, $limit: Int!, $offset: Int!) {
    lists(where: {id: {_eq: $id}}, limit: 1) {
        name
        slug
        user {
            username
        }
        books_count
        list_books(order_by: {position: asc}, limit: $limit, offset: $offset) {
            book {
                id
                title
                subtitle
                slug
                release_date
                headline
                description
                pages
                audio_seconds
                default_audio_edition {
                    audio_seconds
                }
                rating
                ratings_count
                users_count
                cached_image
                cached_contributors
                contributions(where: {contribution: {_eq: "Author"}}) {
                    author {
                        name
                    }
                }
                featured_book_series {
                    position
                    series {
                        id
                        name
                        primary_books_count
                    }
                }
            }
        }
    }
}
"""

USER_LISTS_QUERY = """
query GetUserLists {
    me {
        id
        username
        want_to_read_count: user_books_aggregate(where: {status_id: {_eq: 1}}) {
            aggregate {
                count(columns: [book_id], distinct: true)
            }
        }
        currently_reading_count: user_books_aggregate(where: {status_id: {_eq: 2}}) {
            aggregate {
                count(columns: [book_id], distinct: true)
            }
        }
        read_count: user_books_aggregate(where: {status_id: {_eq: 3}}) {
            aggregate {
                count(columns: [book_id], distinct: true)
            }
        }
        did_not_finish_count: user_books_aggregate(where: {status_id: {_eq: 5}}) {
            aggregate {
                count(columns: [book_id], distinct: true)
            }
        }
        lists(order_by: {name: asc}) {
            id
            name
            slug
            books_count
        }
        followed_lists(order_by: {created_at: desc}) {
            list {
                id
                name
                slug
                books_count
                user {
                    username
                }
            }
        }
    }
}
"""

USER_BOOKS_BY_STATUS_QUERY = """
query GetCurrentUserBooksByStatus($statusId: Int!, $limit: Int!, $offset: Int!) {
    me {
        status_books: user_books(
            where: {status_id: {_eq: $statusId}}
            distinct_on: [book_id]
            order_by: [{book_id: asc}, {created_at: desc}]
            limit: $limit
            offset: $offset
        ) {
            book {
                id
                title
                subtitle
                slug
                release_date
                headline
                description
                pages
                audio_seconds
                default_audio_edition {
                    audio_seconds
                }
                rating
                ratings_count
                users_count
                cached_image
                cached_contributors
                contributions(where: {contribution: {_eq: "Author"}}) {
                    author {
                        name
                    }
                }
                featured_book_series {
                    position
                    series {
                        id
                        name
                        primary_books_count
                    }
                }
            }
        }
        status_books_aggregate: user_books_aggregate(where: {status_id: {_eq: $statusId}}) {
            aggregate {
                count(columns: [book_id], distinct: true)
            }
        }
    }
}
"""

BOOK_TARGET_MEMBERSHIP_QUERY = """
query GetBookTargetMembership($bookId: Int!) {
    me {
        user_books(where: {book_id: {_eq: $bookId}}, limit: 1, order_by: [{created_at: desc}]) {
            id
            status_id
        }
        lists {
            id
            list_books(where: {book_id: {_eq: $bookId}}, limit: 1) {
                id
            }
        }
    }
}
"""

BOOK_TARGET_MEMBERSHIP_BATCH_QUERY = """
query GetBookTargetMembershipBatch($bookIds: [Int!]!) {
    me {
        user_books(where: {book_id: {_in: $bookIds}}, order_by: [{created_at: desc}]) {
            id
            book_id
            status_id
        }
        lists {
            id
            list_books(where: {book_id: {_in: $bookIds}}) {
                id
                book_id
            }
        }
    }
}
"""

INSERT_USER_BOOK_MUTATION = """
mutation AddBookToStatus($bookId: Int!, $statusId: Int!) {
    insert_user_book(object: {book_id: $bookId, status_id: $statusId}) {
        id
        error
        user_book {
            id
            book_id
            status_id
        }
    }
}
"""

UPDATE_USER_BOOK_MUTATION = """
mutation UpdateBookStatus($userBookId: Int!, $statusId: Int!) {
    update_user_book(id: $userBookId, object: {status_id: $statusId}) {
        id
        error
        user_book {
            id
            book_id
            status_id
        }
    }
}
"""

DELETE_USER_BOOK_MUTATION = """
mutation RemoveBookStatus($userBookId: Int!) {
    delete_user_book(id: $userBookId) {
        id
        book_id
        user_id
    }
}
"""

INSERT_LIST_BOOK_MUTATION = """
mutation AddBookToList($bookId: Int!, $listId: Int!) {
    insert_list_book(object: {book_id: $bookId, list_id: $listId}) {
        id
        list_book {
            id
            book_id
            list_id
        }
    }
}
"""

DELETE_LIST_BOOK_MUTATION = """
mutation RemoveBookFromList($listBookId: Int!) {
    delete_list_book(id: $listBookId) {
        id
        list_id
    }
}
"""

SEARCH_FIELD_OPTIONS_QUERY = """
query SearchFieldOptions(
    $query: String!,
    $queryType: String!,
    $limit: Int!,
    $page: Int!,
    $sort: String,
    $fields: String,
    $weights: String
) {
    search(
        query: $query,
        query_type: $queryType,
        per_page: $limit,
        page: $page,
        sort: $sort,
        fields: $fields,
        weights: $weights
    ) {
        error
        results
    }
}
"""

SERIES_BY_AUTHOR_IDS_QUERY = """
query SeriesByAuthorIds($authorIds: [Int!], $limit: Int!) {
    series(
        where: {
            author_id: {_in: $authorIds},
            canonical_id: {_is_null: true},
            state: {_eq: "active"}
        },
        limit: $limit,
        order_by: [{primary_books_count: desc_nulls_last}, {books_count: desc}, {name: asc}]
    ) {
        id
        name
        primary_books_count
        books_count
        author {
            name
        }
    }
}
"""

SERIES_BOOKS_BY_ID_QUERY = """
query GetSeriesBooks($seriesId: Int!) {
    series(where: {id: {_eq: $seriesId}}, limit: 1) {
        id
        name
        primary_books_count
        book_series(
            where: {
                book: {
                    canonical_id: {_is_null: true},
                    state: {_in: ["normalized", "normalizing"]}
                }
            }
            order_by: [{position: asc_nulls_last}, {book_id: asc}]
        ) {
            position
            book {
                id
                title
                subtitle
                slug
                release_date
                headline
                description
                pages
                audio_seconds
                default_audio_edition {
                    audio_seconds
                }
                rating
                ratings_count
                users_count
                compilation
                editions_count
                cached_image
                cached_contributors
                contributions(where: {contribution: {_eq: "Author"}}) {
                    author {
                        name
                    }
                }
                featured_book_series {
                    position
                    series {
                        id
                        name
                        primary_books_count
                    }
                }
            }
        }
    }
}
"""

AUTHOR_BOOKS_BY_ID_QUERY = """
query GetAuthorBooks($authorId: Int!, $limit: Int!, $offset: Int!) {
    authors(where: {id: {_eq: $authorId}}, limit: 1) {
        name
        contributions(
            where: {
                contributable_type: {_eq: "Book"},
                book: {
                    canonical_id: {_is_null: true},
                    state: {_in: ["normalized", "normalizing"]}
                }
            },
            order_by: __ORDER_BY__
            limit: $limit
            offset: $offset
        ) {
            contribution
            book {
                id
                title
                subtitle
                slug
                release_date
                headline
                description
                pages
                audio_seconds
                default_audio_edition {
                    audio_seconds
                }
                rating
                ratings_count
                users_count
                compilation
                editions_count
                cached_image
                cached_contributors
                contributions(where: {contribution: {_eq: "Author"}}) {
                    author {
                        name
                    }
                }
                featured_book_series {
                    position
                    series {
                        id
                        name
                        primary_books_count
                    }
                }
            }
        }
        contributions_aggregate(
            where: {
                contributable_type: {_eq: "Book"},
                book: {
                    canonical_id: {_is_null: true},
                    state: {_in: ["normalized", "normalizing"]}
                }
            }
        ) {
            aggregate {
                count
            }
        }
    }
}
"""

_AUTHOR_BOOKS_DEFAULT_ORDER_BY = (
    "[{book: {users_count: desc_nulls_last}}, {book: {ratings_count: desc_nulls_last}}, "
    "{book: {release_date: asc_nulls_last}}, {book: {id: asc}}]"
)
_AUTHOR_BOOKS_ORDER_BY: dict[SortOrder, str] = {
    SortOrder.RELEVANCE: _AUTHOR_BOOKS_DEFAULT_ORDER_BY,
    SortOrder.POPULARITY: _AUTHOR_BOOKS_DEFAULT_ORDER_BY,
    SortOrder.RATING: (
        "[{book: {rating: desc_nulls_last}}, {book: {ratings_count: desc_nulls_last}}, "
        "{book: {users_count: desc_nulls_last}}, {book: {id: asc}}]"
    ),
    SortOrder.NEWEST: "[{book: {release_date: desc_nulls_last}}, {book: {id: asc}}]",
    SortOrder.OLDEST: "[{book: {release_date: asc_nulls_last}}, {book: {id: asc}}]",
    SortOrder.SERIES_ORDER: (
        "[{book: {featured_book_series: {position: asc_nulls_last}}}, "
        "{book: {title: asc_nulls_last}}, {book: {id: asc}}]"
    ),
}


def _author_books_order_by(sort_value: SortOrder) -> str:
    return _AUTHOR_BOOKS_ORDER_BY.get(sort_value, _AUTHOR_BOOKS_DEFAULT_ORDER_BY)


HARDCOVER_STATUS_PREFIX = "status:"
HARDCOVER_STATUSES: list[dict] = [
    {"id": 1, "label": "Want to Read", "slug": "want-to-read", "query_key": "want_to_read_count"},
    {
        "id": 2,
        "label": "Currently Reading",
        "slug": "currently-reading",
        "query_key": "currently_reading_count",
    },
    {"id": 3, "label": "Read", "slug": "read", "query_key": "read_count"},
    {
        "id": 5,
        "label": "Did Not Finish",
        "slug": "did-not-finish",
        "query_key": "did_not_finish_count",
    },
]
HARDCOVER_STATUS_URL_SLUGS: dict[int, str] = {s["id"]: s["slug"] for s in HARDCOVER_STATUSES}
HARDCOVER_STATUS_GROUP = "Reading Status"
HARDCOVER_LIST_ID_PREFIX = "id:"
HARDCOVER_WRITABLE_TARGET_GROUPS = {HARDCOVER_STATUS_GROUP, "My Lists"}


@dataclass(frozen=True)
class HardcoverBookTargetState:
    """Current Hardcover target state for a specific book."""

    user_book_id: int | None
    status_id: int | None
    list_book_ids: dict[int, int]


class HardcoverGraphQLError(ValueError):
    """GraphQL request was rejected by Hardcover."""


class HardcoverRateLimitError(RuntimeError):
    """Hardcover kept answering 429 after the retries, or asked for a wait too long to sit out."""


# Hardcover's documented limits (docs.hardcover.app, Getting Started > Rate Limits): a token
# bucket of 10 (Free) that refills at 60 per minute, 5,000 requests a day. The per-user limit
# is shared with every other app and session on the same account, so pace below it.
HARDCOVER_RATE_BURST = 5
HARDCOVER_RATE_PER_SECOND = 0.8
HARDCOVER_RATE_LIMIT_ATTEMPTS = 3  # the first try plus two retries
HARDCOVER_RETRY_AFTER_CAP_SECONDS = 30.0  # longer than this (spent daily quota): give up

# Over some VPNs the first connection after a couple of idle minutes hangs until the timeout,
# and the search came back empty (#1736). Open a new connection once more when that happens. Safe for mutations too: urllib3 only retries a failed connect, which never reached
# Hardcover, and never resends a POST once the request went out (read=False).
HARDCOVER_CONNECT_RETRY = Retry(total=1, connect=1, read=False, other=0)


class _TokenBucket:
    """Thread-safe token bucket. ``acquire`` blocks until a request may go out.

    The clock and sleep are injectable so tests never wait for real.
    """

    def __init__(
        self,
        capacity: int,
        per_second: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._capacity = float(capacity)
        self._per_second = per_second
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._tokens = float(capacity)
        self._updated = clock()

    def _take_or_wait(self) -> float:
        """Take a token and return 0, or return how long to wait before trying again."""
        with self._lock:
            now = self._clock()
            if now > self._updated:
                gained = (now - self._updated) * self._per_second
                self._tokens = min(self._capacity, self._tokens + gained)
                self._updated = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return 0.0
            # _updated can sit in the future after penalize(): nothing refills before then.
            return (self._updated - now) + (1.0 - self._tokens) / self._per_second

    def acquire(self) -> None:
        while (wait := self._take_or_wait()) > 0.0:
            self._sleep(wait)

    def penalize(self, seconds: float) -> None:
        """Empty the bucket and hold every caller back for ``seconds``."""
        with self._lock:
            self._tokens = 0.0
            self._updated = max(self._updated, self._clock() + seconds)


_rate_limiter = _TokenBucket(HARDCOVER_RATE_BURST, HARDCOVER_RATE_PER_SECOND)


def _retry_jitter() -> float:
    return random.uniform(0.0, 1.0)  # noqa: S311 - spreading retries, not security


def _throttle_wait_seconds(response: requests.Response, attempt: int) -> float:
    """Seconds to wait after a 429: Retry-After when sent, else exponential backoff."""
    raw = response.headers.get("Retry-After")
    if raw is not None:
        with suppress(ValueError):
            seconds = float(raw)
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
    return float(2**attempt) + _retry_jitter()


class HardcoverTargetPayloadError(RuntimeError):
    """Hardcover returned an invalid payload while loading book targets."""


def _extract_graphql_error_message(payload: Any) -> str:
    """Extract a readable message from a GraphQL error payload."""
    if not isinstance(payload, dict):
        return ""

    errors = payload.get("errors", [])
    if not isinstance(errors, list):
        return ""

    messages: list[str] = []
    for error in errors:
        if not isinstance(error, dict):
            continue
        message = str(error.get("message") or "").strip()
        if message:
            messages.append(message)

    return "; ".join(messages)


# Mapping from abstract sort order to Hardcover sort parameter
# Note: release_year is more consistently populated than release_date_i
SORT_MAPPING: dict[SortOrder, str] = {
    SortOrder.RELEVANCE: "_text_match:desc,users_count:desc",
    SortOrder.POPULARITY: "users_count:desc",
    SortOrder.RATING: "rating:desc",
    SortOrder.NEWEST: "release_year:desc",
    SortOrder.OLDEST: "release_year:asc",
}

# Curated reader-interest genre set, grouped by broad fiction then nonfiction/hobbies.
# Each entry is (search key, display label, Hardcover Genre tag id, minimum taggings).
# The selection and order are editorial (not Hardcover tag-count popularity). Minimum
# taggings filter out loosely user-tagged books while keeping each genre browsable.
HARDCOVER_GENRE_BROWSE: tuple[tuple[str, str, int, int], ...] = (
    ("fantasy", "Fantasy", 2, 15),
    ("science-fiction", "Science Fiction", 6, 10),
    ("dystopian", "Dystopian", 23, 5),
    ("romance", "Romance", 11, 5),
    ("mystery", "Mystery", 7, 5),
    ("thriller", "Thriller", 18, 5),
    ("horror", "Horror", 52, 5),
    ("historical-fiction", "Historical Fiction", 28, 5),
    ("literary-fiction", "Literary Fiction", 899, 5),
    ("adventure", "Adventure", 4, 5),
    ("classics", "Classics", 1, 10),
    ("young-adult", "Young Adult", 3, 5),
    ("childrens", "Children's", 24, 2),
    ("comics", "Comics", 20, 3),
    ("manga", "Manga", 142, 3),
    ("humor", "Humor", 38, 3),
    ("poetry", "Poetry", 29, 2),
    ("war", "War", 21, 3),
    ("biography", "Biography", 16, 3),
    ("memoir", "Memoir", 372, 3),
    ("history", "History", 26, 5),
    ("science", "Science", 10, 3),
    ("philosophy", "Philosophy", 8, 3),
    ("psychology", "Psychology", 30, 3),
    ("self-help", "Self-Help", 3495, 3),
    ("business", "Business", 3435, 3),
    ("religion-spirituality", "Religion & Spirituality", 37, 2),
    ("nonfiction", "Nonfiction", 14, 5),
    ("politics", "Politics", 32, 2),
    ("crime", "Crime", 679, 3),
    ("cooking", "Cooking", 984, 2),
    ("travel", "Travel", 44, 2),
    ("art", "Art", 994, 2),
    ("music", "Music", 1847, 2),
    ("health-fitness", "Health & Fitness", 3505, 2),
    ("nature", "Nature", 1844, 2),
)

HARDCOVER_GENRE_ALIASES: dict[str, str] = {
    "sci-fi": "science-fiction",
    "scifi": "science-fiction",
    "sf": "science-fiction",
    "ya": "young-adult",
    "children": "childrens",
    "children's books": "childrens",
    "biography": "biography",
    "biography & memoir": "memoir",
    "biography-memoir": "memoir",
    "memoir": "memoir",
    "biographies": "biography",
    "religion": "religion-spirituality",
    "spirituality": "religion-spirituality",
    "non-fiction": "nonfiction",
    "true crime": "crime",
    "health": "health-fitness",
}

HARDCOVER_GENRE_BOOKS_QUERY = """
query GenreBooks($tag_id: Int!, $min_count: Int!, $limit: Int!, $offset: Int!__YEAR_DECL__) {
    books(
        where: __WHERE__
        order_by: __ORDER_BY__
        limit: $limit
        offset: $offset
    ) {
        id
        title
        subtitle
        slug
        release_date
        release_year
        description
        pages
        audio_seconds
        rating
        ratings_count
        users_count
        ratings_distribution
        editions_count
        literary_type_id
        compilation
        cached_image
        cached_tags
        cached_contributors
        contributions(where: {contribution: {_eq: "Author"}}) {
            author {
                name
            }
        }
        default_physical_edition {
            isbn_10
            isbn_13
            pages
            publisher {
                name
            }
            language {
                language
            }
        }
        default_ebook_edition {
            pages
            publisher {
                name
            }
            language {
                language
            }
        }
        default_audio_edition {
            audio_seconds
            language {
                language
            }
        }
        featured_book_series {
            position
            series {
                id
                name
                primary_books_count
            }
        }
    }
    books_aggregate(
        where: __WHERE__
    ) {
        aggregate {
            count
        }
    }
}
"""


def _resolve_hardcover_genre(value: str) -> tuple[str, str, int, int] | None:
    normalized = " ".join(value.strip().lower().split())
    if not normalized:
        return None
    normalized = HARDCOVER_GENRE_ALIASES.get(normalized, normalized)
    for slug, label, tag_id, min_count in HARDCOVER_GENRE_BROWSE:
        if normalized in {slug, label.lower()}:
            return slug, label, tag_id, min_count
    return None


def _hardcover_genre_order_by(sort_value: str) -> str:
    if sort_value == SortOrder.RELEVANCE.value:
        return "[{taggable_counts_aggregate: {max: {count: desc}}}, {users_count: desc}]"
    if sort_value == SortOrder.RATING.value:
        return "[{rating: desc}, {ratings_count: desc}]"
    if sort_value == SortOrder.NEWEST.value:
        return "{release_year: desc}"
    if sort_value == SortOrder.OLDEST.value:
        return "{release_year: asc}"
    return "{users_count: desc}"


def _hardcover_genre_where(exclude_compilations: bool, exclude_unreleased: bool) -> tuple[str, str]:
    """Build the GraphQL genre filter and any extra variable declaration."""
    conditions = [
        '{taggable_counts: {tag_id: {_eq: $tag_id}, taggable_type: {_eq: "Book"}, count: {_gte: $min_count}}}'
    ]
    year_decl = ""
    if exclude_compilations:
        conditions.append("{_or: [{compilation: {_eq: false}}, {compilation: {_is_null: true}}]}")
    if exclude_unreleased:
        conditions.append(
            "{_or: [{release_year: {_lte: $current_year}}, {release_year: {_is_null: true}}]}"
        )
        year_decl = ", $current_year: Int!"
    if len(conditions) == 1:
        return conditions[0], year_decl
    return "{_and: [" + ", ".join(conditions) + "]}", year_decl


# Highest rated must balance a 5.0 from one reader against well-reviewed books.
# Bayesian average with a prior mean and weight roughly equal to 25 ratings.
RATING_PRIOR_MEAN = 3.8
RATING_PRIOR_WEIGHT = 25.0


def _weighted_rating_score(item: dict[str, Any]) -> float:
    """Return a review-count-aware rating score for ordering search results."""
    try:
        rating = float(item.get("rating") or 0)
    except TypeError, ValueError:
        return 0.0
    if rating <= 0:
        return 0.0
    ratings_count = max(coerce_int(item.get("ratings_count"), 0), 0)
    if ratings_count <= 0:
        ratings_count = max(coerce_int(item.get("users_count"), 0), 0)
    return (rating * ratings_count + RATING_PRIOR_MEAN * RATING_PRIOR_WEIGHT) / (
        ratings_count + RATING_PRIOR_WEIGHT
    )


def _weighted_rating_hit_key(hit: Any) -> tuple[float, float, int]:
    """Return a deterministic weighted-rating sort key for a Typesense hit."""
    item = _unwrap_hit_document(hit)
    if not isinstance(item, dict):
        return (0.0, 0.0, 0)
    return (
        _weighted_rating_score(item),
        float(item.get("rating") or 0),
        coerce_int(item.get("ratings_count"), 0),
    )


def _weighted_book_data_key(book_data: dict[str, Any]) -> tuple[float, float, int]:
    """Return the same weighted-rating sort key for a raw Hardcover book row."""
    return (
        _weighted_rating_score(book_data),
        float(book_data.get("rating") or 0),
        coerce_int(book_data.get("ratings_count"), 0),
    )


# `fields` becomes Typesense's `query_by`, but Hardcover keeps `num_typos` and
# `query_by_weights` as fixed-length presets per query_type. Passing a different
# number of fields than the preset expects makes Typesense reject the whole search,
# complaining that the number of num_typos values does not match the number of
# query_by fields. So a Book search may only ever narrow to *these five* names --
# a shorter list is rejected outright rather than searched, and any weights sent
# alongside must match one-for-one.
# Weights only bias ranking: a field weighted 0 still matches, so `fields` can no
# longer restrict which fields a Book query looks at.
BOOK_SEARCH_FIELDS = "title,alternative_titles,author_names,series_names,isbns"
BOOK_SEARCH_FIELD_COUNT = 5
BOOK_TITLE_WEIGHTS = "5,1,0,0,0"
BOOK_TITLE_AUTHOR_WEIGHTS = "5,1,3,0,0"

SERIES_SEARCH_FIELDS = "name,books,author_name"
SERIES_SEARCH_WEIGHTS = "2,1,1"
SERIES_SEARCH_SORT = "_text_match:desc,readers_count:desc"
_SERIES_EDITION_VARIANT_RE = re.compile(
    r"\s*(?:\([^)]*\b(?:edition|1-in-2|parts?)\b[^)]*\)|,\s*#\s*\d+)\s*$",
    re.IGNORECASE,
)
AUTHOR_SUGGESTION_FIELDS = "name,name_personal,alternate_names"
AUTHOR_SUGGESTION_WEIGHTS = "4,3,2"
AUTHOR_SUGGESTION_SORT = "_text_match:desc,books_count:desc"
TITLE_SUGGESTION_FIELDS = BOOK_SEARCH_FIELDS
TITLE_SUGGESTION_WEIGHTS = "5,2,0,0,0"
TITLE_SUGGESTION_SORT = "_text_match:desc,users_count:desc"

# Hardcover forwards `sort` to Typesense's `sort_by` and rejects the whole search
# if it does not like the value -- an unknown field, a bare field name with no
# direction, more than three keys. A rejected search comes back as HTTP 200 with
# no GraphQL errors and a null `results` body, which is otherwise indistinguishable
# from "nothing matched"; the reason only shows up in the sibling `error` field,
# so every search asks for it. Dropping `sort` from the request is the one shape
# Hardcover always accepts -- an empty string is a value like any other and has
# been rejected too -- so retry that way and keep the fallback sticky for a while
# rather than paying for a doomed request on every search.
SORT_FALLBACK_TTL = 900.0
_sort_fallback_until = 0.0


def _without_sort(variables: dict[str, Any]) -> dict[str, Any]:
    """Drop `sort` entirely so Hardcover applies its own default ordering."""
    return {key: value for key, value in variables.items() if key != "sort"}


def _search_payload_rejected(result: dict[str, Any] | None) -> bool:
    """Report whether Hardcover answered a search with a null results body.

    A search that genuinely matched nothing still returns a results object with
    ``found: 0``; only a rejected search nulls it out entirely.
    """
    if not isinstance(result, dict):
        return False
    root = result.get("search", result)
    if not isinstance(root, dict) or "results" not in root:
        return False
    return root["results"] is None


def _search_rejection_reason(result: dict[str, Any] | None) -> str:
    """Return Hardcover's explanation for a rejected search, if it sent one."""
    if not isinstance(result, dict):
        return ""
    root = result.get("search", result)
    if not isinstance(root, dict):
        return ""
    error = root.get("error")
    return error.strip() if isinstance(error, str) else ""


def _combine_headline_description(headline: str | None, description: str | None) -> str | None:
    """Combine headline (tagline) and description into a single description."""
    if headline and description:
        return f"{headline}\n\n{description}"
    return headline or description


def _extract_cover_url(data: dict, *keys: str) -> str | None:
    """Extract cover URL from data dict, trying multiple keys.

    Handles both string URLs and dict with 'url' key.
    """
    for key in keys:
        value = data.get(key)
        if value:
            if isinstance(value, str):
                return value
            if isinstance(value, dict):
                return value.get("url")
    return None


def _extract_publish_year(data: dict) -> int | None:
    """Extract publish year from release_year or release_date fields."""
    if data.get("release_year"):
        try:
            return int(data["release_year"])
        except ValueError, TypeError:
            pass
    if data.get("release_date"):
        try:
            return int(str(data["release_date"])[:4])
        except ValueError, TypeError:
            pass
    return None


def _parse_release_date(value: Any) -> datetime | None:
    """Parse Hardcover release dates stored as YYYY-MM-DD strings."""
    if not value:
        return None

    normalized_value = str(value).strip()
    if not normalized_value:
        return None

    try:
        return datetime.fromisoformat(normalized_value[:10])
    except ValueError:
        return None


def _normalize_series_position(value: Any) -> float | None:
    """Normalize a series position to a float for sorting and grouping."""
    if value is None:
        return None

    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _normalize_hardcover_api_key(value: object) -> str:
    """Normalize Hardcover API keys, stripping copied auth-header prefixes."""
    normalized_value = normalize_optional_text(value) or ""
    return HARDCOVER_BEARER_PREFIX_PATTERN.sub("", normalized_value.strip()).strip()


def _normalize_search_text(value: str) -> str:
    """Normalize free-text search input for matching and caching."""
    return " ".join(value.split()).strip()


def _fold_name(value: str) -> str:
    """A name for comparing what someone typed with Hardcover's: case and accents dropped."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def _unwrap_hit_document(hit: Any) -> dict[str, Any] | None:
    """Extract the document dict from a Typesense hit, or return None."""
    if not isinstance(hit, dict):
        return None
    item = hit.get("document", hit)
    return item if isinstance(item, dict) else None


def _matched_alternative_title(hit: Any, item: dict[str, Any]) -> str | None:
    """Return the alternative title a search hit matched on, unless its title matched too.

    Hardcover keeps one book per work, titled after the original, and lists its
    translations' titles in `alternative_titles`. A search for "Der Weg der Könige"
    matches only that alternative title of "The Way of Kings, Part 1"; the hit's
    `highlights` name the field and the matching entries, best first.
    """
    if not isinstance(hit, dict):
        return None
    highlights = hit.get("highlights")
    if not isinstance(highlights, list):
        return None
    fields = {h.get("field"): h for h in highlights if isinstance(h, dict)}
    if "title" in fields:
        return None
    indices = (fields.get("alternative_titles") or {}).get("indices") or []
    alternative_titles = item.get("alternative_titles")
    if not indices or not isinstance(alternative_titles, list):
        return None
    index = indices[0]
    if not isinstance(index, int) or not 0 <= index < len(alternative_titles):
        return None
    matched = alternative_titles[index]
    return matched if isinstance(matched, str) and matched.strip() else None


def _search_tokens(value: str) -> list[str]:
    """Tokenize search text for lightweight prefix matching."""
    return re.findall(r"[a-z0-9']+", value.casefold())


def _query_matches_author_name(query: str, author_name: str) -> bool:
    """Return True when the query looks like an author-name search."""
    normalized_query = _normalize_search_text(query)
    normalized_author_name = _normalize_search_text(author_name)
    if not normalized_query or not normalized_author_name:
        return False

    query_folded = normalized_query.casefold()
    author_folded = normalized_author_name.casefold()
    if query_folded in author_folded:
        return True

    query_tokens = _search_tokens(normalized_query)
    author_tokens = _search_tokens(normalized_author_name)
    if not query_tokens or not author_tokens:
        return False

    return all(
        any(author_token.startswith(query_token) for author_token in author_tokens)
        for query_token in query_tokens
    )


def _split_part_base_title(title: str) -> str | None:
    """Extract the base title from segmented part releases like ', Part 2'."""
    normalized_title = _normalize_search_text(title)
    if not normalized_title:
        return None

    match = re.match(
        r"^(?P<base>.+?)(?:,\s*|\s*[:\-–—]\s*|\s+)part[.,\s]*"
        r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)(?:\b.*)?$",
        normalized_title,
        re.IGNORECASE,
    )
    if not match:
        return None

    base_title = str(match.group("base") or "").strip()
    return base_title or None


def _normalized_work_title(title: str) -> str:
    """Normalize a title down to its work name for duplicate/edition detection."""
    normalized = _normalize_search_text(title).casefold()
    if not normalized:
        return ""
    base = normalized.split(":", 1)[0].strip()
    base = re.sub(r"\s*\([^)]*\)\s*$", "", base).strip()
    return _fold_name(base)


def _normalized_full_title(title: str) -> str:
    """Normalize a title without collapsing subtitles after a colon."""
    normalized = _normalize_search_text(title).casefold()
    if not normalized:
        return ""
    base = re.sub(r"\s*\([^)]*\)\s*$", "", normalized).strip()
    return _fold_name(base)


def _series_allows_split_parts(series_name: str) -> bool:
    """Return True for series that intentionally organize split-part releases."""
    normalized_name = _normalize_search_text(series_name).casefold()
    if not normalized_name:
        return False

    markers = (
        "dramatized adaptation",
        "graphicaudio",
        "graphic audio",
        "1-in-2",
        "book edition",
        "(3 parts)",
        "(2 parts)",
        "(4 parts)",
    )
    return any(marker in normalized_name for marker in markers)


def _extract_typesense_hits(result: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Extract hit documents + total count from Hardcover search output."""
    root = result.get("search", result) if isinstance(result, dict) else {}
    results_obj = root.get("results", {}) if isinstance(root, dict) else {}
    if isinstance(results_obj, dict):
        hits = results_obj.get("hits", [])
        found_count = results_obj.get("found", 0)
    else:
        hits = results_obj if isinstance(results_obj, list) else []
        found_count = 0
    return hits, found_count


def _build_source_url(slug: str) -> str | None:
    """Build Hardcover source URL from book slug."""
    return f"https://hardcover.app/books/{slug}" if slug else None


def _is_series_position(text: str) -> bool:
    # Common patterns: "Book One", "Book 1", "Part 2", "Volume III", etc.
    return bool(
        re.match(
            r"^(book|part|volume|vol\.?|episode)\s+([0-9]+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
            text.strip().lower(),
        )
    )


def _strip_parenthetical_suffix(title: str) -> str:
    # Drop trailing qualifiers like "(Unabridged)", "(Illustrated Edition)", etc.
    return re.sub(r"\s*\([^)]*\)\s*$", "", title).strip()


def _simplify_author_for_search(author: str) -> str | None:
    """Return a looser author string for indexer searches.

    Primary goal: reduce mismatch between metadata providers and indexers.
    Indexers store author names inconsistently ("R.A.", "R. A.", "Salvatore, R.A.")
    so initials add noise and hurt recall.

    Heuristics:
    - Strip all initials (single or compound), keeping only full names
      e.g. "R. A. Salvatore" -> "Salvatore", "George R.R. Martin" -> "George Martin"
    - Preserve suffixes like "Jr."/"Sr."/"III" as they sometimes matter
    """
    if not author:
        return None

    normalized = " ".join(author.split()).strip()
    if not normalized:
        return None

    # Handle "Last, First ..." -> "First ... Last"
    if "," in normalized:
        parts = [p.strip() for p in normalized.split(",") if p.strip()]
        if len(parts) >= HARDCOVER_MIN_AUTHOR_PARTS:
            normalized = " ".join([*parts[1:], parts[0]]).strip()

    tokens = normalized.split(" ")
    if len(tokens) < HARDCOVER_MIN_AUTHOR_PARTS:
        return None

    keep_suffixes = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v"}

    simplified: list[str] = []
    for idx, token in enumerate(tokens):
        t = token.strip()
        if not t:
            continue

        t_lower = t.lower()
        is_suffix = (idx == len(tokens) - 1) and (t_lower in keep_suffixes)
        if is_suffix:
            simplified.append(t)
            continue

        # Drop all initials: "R.", "R", "R.R.", "J.K.", etc.
        if re.match(r"^[A-Za-z]$|^([A-Za-z]\.)+[A-Za-z]?$", t):
            continue

        simplified.append(t)

    if not simplified:
        return None

    candidate = " ".join(simplified).strip()
    if candidate.lower() == normalized.lower():
        return None

    return candidate


_TITLE_COLON_SPLIT = re.compile(r"^(.+?)\s*:\s*(.+)$")


def _compute_search_title(
    title: str,
    subtitle: str | None,
    *,
    series_name: str | None = None,
) -> str | None:
    """Compute a provider-specific, *looser* title for indexer searching.

    Goal: produce a string that maximizes recall in downstream sources (Prowlarr,
    IRC bots, AudiobookBay), which AND their search terms, so being too detailed is
    counterproductive. Auto-download also matches releases against this title, so it
    must still name this book and no other.

    Hardcover stores "Title: Subtitle" with the subtitle repeated in `subtitle`, and a
    series volume as "Series: Book Title" with the book's title in `subtitle`. The two
    look the same; only the series name tells them apart. When the prefix is the series
    name the suffix is the book's title; otherwise the prefix is the title and the
    subtitle is description ("An Appetite for Wonder: The Making of a Scientist" is
    searched as "An Appetite for Wonder"). A subtitle is never taken on its own:
    "Vittorio, the Vampire" with subtitle "The Vampire" used to search for "The
    Vampire", which found every vampire novel but this one.

    Additional heuristics:
    - Drop trailing parenthetical qualifiers ("(Unabridged)").
    - Drop an alternate title ("The Hobbit, or There and Back Again" is searched and
      matched as "The Hobbit"; the full title stays on the book for display).
    """
    if not title:
        return None

    original_title = " ".join(title.split()).strip()

    normalized_title = strip_alternate_title(_strip_parenthetical_suffix(original_title))

    normalized_subtitle = " ".join(subtitle.split()).strip() if subtitle else ""
    normalized_subtitle = (
        _strip_parenthetical_suffix(normalized_subtitle) if normalized_subtitle else ""
    )

    if normalized_subtitle and normalized_subtitle.lower() == normalized_title.lower():
        normalized_subtitle = ""

    series_normalized = " ".join(series_name.split()).strip() if series_name else ""

    match = _TITLE_COLON_SPLIT.match(normalized_title)
    if match:
        prefix = match.group(1).strip()
        suffix = _strip_parenthetical_suffix(match.group(2).strip())
        prefix_is_series = bool(series_normalized) and prefix.lower() == series_normalized.lower()
        subtitle_is_suffix = bool(normalized_subtitle) and (
            normalized_subtitle.lower() == suffix.lower()
            or normalized_subtitle.lower() in suffix.lower()
        )
        if prefix_is_series or subtitle_is_suffix:
            # "Series: Book 1" names nothing to search for on either side of the colon.
            if _is_series_position(suffix):
                return None
            if prefix_is_series:
                # "Series: A Novel" names no book either.
                return None if is_genre_descriptor(suffix) else suffix
            # "Title: A Novel" only describes the book, so the prefix is the title.
            # Returning None here would search the full title, ": A Novel" and all.
            return prefix

    # Last resort: return a cleaned version of the title if we removed noise.
    if normalized_title and normalized_title.lower() != original_title.lower():
        return normalized_title

    return None


def _featured_series_fields(
    featured_series: Any,
) -> tuple[str | None, str | None, Any, int | None]:
    """The ``(id, name, position, book count)`` of a book's featured series.

    A book record carries it as ``featured_book_series`` and a search hit as
    ``featured_series``; both hold the position and a nested ``series``.
    """
    if not isinstance(featured_series, dict):
        return None, None, None, None

    series_id = None
    series_name = None
    series_count = None
    series_data = featured_series.get("series")
    if isinstance(series_data, dict):
        if series_data.get("id") is not None:
            series_id = str(series_data.get("id"))
        series_name = series_data.get("name")
        series_count = series_data.get("primary_books_count")
    return series_id, series_name, featured_series.get("position"), series_count


@register_provider_kwargs("hardcover")
def _hardcover_kwargs(user_id: int | None = None) -> dict[str, Any]:
    """Provide Hardcover-specific constructor kwargs."""
    # Sync runs on the sync token alone, so lookups it triggers must be able to as well.
    # A blank or whitespace-only setting is no token.
    api_key = (
        normalize_optional_text(app_config.get("HARDCOVER_API_KEY", ""))
        or normalize_optional_text(app_config.get("HARDCOVER_SYNC_TOKEN", ""))
        or ""
    )
    if not api_key and user_id is not None:
        own_token = normalize_optional_text(
            app_config.get_user_override("HARDCOVER_SYNC_TOKEN", user_id=user_id)
        )
        if own_token:
            return {"api_key": own_token, "own_account": True}
    return {"api_key": api_key}


@register_provider("hardcover")
class HardcoverProvider(MetadataProvider):
    """Hardcover.app metadata provider using GraphQL API."""

    name = "hardcover"
    display_name = "Hardcover"
    requires_auth = True
    supported_sorts: ClassVar[tuple[SortOrder, ...]] = (
        SortOrder.RELEVANCE,
        SortOrder.POPULARITY,
        SortOrder.RATING,
        SortOrder.NEWEST,
        SortOrder.OLDEST,
        SortOrder.SERIES_ORDER,
    )
    capabilities: ClassVar[tuple[MetadataCapability, ...]] = (
        MetadataCapability(
            key="view_series",
            field_key="series",
            sort=SortOrder.SERIES_ORDER,
        ),
    )
    account_search_fields: ClassVar[frozenset[str]] = frozenset({"hardcover_list"})
    hidden_search_fields: ClassVar[frozenset[str]] = frozenset({"genre"})
    search_fields: ClassVar[tuple[SearchField, ...]] = (
        TextSearchField(
            key="author",
            label="Author",
            placeholder="Search author...",
            description="Search by author name",
            suggestions_endpoint="/api/metadata/field-options?provider=hardcover&field=author",
        ),
        TextSearchField(
            key="title",
            label="Title",
            placeholder="Search title...",
            description="Search by book title",
        ),
        TextSearchField(
            key="series",
            label="Series",
            placeholder="Search series...",
            description="Search by series name",
            suggestions_endpoint="/api/metadata/field-options?provider=hardcover&field=series",
        ),
        DynamicSelectSearchField(
            key="hardcover_list",
            label="List",
            options_endpoint="/api/metadata/field-options?provider=hardcover&field=hardcover_list",
            placeholder="Browse a list...",
            description="Browse books from a Hardcover list",
        ),
    )

    def __init__(self, api_key: str | None = None, *, own_account: bool = False) -> None:
        """Initialize provider with optional API key (falls back to config).

        ``own_account`` marks a key that belongs to one user rather than to the instance. The
        account the instance is connected to is remembered in the settings; a user's own is
        looked up from Hardcover and kept in memory, so the two are never mixed up.
        """
        raw_key = api_key or app_config.get("HARDCOVER_API_KEY", "")
        self.api_key = _normalize_hardcover_api_key(raw_key)
        self._own_account = own_account
        self.session = NetworkSession()
        self.session.mount(HARDCOVER_API_URL, HTTPAdapter(max_retries=HARDCOVER_CONNECT_RETRY))
        if self.api_key:
            self.session.headers.update(
                {
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                }
            )

    def is_available(self) -> bool:
        """Check if provider is configured with an API key."""
        return bool(self.api_key)

    def _build_search_params(
        self, default_query: str, author: str, title: str, series: str
    ) -> tuple[str, str | None, str | None]:
        """Build search query, fields, and weights based on provided values.

        Returns (query, fields, weights) tuple. Fields/weights are None for general search.
        A narrowed search still sends all of BOOK_SEARCH_FIELDS -- Hardcover rejects a
        shorter list outright -- and leans on the weights to rank the wanted field first.
        """
        if author and not title and not series:
            return author, None, None
        if title and not author and not series:
            return title, BOOK_SEARCH_FIELDS, BOOK_TITLE_WEIGHTS
        if author and title and not series:
            return f"{title} {author}", BOOK_SEARCH_FIELDS, BOOK_TITLE_AUTHOR_WEIGHTS
        return default_query, None, None

    def is_account_query(self, query: str) -> bool:
        """Whether a free-text query is a pasted list URL, which a private list needs an account for."""
        return self._detect_list_url(query) is not None

    def _detect_list_url(self, query: str) -> tuple[str | None, str] | None:
        """Detect and extract optional owner username + list slug from a URL string."""
        candidate = query.strip()
        if not candidate:
            return None

        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"}:
            return None

        hostname = (parsed.hostname or "").lower()
        if hostname not in {"hardcover.app", "www.hardcover.app"}:
            return None

        match = HARDCOVER_LIST_URL_PATTERN.match(parsed.path or "")
        if not match:
            return None

        owner_username = match.group(1).strip() if match.group(1) else None
        slug = match.group(2).strip()
        if not slug:
            return None

        return owner_username, slug

    def _list_cache_scope(self) -> str | None:
        """Who a cached list answer was fetched for: the instance, or one user's own account.

        A list can be private to its owner, so an answer fetched with one user's token must
        not be served to another. None means the account could not be identified, and the
        answer is then not cached at all.
        """
        if not self._own_account:
            return "instance"
        identity = self._own_account_identity()
        return f"own:{identity[0]}" if identity else None

    def _fetch_list_books_by_id(self, list_id: int, page: int, limit: int) -> SearchResult:
        """Fetch list books by unique Hardcover list ID, cached per account."""
        scope = self._list_cache_scope()
        if scope is None:
            return self._load_list_books_by_id(list_id, page, limit)
        return self._fetch_list_books_by_id_cached(scope, list_id, page, limit)

    @cacheable(ttl_key="METADATA_CACHE_SEARCH_TTL", ttl_default=300, key_prefix="hardcover:list:id")
    def _fetch_list_books_by_id_cached(
        self, _cache_scope: str, list_id: int, page: int, limit: int
    ) -> SearchResult:
        """The cached form of :meth:`_load_list_books_by_id`, keyed by account."""
        return self._load_list_books_by_id(list_id, page, limit)

    def _load_list_books_by_id(self, list_id: int, page: int, limit: int) -> SearchResult:
        """Fetch list books by unique Hardcover list ID."""
        if not self.api_key:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        offset = (page - 1) * limit

        result = self._execute_query(
            LIST_BOOKS_BY_ID_QUERY,
            {
                "id": list_id,
                "limit": limit,
                "offset": offset,
            },
        )
        if not result:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        lists = result.get("lists", [])
        if not lists:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        list_data = lists[0] if isinstance(lists[0], dict) else {}
        list_books = list_data.get("list_books", []) if isinstance(list_data, dict) else []
        books_count_raw = list_data.get("books_count", 0) if isinstance(list_data, dict) else 0

        # Build source URL and title from list metadata
        source_url = None
        source_title = str(list_data.get("name") or "").strip() or None
        list_slug = str(list_data.get("slug") or "").strip()
        user_data = list_data.get("user", {})
        owner_username = (
            str(user_data.get("username") or "").strip() if isinstance(user_data, dict) else ""
        )
        if list_slug and owner_username:
            source_url = f"https://hardcover.app/@{owner_username}/lists/{list_slug}"

        try:
            books_count = int(books_count_raw)
        except TypeError, ValueError:
            books_count = 0

        books: list[BookMetadata] = []
        for item in list_books:
            if not isinstance(item, dict):
                continue
            book_data = item.get("book", {})
            if not isinstance(book_data, dict) or not book_data:
                continue
            try:
                parsed_book = self._parse_book(book_data)
                if parsed_book:
                    books.append(parsed_book)
            except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                logger.debug("Failed to parse Hardcover list book for list_id=%s: %s", list_id, exc)

        has_more = offset + len(list_books) < books_count
        return SearchResult(
            books=books,
            page=page,
            total_found=books_count,
            has_more=has_more,
            source_url=source_url,
            source_title=source_title,
        )

    def _fetch_list_books(
        self, slug: str, owner_username: str | None, page: int, limit: int
    ) -> SearchResult:
        """Fetch list books by slug, optionally disambiguating by owner, cached per account."""
        scope = self._list_cache_scope()
        if scope is None:
            return self._load_list_books(slug, owner_username, page, limit)
        return self._fetch_list_books_cached(scope, slug, owner_username, page, limit)

    @cacheable(
        ttl_key="METADATA_CACHE_SEARCH_TTL", ttl_default=300, key_prefix="hardcover:list:slug"
    )
    def _fetch_list_books_cached(
        self, _cache_scope: str, slug: str, owner_username: str | None, page: int, limit: int
    ) -> SearchResult:
        """The cached form of :meth:`_load_list_books`, keyed by account."""
        return self._load_list_books(slug, owner_username, page, limit)

    def _load_list_books(
        self, slug: str, owner_username: str | None, page: int, limit: int
    ) -> SearchResult:
        """Fetch list books by slug, optionally disambiguating by owner username."""
        if not self.api_key:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        lookup = self._execute_query(LIST_LOOKUP_QUERY, {"slug": slug})
        if not lookup:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        lists = lookup.get("lists", [])
        if not isinstance(lists, list) or not lists:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        selected: dict[str, Any] | None = None
        normalized_owner = owner_username.lower() if owner_username else None
        if normalized_owner:
            for item in lists:
                if not isinstance(item, dict):
                    continue
                owner_data = item.get("user", {})
                if not isinstance(owner_data, dict):
                    continue
                candidate_owner = str(owner_data.get("username") or "").strip().lower()
                if candidate_owner == normalized_owner:
                    selected = item
                    break

        if selected is None:
            first_item = lists[0]
            selected = first_item if isinstance(first_item, dict) else None

        if not selected:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        list_id = coerce_int(selected.get("id"), 0)
        if list_id < 1:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        return self._fetch_list_books_by_id(list_id, page, limit)

    def _own_account_identity(self) -> tuple[str, str | None] | None:
        """(user id, username) of a user's own Hardcover account, from memory or a me query."""
        known = _OWN_ACCOUNT_IDENTITIES.get(self.api_key)
        if known is not None:
            return known
        result = self._execute_query("query { me { id, username } }", {})
        me_data = result.get("me", {}) if result else {}
        if isinstance(me_data, list) and me_data:
            me_data = me_data[0]
        if not isinstance(me_data, dict) or me_data.get("id") is None:
            return None
        username = str(me_data.get("username") or "").strip() or None
        identity = (str(me_data["id"]), username)
        _OWN_ACCOUNT_IDENTITIES[self.api_key] = identity
        return identity

    def _resolve_current_user_id(self) -> str | None:
        """Resolve current Hardcover user id from saved settings or API me query."""
        if self._own_account:
            identity = self._own_account_identity()
            return identity[0] if identity else None
        connected_user_id = _get_connected_user_id()
        if connected_user_id:
            return connected_user_id

        result = self._execute_query("query { me { id, username } }", {})
        if not result:
            return None

        me_data = result.get("me", {})
        if isinstance(me_data, list) and me_data:
            me_data = me_data[0]
        if not isinstance(me_data, dict):
            return None

        user_id_raw = me_data.get("id")
        if user_id_raw is None:
            return None

        user_id = str(user_id_raw)
        username_raw = me_data.get("username")
        username = str(username_raw).strip() if username_raw else _get_connected_username()
        _save_connected_user(user_id, username)
        return user_id

    def get_user_lists(self) -> list[dict[str, str]]:
        """Get authenticated user's own and followed Hardcover lists."""
        if not self.api_key:
            return []

        connected_user_id = self._resolve_current_user_id()
        if not connected_user_id:
            return self._fetch_user_lists()

        return self._get_user_lists_cached(connected_user_id)

    @cacheable(
        ttl_key="METADATA_CACHE_SEARCH_TTL",
        ttl_default=300,
        key_prefix="hardcover:genre:rating-block",
    )
    def _fetch_genre_rating_block_cached(
        self,
        tag_id: int,
        min_count: int,
        limit: int,
        start_page: int,
        end_page: int,
        exclude_compilations: bool,
        exclude_unreleased: bool,
    ) -> tuple[list[dict[str, Any]], int]:
        """Fetch one complete genre block from both rating and popularity orders."""
        where_clause, year_decl = _hardcover_genre_where(exclude_compilations, exclude_unreleased)
        current_year = datetime.now(UTC).year
        rows: list[dict[str, Any]] = []
        total_found = 0
        rating_query = (
            HARDCOVER_GENRE_BOOKS_QUERY.replace(
                "__ORDER_BY__", _hardcover_genre_order_by(SortOrder.RATING.value)
            )
            .replace("__YEAR_DECL__", year_decl)
            .replace("__WHERE__", where_clause)
        )
        popularity_query = (
            HARDCOVER_GENRE_BOOKS_QUERY.replace(
                "__ORDER_BY__", _hardcover_genre_order_by(SortOrder.POPULARITY.value)
            )
            .replace("__YEAR_DECL__", year_decl)
            .replace("__WHERE__", where_clause)
        )
        pages = range(start_page, end_page + 1)

        def base_variables(page_number: int) -> dict[str, object]:
            variables: dict[str, object] = {
                "tag_id": tag_id,
                "min_count": min_count,
                "limit": limit,
                "offset": (page_number - 1) * limit,
            }
            if exclude_unreleased:
                variables["current_year"] = current_year
            return variables

        jobs = [
            (
                f"genre rating pool page {page_number}",
                rating_query,
                base_variables(page_number),
                False,
            )
            for page_number in pages
        ] + [
            (
                f"genre popularity pool page {page_number}",
                popularity_query,
                base_variables(page_number),
                False,
            )
            for page_number in pages
        ]
        for result in self._execute_query_jobs(jobs):
            if not isinstance(result, dict):
                raise RuntimeError("Hardcover genre rating pool returned an invalid response")  # noqa: TRY004
            block_rows = result.get("books") or []
            if isinstance(block_rows, list):
                rows.extend(row for row in block_rows if isinstance(row, dict))
            aggregate = result.get("books_aggregate") or {}
            aggregate_body = aggregate.get("aggregate") if isinstance(aggregate, dict) else {}
            block_total = coerce_int(
                aggregate_body.get("count") if isinstance(aggregate_body, dict) else 0,
                0,
            )
            if block_total:
                total_found = block_total
        return rows, total_found

    def _fetch_genre_books_by_weighted_rating(
        self,
        genre_slug: str,
        page: int,
        limit: int,
        exclude_compilations: bool,
        exclude_unreleased: bool,
    ) -> SearchResult:
        genre = _resolve_hardcover_genre(genre_slug)
        if not self.api_key or not genre:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)
        _slug, _label, tag_id, min_count = genre
        page_size = max(1, min(limit, 100))
        safe_page = max(1, page)
        needed = safe_page * page_size
        current_year = datetime.now(UTC).year
        eligible_rows: list[dict[str, Any]] = []
        seen_book_ids: set[int] = set()
        total_found = 0
        total_pages = 0
        block_index = 0
        end_page = 0
        while len(eligible_rows) < needed:
            start_page = block_index * HARDCOVER_RATING_POOL_PAGES + 1
            if total_pages and start_page > total_pages:
                break
            end_page = start_page + HARDCOVER_RATING_POOL_PAGES - 1
            block_rows, block_total = self._fetch_genre_rating_block_cached(
                tag_id,
                min_count,
                page_size,
                start_page,
                end_page,
                exclude_compilations,
                exclude_unreleased,
            )
            if block_total:
                total_found = block_total
                total_pages = max(1, math.ceil(total_found / page_size))
            block_seen_ids: set[int] = set()
            block_books: list[dict[str, Any]] = []
            for row in block_rows:
                if exclude_compilations and row.get("compilation"):
                    continue
                if exclude_unreleased and coerce_int(row.get("release_year"), 0) > current_year:
                    continue
                book_id = coerce_int(row.get("id"), 0)
                if book_id > 0:
                    if book_id in seen_book_ids or book_id in block_seen_ids:
                        continue
                    block_seen_ids.add(book_id)
                block_books.append(row)
            block_books.sort(key=_weighted_book_data_key, reverse=True)
            eligible_rows.extend(block_books)
            seen_book_ids.update(block_seen_ids)
            if not block_rows:
                break
            if total_pages and end_page >= total_pages:
                break
            block_index += 1

        page_start = (safe_page - 1) * page_size
        selected = eligible_rows[page_start : page_start + page_size]
        books: list[BookMetadata] = []
        for row in selected:
            try:
                book = self._parse_book(row)
            except AttributeError, IndexError, KeyError, TypeError, ValueError:
                logger.debug("Skipping unparseable genre book row", exc_info=True)
                continue
            if book and book.title:
                books.append(book)
        more_upstream = bool(total_pages and end_page < total_pages)
        has_more = more_upstream or page_start + len(selected) < len(eligible_rows)
        return SearchResult(
            books=books,
            page=safe_page,
            total_found=total_found,
            has_more=has_more,
        )

    @cacheable(ttl_key="METADATA_CACHE_SEARCH_TTL", ttl_default=300, key_prefix="hardcover:genre")
    def _fetch_genre_books(
        self,
        genre_slug: str,
        page: int,
        limit: int,
        sort_value: str,
        exclude_compilations: bool,
        exclude_unreleased: bool,
    ) -> SearchResult:
        """Browse Hardcover books carrying a curated Genre tag."""
        if sort_value == SortOrder.RATING.value:
            return self._fetch_genre_books_by_weighted_rating(
                genre_slug, page, limit, exclude_compilations, exclude_unreleased
            )
        genre = _resolve_hardcover_genre(genre_slug)
        if not self.api_key or not genre:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        _slug, _label, tag_id, min_count = genre
        safe_limit = max(1, min(limit, 100))
        safe_page = max(1, page)
        offset = (safe_page - 1) * safe_limit
        where_clause, year_decl = _hardcover_genre_where(exclude_compilations, exclude_unreleased)
        current_year = datetime.now(UTC).year
        query = (
            HARDCOVER_GENRE_BOOKS_QUERY.replace(
                "__ORDER_BY__", _hardcover_genre_order_by(sort_value)
            )
            .replace("__YEAR_DECL__", year_decl)
            .replace("__WHERE__", where_clause)
        )
        variables: dict[str, object] = {
            "tag_id": tag_id,
            "min_count": min_count,
            "limit": safe_limit,
            "offset": offset,
        }
        if exclude_unreleased:
            variables["current_year"] = current_year
        result = self._execute_query(query, variables)
        if result is None:
            raise RuntimeError("Hardcover genre query failed")
        if not isinstance(result, dict):
            raise RuntimeError("Hardcover genre query returned an invalid response")  # noqa: TRY004

        rows = result.get("books") or []
        if not isinstance(rows, list):
            rows = []
        aggregate = result.get("books_aggregate") or {}
        aggregate_body = aggregate.get("aggregate") if isinstance(aggregate, dict) else {}
        total_found = coerce_int(
            aggregate_body.get("count") if isinstance(aggregate_body, dict) else 0, 0
        )
        if total_found <= 0:
            total_found = len(rows)

        books: list[BookMetadata] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if exclude_compilations and row.get("compilation"):
                continue
            if exclude_unreleased:
                release_year = coerce_int(row.get("release_year"), 0)
                if release_year > current_year:
                    continue
            try:
                book = self._parse_book(row)
            except AttributeError, IndexError, KeyError, TypeError, ValueError:
                logger.debug("Skipping unparseable genre book row", exc_info=True)
                continue
            if book and book.title:
                books.append(book)

        has_more = offset + len(rows) < total_found
        return SearchResult(books=books, page=safe_page, total_found=total_found, has_more=has_more)

    def get_search_field_options(
        self,
        field_key: str,
        query: str | None = None,
    ) -> list[dict[str, str]]:
        """Provide dynamic options for Hardcover-specific advanced fields."""
        if field_key == "author":
            return self._search_author_options(query or "")
        if field_key == "title":
            return self._search_title_options(query or "")
        if field_key == "series":
            return self._search_series_options(query or "")
        if field_key == "hardcover_list":
            return self.get_user_lists()
        if field_key == "genre":
            return [
                {"value": slug, "label": label}
                for slug, label, _tag_id, _min in HARDCOVER_GENRE_BROWSE
            ]
        return []

    def _search_field_hits(
        self,
        *,
        query: str,
        query_type: str,
        limit: int,
        sort: str | None,
        fields: str | None,
        weights: str | None,
    ) -> list[dict[str, Any]]:
        """Run a Hardcover search request for field-level typeahead options."""
        normalized_query = _normalize_search_text(query)
        if not self.api_key or len(normalized_query) < HARDCOVER_MIN_TYPEAHEAD_QUERY_LENGTH:
            return []

        result = self._execute_search_query(
            SEARCH_FIELD_OPTIONS_QUERY,
            {
                "query": normalized_query,
                "queryType": query_type,
                "limit": limit,
                "page": 1,
                "sort": sort,
                "fields": fields,
                "weights": weights,
            },
        )
        if not result:
            return []

        hits, _found_count = _extract_typesense_hits(result)
        return hits

    def _resolve_author_search_value(self, author_value: str) -> int | None:
        """Resolve a typed author field value to a canonical Hardcover author id."""
        normalized_value = _normalize_search_text(author_value)
        if not normalized_value:
            return None
        options = self._search_author_options(normalized_value)
        if not options:
            return None
        normalized_lookup = _fold_name(normalized_value)
        exact = [option for option in options if _fold_name(option["label"]) == normalized_lookup]
        chosen = (
            exact[0]
            if exact
            else next(
                (
                    option
                    for option in options
                    if _query_matches_author_name(normalized_value, option["label"])
                ),
                None,
            )
        )
        if chosen is None:
            return None
        try:
            return self._parse_prefixed_int(chosen["value"], "author id")
        except ValueError:
            return None

    def _search_series_by_matching_author(self, query: str) -> list[dict[str, Any]]:
        """Return direct series rows when the query clearly matches an author."""
        author_hits = self._search_field_hits(
            query=query,
            query_type="Author",
            limit=2,
            sort=AUTHOR_SUGGESTION_SORT,
            fields=AUTHOR_SUGGESTION_FIELDS,
            weights=AUTHOR_SUGGESTION_WEIGHTS,
        )

        author_ids: list[int] = []
        for hit in author_hits:
            item = _unwrap_hit_document(hit)
            if item is None:
                continue

            author_name = str(item.get("name") or "").strip()
            if not _query_matches_author_name(query, author_name):
                continue

            author_id = coerce_int(item.get("id"), 0)
            if author_id < 1:
                continue

            if author_id not in author_ids:
                author_ids.append(author_id)

        if not author_ids:
            return []

        result = self._execute_query(
            SERIES_BY_AUTHOR_IDS_QUERY,
            {
                "authorIds": author_ids,
                "limit": 7,
            },
        )
        if not result:
            return []

        series_rows = result.get("series", [])
        return [row for row in series_rows if isinstance(row, dict)]

    @cacheable(ttl=120, key_prefix="hardcover:author:options")
    def _search_author_options(self, query: str) -> list[dict[str, str]]:
        """Return typeahead options for Hardcover author search."""
        hits = self._search_field_hits(
            query=query,
            query_type="Author",
            limit=7,
            sort=AUTHOR_SUGGESTION_SORT,
            fields=AUTHOR_SUGGESTION_FIELDS,
            weights=AUTHOR_SUGGESTION_WEIGHTS,
        )
        options: list[dict[str, str]] = []
        seen_labels: set[str] = set()

        for hit in hits:
            item = _unwrap_hit_document(hit)
            if item is None:
                continue

            author_id = coerce_int(item.get("id"), 0)
            label = str(item.get("name") or "").strip()
            normalized_label = label.casefold()
            if author_id < 1 or not label or normalized_label in seen_labels:
                continue

            seen_labels.add(normalized_label)
            options.append({"value": f"id:{author_id}", "label": label})

        return options

    @cacheable(ttl=120, key_prefix="hardcover:title:options")
    def _search_title_options(self, query: str) -> list[dict[str, str]]:
        """Return typeahead options for Hardcover title search."""
        hits = self._search_field_hits(
            query=query,
            query_type="Book",
            limit=7,
            sort=TITLE_SUGGESTION_SORT,
            fields=TITLE_SUGGESTION_FIELDS,
            weights=TITLE_SUGGESTION_WEIGHTS,
        )

        exclude_compilations = coerce_bool(
            app_config.get("HARDCOVER_EXCLUDE_COMPILATIONS", False),
            default=False,
        )
        exclude_unreleased = coerce_bool(
            app_config.get("HARDCOVER_EXCLUDE_UNRELEASED", False),
            default=False,
        )
        current_year = datetime.now(UTC).year

        options: list[dict[str, str]] = []
        seen_labels: set[str] = set()

        for hit in hits:
            item = _unwrap_hit_document(hit)
            if item is None:
                continue

            if exclude_compilations and item.get("compilation"):
                continue

            if exclude_unreleased:
                release_year = item.get("release_year")
                try:
                    if release_year is not None and int(release_year) > current_year:
                        continue
                except TypeError, ValueError:
                    pass

            label = str(item.get("title") or "").strip()
            normalized_label = label.casefold()
            if not label or normalized_label in seen_labels:
                continue

            seen_labels.add(normalized_label)
            options.append({"value": label, "label": label})

        return options

    @staticmethod
    def _series_option_author_name(item: dict[str, Any]) -> str:
        author_name = item.get("author_name")
        if author_name:
            return str(author_name).strip()
        author_data = item.get("author")
        if isinstance(author_data, dict):
            return str(author_data.get("name") or "").strip()
        return ""

    def _format_series_option_description(self, item: dict[str, Any]) -> str | None:
        """Build a short description for a series suggestion option."""
        author_name = self._series_option_author_name(item)

        parts: list[str] = []
        if author_name:
            parts.append(f"by {author_name}")

        books_count = item.get("primary_books_count")
        if books_count is None:
            books_count = item.get("books_count")

        try:
            if books_count is not None:
                books_count_int = int(books_count)
                parts.append(f"{books_count_int} book{'s' if books_count_int != 1 else ''}")
        except TypeError, ValueError:
            pass

        return " • ".join(parts) if parts else None

    @cacheable(ttl=120, key_prefix="hardcover:series:options:v2")
    def _search_series_options(self, query: str) -> list[dict[str, str]]:
        """Return typeahead options for Hardcover series search."""
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as executor:
            author_future = executor.submit(self._search_series_by_matching_author, query)
            series_future = executor.submit(
                self._search_field_hits,
                query=query,
                query_type="Series",
                limit=7,
                sort=SERIES_SEARCH_SORT,
                fields=SERIES_SEARCH_FIELDS,
                weights=SERIES_SEARCH_WEIGHTS,
            )

        author_series = author_future.result()
        hits = series_future.result()

        series_items: list[dict[str, Any]] = []
        series_items.extend(author_series)
        series_items.extend(doc for hit in hits if (doc := _unwrap_hit_document(hit)) is not None)

        options: list[dict[str, str]] = []
        seen_values: set[str] = set()
        option_indexes: dict[str, int] = {}
        option_scores: dict[str, tuple[int, int]] = {}

        for item in series_items:
            series_id = item.get("id")
            name = str(item.get("name") or "").strip()
            if series_id is None or not name:
                continue

            value = f"id:{series_id}"
            if value in seen_values:
                continue
            seen_values.add(value)

            option: dict[str, str] = {
                "value": value,
                "label": name,
            }
            description = self._format_series_option_description(item)
            if description:
                option["description"] = description

            # Collapse edition/duplicate listings such as "(1-in-2)",
            # "(12-Book Edition)" and ", #3" into the canonical series row.
            base_name = _SERIES_EDITION_VARIANT_RE.sub("", name).strip() or name
            is_variant = base_name != name
            group_key = _fold_name(base_name)
            primary_count = coerce_int(item.get("primary_books_count"), 0)
            score = (0 if is_variant else 1, primary_count)
            existing_index = option_indexes.get(group_key)
            if existing_index is not None:
                if score > option_scores.get(group_key, (-1, -1)):
                    options[existing_index] = option
                    option_scores[group_key] = score
                continue
            option_indexes[group_key] = len(options)
            option_scores[group_key] = score
            options.append(option)
            if len(options) >= HARDCOVER_MAX_SERIES_OPTIONS:
                break

        return options

    def _resolve_series_search_value(self, series_value: str) -> dict[str, Any] | None:
        """Resolve a series field value to a canonical Hardcover series."""
        normalized_value = _normalize_search_text(series_value)
        if not normalized_value:
            return None

        if normalized_value.startswith(HARDCOVER_LIST_ID_PREFIX):
            try:
                return {"id": self._parse_prefixed_int(normalized_value, "series id")}
            except ValueError:
                logger.debug("Invalid Hardcover series id field value: %s", normalized_value)
                return None

        result = self._execute_search_query(
            SEARCH_FIELD_OPTIONS_QUERY,
            {
                "query": normalized_value,
                "queryType": "Series",
                "limit": 10,
                "page": 1,
                "sort": SERIES_SEARCH_SORT,
                "fields": SERIES_SEARCH_FIELDS,
                "weights": SERIES_SEARCH_WEIGHTS,
            },
        )
        if not result:
            return None

        hits, _found_count = _extract_typesense_hits(result)
        if not hits:
            return None

        normalized_lookup = _fold_name(normalized_value)
        candidates: list[dict[str, Any]] = []
        for hit in hits:
            item = _unwrap_hit_document(hit)
            if item is None:
                continue
            series_id = coerce_int(item.get("id"), 0)
            if series_id < 1:
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            candidates.append(
                {
                    "id": series_id,
                    "name": name,
                    "readers": coerce_int(item.get("readers_count"), 0),
                    "books": coerce_int(item.get("books_count"), 0),
                }
            )

        if not candidates:
            return None

        # Hardcover often lists one series several times (accented and plain spellings, copies
        # credited to another author), so the name alone does not name one series: of those
        # that match, the most read wins, and Hardcover's own order breaks a tie.
        exact_matches = [
            candidate
            for candidate in candidates
            if _fold_name(candidate["name"]) == normalized_lookup
        ]
        chosen = (
            max(exact_matches, key=lambda candidate: (candidate["readers"], candidate["books"]))
            if exact_matches
            else candidates[0]
        )
        return {"id": chosen["id"], "name": chosen["name"]}

    @cacheable(
        ttl_key="METADATA_CACHE_SEARCH_TTL", ttl_default=300, key_prefix="hardcover:series:rows:v9"
    )
    def _fetch_series_ordered_rows(
        self,
        series_id: int,
        *,
        exclude_compilations: bool,
        exclude_unreleased: bool,
    ) -> dict[str, Any]:
        """Fetch and process all books for a series (cached independently of page)."""
        empty: dict[str, Any] = {"rows": [], "series_name": "", "total": 0}
        if not self.api_key:
            return empty

        result = self._execute_query(
            SERIES_BOOKS_BY_ID_QUERY,
            {"seriesId": series_id},
        )
        if not result:
            return empty

        series_items = result.get("series", [])
        if not isinstance(series_items, list) or not series_items:
            return empty

        series_data = series_items[0] if isinstance(series_items[0], dict) else {}
        series_name = (
            str(series_data.get("name") or "").strip() if isinstance(series_data, dict) else ""
        )
        allow_split_parts = _series_allows_split_parts(series_name)
        today = datetime.now(UTC).date()

        book_series_rows = (
            series_data.get("book_series", []) if isinstance(series_data, dict) else []
        )
        rows_by_position: dict[float, dict[str, Any]] = {}
        unpositioned_rows: list[dict[str, Any]] = []
        edition_candidates: list[dict[str, Any]] = []
        filtered_numbered_positions: set[float] = set()
        for row in book_series_rows:
            if not isinstance(row, dict):
                continue
            book_data = row.get("book", {})
            if not isinstance(book_data, dict) or not book_data:
                continue
            position = _normalize_series_position(row.get("position"))
            is_numbered_position = (
                position is not None and position >= 1 and float(position).is_integer()
            )
            if exclude_compilations and book_data.get("compilation") and not is_numbered_position:
                # Hardcover occasionally marks a real numbered primary volume as a
                # compilation (for example The Two Towers as #2). Keep numbered
                # candidates so the per-position sort can still choose the volume,
                # but still drop compilations from extras and editions below.
                continue

            release_date = _parse_release_date(book_data.get("release_date"))
            if exclude_unreleased and (release_date is None or release_date.date() > today):
                if position is not None and position >= 1 and float(position).is_integer():
                    filtered_numbered_positions.add(position)
                continue

            sort_key = (
                1 if release_date and release_date.date() <= today else 0,
                0 if book_data.get("compilation") else 1,
                coerce_int(book_data.get("users_count"), 0),
                coerce_int(book_data.get("ratings_count"), 0),
                coerce_int(book_data.get("editions_count"), 0),
                -coerce_int(book_data.get("id"), 0),
            )
            title = str(book_data.get("title") or "")
            if not allow_split_parts:
                is_split_part = _split_part_base_title(title) is not None
                is_edition_position = False
                if position is not None and position >= 1 and not float(position).is_integer():
                    fraction = float(position) - int(float(position))
                    is_edition_position = abs(fraction - 0.5) > 1e-6
                if is_split_part or is_edition_position or position is None:
                    edition_candidates.append(
                        {"row": row, "position": position, "sort_key": sort_key}
                    )
                    continue

            if position is None:
                unpositioned_rows.append({"row": row, "position": None, "sort_key": sort_key})
                continue
            existing_row = rows_by_position.get(position)
            if existing_row is None:
                rows_by_position[position] = {"row": row, "sort_key": sort_key}
                continue
            if sort_key > existing_row["sort_key"]:
                rows_by_position[position] = {"row": row, "sort_key": sort_key}
                loser = existing_row
            else:
                loser = {"row": row, "sort_key": sort_key}
            edition_candidates.append(
                {"row": loser["row"], "position": position, "sort_key": loser["sort_key"]}
            )

        ordered_entries = sorted(rows_by_position.items(), key=lambda item: item[0])
        ordered_rows = [entry["row"] for _position, entry in ordered_entries]

        primary_count = coerce_int(series_data.get("primary_books_count"), 0)
        chosen_positions: set[float] = set()
        if primary_count > 0:
            # Hardcover lists editions, translations, split parts and companion works
            # alongside the numbered books. Prefer the numbered entries up to
            # primary_books_count; only fall back to fractional entries when the numbered
            # rows do not fill the primary count (some series include a primary novella).
            for position, _entry in ordered_entries:
                if len(chosen_positions) >= primary_count:
                    break
                if position >= 1 and float(position).is_integer():
                    chosen_positions.add(position)
            if (
                len(chosen_positions) < primary_count
                and len(chosen_positions) + len(filtered_numbered_positions) < primary_count
            ):
                for position, _entry in ordered_entries:
                    if len(chosen_positions) >= primary_count:
                        break
                    chosen_positions.add(position)
            ordered_rows = [
                entry["row"] for position, entry in ordered_entries if position in chosen_positions
            ]
        else:
            # No usable primary count: preserve the legacy behavior of treating every
            # positioned row as primary, without duplicating them into extras/editions.
            chosen_positions = set(rows_by_position.keys())

        primary_work_titles = {
            _normalized_full_title(str((row.get("book") or {}).get("title") or ""))
            for row in ordered_rows
            if isinstance(row, dict)
        }
        primary_work_titles.discard("")
        extra_candidates: list[dict[str, Any]] = []
        for position, entry in ordered_entries:
            if position in chosen_positions:
                continue
            extra_candidates.append(
                {"row": entry["row"], "position": position, "sort_key": entry["sort_key"]}
            )
        if allow_split_parts:
            extra_candidates.extend(unpositioned_rows)

        extras_by_title: dict[str, dict[str, Any]] = {}
        for candidate in extra_candidates:
            row = candidate["row"]
            book_data = row.get("book", {}) if isinstance(row, dict) else {}
            if exclude_compilations and book_data.get("compilation"):
                continue
            title = str(book_data.get("title") or "")
            full_title = _normalized_full_title(title)
            is_primary_variant = bool(full_title) and any(
                full_title == primary_title
                or full_title.startswith((f"{primary_title}:", f"{primary_title} -"))
                for primary_title in primary_work_titles
            )
            if is_primary_variant:
                edition_candidates.append(candidate)
                continue
            if not allow_split_parts:
                position = candidate["position"]
                if position is not None:
                    fraction = float(position) - int(float(position))
                    if position >= 1 and abs(fraction - 0.5) > 1e-6:
                        edition_candidates.append(candidate)
                        continue
            dedupe_key = full_title or f"id:{book_data.get('id')}"
            existing_extra = extras_by_title.get(dedupe_key)
            if existing_extra is None or candidate["sort_key"] > existing_extra["sort_key"]:
                extras_by_title[dedupe_key] = candidate

        extra_rows = sorted(
            extras_by_title.values(),
            key=lambda candidate: (
                candidate["position"] is None,
                candidate["position"] if candidate["position"] is not None else 0.0,
                str(((candidate["row"] or {}).get("book") or {}).get("title") or "").casefold(),
            ),
        )
        extras = [candidate["row"] for candidate in extra_rows]

        editions_by_title: dict[tuple[str, float | None], dict[str, Any]] = {}
        for candidate in edition_candidates:
            row = candidate["row"]
            book_data = row.get("book", {}) if isinstance(row, dict) else {}
            if exclude_compilations and book_data.get("compilation"):
                continue
            title = str(book_data.get("title") or "")
            dedupe_key = (_normalize_search_text(title).casefold(), candidate["position"])
            existing_edition = editions_by_title.get(dedupe_key)
            if existing_edition is None or candidate["sort_key"] > existing_edition["sort_key"]:
                editions_by_title[dedupe_key] = candidate
        edition_rows = sorted(
            editions_by_title.values(),
            key=lambda candidate: (
                candidate["position"] is None,
                candidate["position"] if candidate["position"] is not None else 0.0,
                str(((candidate["row"] or {}).get("book") or {}).get("title") or "").casefold(),
            ),
        )
        editions = [candidate["row"] for candidate in edition_rows]

        return {
            "rows": ordered_rows,
            "extras": extras,
            "editions": editions,
            "series_name": series_name,
            "total": len(ordered_rows),
        }

    def _fetch_series_books_by_id(
        self,
        series_id: int,
        page: int,
        limit: int,
        *,
        exclude_compilations: bool,
        exclude_unreleased: bool,
    ) -> SearchResult:
        """Fetch books for a Hardcover series in canonical series order."""
        cached = self._fetch_series_ordered_rows(
            series_id,
            exclude_compilations=exclude_compilations,
            exclude_unreleased=exclude_unreleased,
        )
        ordered_rows = cached["rows"]
        series_name = cached["series_name"]
        total_found = cached["total"]

        offset = (page - 1) * limit
        page_rows = ordered_rows[offset : offset + limit]

        def parse_series_rows(rows: list[dict[str, Any]]) -> list[BookMetadata]:
            parsed: list[BookMetadata] = []
            for row in rows:
                book_data = row.get("book", {})
                if not isinstance(book_data, dict) or not book_data:
                    continue
                try:
                    parsed_book = self._parse_book(book_data)
                    if not parsed_book:
                        continue
                    parsed_book.series_id = str(series_id)
                    if series_name:
                        parsed_book.series_name = series_name
                    parsed_book.series_position = row.get("position")
                    parsed_book.series_count = total_found
                    parsed.append(parsed_book)
                except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                    logger.debug(
                        "Failed to parse Hardcover series book for series_id=%s: %s",
                        series_id,
                        exc,
                    )
            return parsed

        books = parse_series_rows(page_rows)
        extras = parse_series_rows(cached.get("extras", [])) if page == 1 else []
        editions = parse_series_rows(cached.get("editions", [])) if page == 1 else []

        has_more = offset + len(page_rows) < total_found
        return SearchResult(
            books=books,
            extras=extras,
            editions=editions,
            page=page,
            total_found=total_found,
            has_more=has_more,
        )

    @cacheable(
        ttl_key="METADATA_CACHE_SEARCH_TTL",
        ttl_default=300,
        key_prefix="hardcover:author:rating-block",
    )
    def _fetch_author_rating_block_cached(
        self, author_id: int, limit: int, start_page: int, end_page: int
    ) -> tuple[list[dict[str, Any]], int]:
        """Fetch one complete author block from both rating and popularity orders."""
        rows: list[dict[str, Any]] = []
        total_found = 0
        rating_query = AUTHOR_BOOKS_BY_ID_QUERY.replace(
            "__ORDER_BY__", _AUTHOR_BOOKS_ORDER_BY[SortOrder.RATING]
        )
        popularity_query = AUTHOR_BOOKS_BY_ID_QUERY.replace(
            "__ORDER_BY__", _AUTHOR_BOOKS_DEFAULT_ORDER_BY
        )
        pages = range(start_page, end_page + 1)
        jobs = [
            (
                f"author rating pool page {page_number}",
                rating_query,
                {"authorId": author_id, "limit": limit, "offset": (page_number - 1) * limit},
                False,
            )
            for page_number in pages
        ] + [
            (
                f"author popularity pool page {page_number}",
                popularity_query,
                {"authorId": author_id, "limit": limit, "offset": (page_number - 1) * limit},
                False,
            )
            for page_number in pages
        ]
        for result in self._execute_query_jobs(jobs):
            author_items = result.get("authors")
            if not isinstance(author_items, list) or not author_items:
                continue
            author_data = author_items[0] if isinstance(author_items[0], dict) else {}
            aggregate = (
                author_data.get("contributions_aggregate", {})
                if isinstance(author_data, dict)
                else {}
            )
            block_total = coerce_int(
                aggregate.get("aggregate", {}).get("count") if isinstance(aggregate, dict) else 0,
                0,
            )
            if block_total:
                total_found = block_total
            contributions = (
                author_data.get("contributions", []) if isinstance(author_data, dict) else []
            )
            if isinstance(contributions, list):
                rows.extend(row for row in contributions if isinstance(row, dict))
        return rows, total_found

    def _fetch_author_books_by_weighted_rating(
        self,
        author_id: int,
        page: int,
        limit: int,
        *,
        exclude_compilations: bool,
        exclude_unreleased: bool,
    ) -> SearchResult:
        page_size = max(1, limit)
        needed = page * page_size
        today = datetime.now(UTC).date()
        eligible_rows: list[dict[str, Any]] = []
        seen_book_ids: set[int] = set()
        total_found = 0
        block_index = 0
        end_page = 0
        total_pages = 0
        while len(eligible_rows) < needed:
            start_page = block_index * HARDCOVER_RATING_POOL_PAGES + 1
            if total_pages and start_page > total_pages:
                break
            end_page = start_page + HARDCOVER_RATING_POOL_PAGES - 1
            block_rows, block_total = self._fetch_author_rating_block_cached(
                author_id, page_size, start_page, end_page
            )
            if block_total:
                total_found = block_total
                total_pages = max(1, math.ceil(total_found / page_size))
            block_seen_ids: set[int] = set()
            block_books: list[dict[str, Any]] = []
            for row in block_rows:
                contribution = str(row.get("contribution") or "").strip()
                if contribution and "author" not in contribution.casefold():
                    continue
                book_data = row.get("book", {})
                if not isinstance(book_data, dict) or not book_data:
                    continue
                if exclude_compilations and book_data.get("compilation"):
                    continue
                release_date = _parse_release_date(book_data.get("release_date"))
                if exclude_unreleased and (release_date is None or release_date.date() > today):
                    continue
                book_id = coerce_int(book_data.get("id"), 0)
                if book_id > 0:
                    if book_id in seen_book_ids or book_id in block_seen_ids:
                        continue
                    block_seen_ids.add(book_id)
                block_books.append(book_data)
            block_books.sort(key=_weighted_book_data_key, reverse=True)
            eligible_rows.extend(block_books)
            seen_book_ids.update(block_seen_ids)
            if not block_rows:
                break
            if total_pages and end_page >= total_pages:
                break
            block_index += 1

        page_start = (page - 1) * page_size
        selected = eligible_rows[page_start : page_start + page_size]
        books: list[BookMetadata] = []
        for book_data in selected:
            try:
                books.append(self._parse_book(book_data))
            except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                logger.debug(
                    "Failed to parse Hardcover author book for author_id=%s: %s",
                    author_id,
                    exc,
                )
        more_upstream = bool(total_pages and end_page < total_pages)
        has_more = more_upstream or page_start + len(selected) < len(eligible_rows)
        return SearchResult(
            books=books,
            page=page,
            total_found=total_found,
            has_more=has_more,
        )

    def _fetch_author_books_by_id(
        self,
        author_id: int,
        page: int,
        limit: int,
        *,
        exclude_compilations: bool,
        exclude_unreleased: bool,
        sort: SortOrder = SortOrder.RELEVANCE,
    ) -> SearchResult:
        """Fetch books for a selected Hardcover author."""
        if not self.api_key:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)
        if sort == SortOrder.RATING:
            return self._fetch_author_books_by_weighted_rating(
                author_id,
                page,
                limit,
                exclude_compilations=exclude_compilations,
                exclude_unreleased=exclude_unreleased,
            )

        offset = (page - 1) * limit
        order_by = _author_books_order_by(sort)
        result = self._execute_query(
            AUTHOR_BOOKS_BY_ID_QUERY.replace("__ORDER_BY__", order_by),
            {"authorId": author_id, "limit": limit, "offset": offset},
        )
        if not result and order_by != _AUTHOR_BOOKS_DEFAULT_ORDER_BY:
            result = self._execute_query(
                AUTHOR_BOOKS_BY_ID_QUERY.replace("__ORDER_BY__", _AUTHOR_BOOKS_DEFAULT_ORDER_BY),
                {"authorId": author_id, "limit": limit, "offset": offset},
            )
        if not result:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        author_items = result.get("authors", [])
        if not isinstance(author_items, list) or not author_items:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        author_data = author_items[0] if isinstance(author_items[0], dict) else {}
        contributions = (
            author_data.get("contributions", []) if isinstance(author_data, dict) else []
        )
        aggregate = (
            author_data.get("contributions_aggregate", {}) if isinstance(author_data, dict) else {}
        )
        total_found = coerce_int(
            aggregate.get("aggregate", {}).get("count") if isinstance(aggregate, dict) else 0,
            0,
        )
        today = datetime.now(UTC).date()

        books: list[BookMetadata] = []
        for row in contributions:
            if not isinstance(row, dict):
                continue
            contribution = str(row.get("contribution") or "").strip()
            if contribution and "author" not in contribution.casefold():
                continue
            book_data = row.get("book", {})
            if not isinstance(book_data, dict) or not book_data:
                continue
            if exclude_compilations and book_data.get("compilation"):
                continue
            release_date = _parse_release_date(book_data.get("release_date"))
            if exclude_unreleased and (release_date is None or release_date.date() > today):
                continue
            try:
                parsed_book = self._parse_book(book_data)
                books.append(parsed_book)
            except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                logger.debug(
                    "Failed to parse Hardcover author book for author_id=%s: %s",
                    author_id,
                    exc,
                )

        has_more = offset + len(contributions) < total_found
        return SearchResult(books=books, page=page, total_found=total_found, has_more=has_more)

    @cacheable(ttl=120, key_prefix="hardcover:user_lists")
    def _get_user_lists_cached(self, _cache_user_id: str) -> list[dict[str, str]]:
        """Return cached user lists keyed by Hardcover user id."""
        return self._fetch_user_lists()

    def _fetch_current_user_books_by_status(
        self, status_id: int, page: int, limit: int
    ) -> SearchResult:
        """Fetch the current user's Hardcover books for a specific status shelf."""
        if not self.api_key:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        connected_user_id = self._resolve_current_user_id()
        if not connected_user_id:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        return self._fetch_user_books_by_status_cached(connected_user_id, status_id, page, limit)

    @cacheable(
        ttl_key="METADATA_CACHE_SEARCH_TTL",
        ttl_default=300,
        key_prefix="hardcover:user_books:status",
    )
    def _fetch_user_books_by_status_cached(
        self,
        _cache_user_id: str,
        status_id: int,
        page: int,
        limit: int,
    ) -> SearchResult:
        """Return cached status-shelf books keyed by user id and shelf."""
        return self._fetch_user_books_by_status(status_id, page, limit)

    def _fetch_user_books_by_status(self, status_id: int, page: int, limit: int) -> SearchResult:
        """Fetch books from the current user's Hardcover status shelf."""
        if not self.api_key:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        offset = (page - 1) * limit
        result = self._execute_query(
            USER_BOOKS_BY_STATUS_QUERY,
            {
                "statusId": status_id,
                "limit": limit,
                "offset": offset,
            },
        )
        if not result:
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        me_data = result.get("me", {})
        if isinstance(me_data, list) and me_data:
            me_data = me_data[0]
        if not isinstance(me_data, dict):
            return SearchResult(books=[], page=page, total_found=0, has_more=False)

        status_books = me_data.get("status_books", [])
        aggregate_data = me_data.get("status_books_aggregate", {})
        aggregate = aggregate_data.get("aggregate", {}) if isinstance(aggregate_data, dict) else {}
        count_raw = aggregate.get("count", 0) if isinstance(aggregate, dict) else 0

        try:
            total_found = int(count_raw)
        except TypeError, ValueError:
            total_found = 0

        books: list[BookMetadata] = []
        for item in status_books:
            if not isinstance(item, dict):
                continue
            book_data = item.get("book", {})
            if not isinstance(book_data, dict) or not book_data:
                continue
            try:
                parsed_book = self._parse_book(book_data)
                if parsed_book:
                    books.append(parsed_book)
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                logger.debug(
                    "Failed to parse Hardcover status book for status_id=%s: %s", status_id, exc
                )

        has_more = offset + len(status_books) < total_found

        # Build source URL for the status shelf
        source_url = None
        url_slug = HARDCOVER_STATUS_URL_SLUGS.get(status_id)
        if self._own_account:
            identity = self._own_account_identity()
            username = identity[1] if identity else None
        else:
            username = _get_connected_username()
        if url_slug and username:
            source_url = f"https://hardcover.app/@{username}/books/{url_slug}"

        return SearchResult(
            books=books,
            page=page,
            total_found=total_found,
            has_more=has_more,
            source_url=source_url,
        )

    def _fetch_user_lists(self) -> list[dict[str, str]]:
        """Fetch raw list options from Hardcover me query."""
        result = self._execute_query(USER_LISTS_QUERY, {})
        if not result:
            return []

        me_data = result.get("me", {})
        if isinstance(me_data, list) and me_data:
            me_data = me_data[0]
        if not isinstance(me_data, dict):
            return []

        options: list[dict[str, str]] = []
        seen_values: set[str] = set()
        current_username = str(me_data.get("username") or "").strip()

        def _format_label(name: str, books_count: Any) -> str:
            try:
                return f"{name} ({int(books_count)})"
            except TypeError, ValueError:
                return name

        for status in HARDCOVER_STATUSES:
            count_data = me_data.get(status["query_key"], {})
            aggregate = count_data.get("aggregate", {}) if isinstance(count_data, dict) else {}
            count = aggregate.get("count") if isinstance(aggregate, dict) else None
            value = f"{HARDCOVER_STATUS_PREFIX}{status['id']}"
            seen_values.add(value)
            options.append(
                {
                    "value": value,
                    "label": _format_label(status["label"], count),
                    "group": HARDCOVER_STATUS_GROUP,
                }
            )

        for list_item in me_data.get("lists", []):
            if not isinstance(list_item, dict):
                continue
            list_id = list_item.get("id")
            slug = str(list_item.get("slug") or "").strip()
            name = str(list_item.get("name") or "").strip()
            value = f"id:{list_id}" if list_id is not None else slug
            if not value or not name or value in seen_values:
                continue
            seen_values.add(value)
            options.append(
                {
                    "value": value,
                    "label": _format_label(name, list_item.get("books_count")),
                    "group": "My Lists",
                }
            )

        for followed_item in me_data.get("followed_lists", []):
            if not isinstance(followed_item, dict):
                continue

            list_item = followed_item.get("list", {})
            if not isinstance(list_item, dict):
                continue

            list_id = list_item.get("id")
            slug = str(list_item.get("slug") or "").strip()
            name = str(list_item.get("name") or "").strip()
            value = f"id:{list_id}" if list_id is not None else slug
            if not value or not name or value in seen_values:
                continue
            seen_values.add(value)

            option: dict[str, str] = {
                "value": value,
                "label": _format_label(name, list_item.get("books_count")),
                "group": "Followed Lists",
            }
            owner_data = list_item.get("user", {})
            if isinstance(owner_data, dict):
                owner_username = str(owner_data.get("username") or "").strip()
                if owner_username:
                    option["description"] = f"by @{owner_username}"
            elif current_username:
                option["description"] = f"by @{current_username}"
            options.append(option)

        return options

    def get_book_targets(self, book_id: str) -> list[dict[str, Any]]:
        """Get writable Hardcover list/status targets for a specific book."""
        if not self.api_key:
            return []

        book_id_int = coerce_int(book_id, 0)
        if book_id_int < 1:
            msg = "book_id must be a valid Hardcover book id"
            raise ValueError(msg)

        state = self._fetch_book_target_state(book_id_int)
        options: list[dict[str, Any]] = [
            dict(option)
            for option in self.get_user_lists()
            if option.get("group") in HARDCOVER_WRITABLE_TARGET_GROUPS
        ]

        for option in options:
            value = str(option.get("value") or "").strip()
            option["checked"] = self._is_target_checked(value, state)
            option["writable"] = True

        return options

    def set_book_target_state(
        self,
        book_id: str,
        target: str,
        *,
        selected: bool,
    ) -> dict[str, Any]:
        """Set whether a Hardcover book belongs to a status shelf or user list."""
        if not self.api_key:
            msg = "Hardcover is not configured"
            raise ValueError(msg)

        book_id_int = coerce_int(book_id, 0)
        if book_id_int < 1:
            msg = "book_id must be a valid Hardcover book id"
            raise ValueError(msg)

        selected_target = str(target or "").strip()
        if not selected_target:
            msg = "target is required"
            raise ValueError(msg)

        if selected_target not in self._get_writable_targets():
            msg = "Unsupported Hardcover target"
            raise ValueError(msg)

        state = self._fetch_book_target_state(book_id_int)
        status_ids_to_invalidate: set[int] = set()
        list_ids_to_invalidate: set[int] = set()
        deselected_target: str | None = None

        if selected_target.startswith(HARDCOVER_STATUS_PREFIX):
            status_id = self._parse_prefixed_int(selected_target, "status target")
            previous_status_id = state.status_id
            changed = self._set_status_target_state(
                book_id_int,
                status_id,
                selected=selected,
                state=state,
            )
            if changed:
                if previous_status_id is not None:
                    status_ids_to_invalidate.add(previous_status_id)
                    if selected and previous_status_id != status_id:
                        deselected_target = f"{HARDCOVER_STATUS_PREFIX}{previous_status_id}"
                status_ids_to_invalidate.add(status_id)
        elif selected_target.startswith(HARDCOVER_LIST_ID_PREFIX):
            list_id = self._parse_prefixed_int(selected_target, "list target")
            changed = self._set_list_target_state(
                book_id_int,
                list_id,
                selected=selected,
                state=state,
            )
            if changed:
                list_ids_to_invalidate.add(list_id)
        else:
            msg = "Unsupported Hardcover target"
            raise ValueError(msg)

        if changed:
            self._invalidate_book_target_caches(
                connected_user_id=self._resolve_current_user_id(),
                status_ids=status_ids_to_invalidate,
                list_ids=list_ids_to_invalidate,
            )

        result_data: dict[str, Any] = {"changed": changed}
        if deselected_target:
            result_data["deselected_target"] = deselected_target
        return result_data

    @staticmethod
    def _unwrap_me_data(result: dict | None) -> dict:
        """Extract and validate the ``me`` payload from a GraphQL result."""
        if not isinstance(result, dict):
            msg = "Hardcover could not load book targets"
            raise HardcoverTargetPayloadError(msg)

        me_data = result.get("me", {})
        if isinstance(me_data, list) and me_data:
            me_data = me_data[0]
        if not isinstance(me_data, dict):
            msg = "Hardcover returned an invalid target payload"
            raise HardcoverTargetPayloadError(msg)
        return me_data

    def _fetch_book_target_state(self, book_id: int) -> HardcoverBookTargetState:
        """Load current Hardcover membership state for a specific book."""
        result = self._execute_query(
            BOOK_TARGET_MEMBERSHIP_QUERY,
            {"bookId": book_id},
            raise_on_error=True,
        )
        me_data = self._unwrap_me_data(result)

        user_book_id: int | None = None
        status_id: int | None = None
        user_books = me_data.get("user_books", [])
        if isinstance(user_books, list) and user_books:
            latest_user_book = user_books[0] if isinstance(user_books[0], dict) else {}
            user_book_id = coerce_int(latest_user_book.get("id"), 0) or None
            status_id = coerce_int(latest_user_book.get("status_id"), 0) or None

        list_book_ids: dict[int, int] = {}
        for user_list in me_data.get("lists", []):
            if not isinstance(user_list, dict):
                continue
            list_id = coerce_int(user_list.get("id"), 0)
            if list_id < 1:
                continue

            list_books = user_list.get("list_books", [])
            if not isinstance(list_books, list) or not list_books:
                continue

            list_book = list_books[0] if isinstance(list_books[0], dict) else {}
            list_book_id = coerce_int(list_book.get("id"), 0)
            if list_book_id > 0:
                list_book_ids[list_id] = list_book_id

        return HardcoverBookTargetState(
            user_book_id=user_book_id,
            status_id=status_id,
            list_book_ids=list_book_ids,
        )

    def _fetch_book_target_states_batch(
        self,
        book_ids: list[int],
    ) -> dict[int, HardcoverBookTargetState]:
        """Load Hardcover membership state for multiple books in one query."""
        result = self._execute_query(
            BOOK_TARGET_MEMBERSHIP_BATCH_QUERY,
            {"bookIds": book_ids},
            raise_on_error=True,
        )
        me_data = self._unwrap_me_data(result)

        # Group user_books by book_id (keep only the latest per book)
        user_book_by_book: dict[int, dict] = {}
        for ub in me_data.get("user_books", []):
            if not isinstance(ub, dict):
                continue
            bid = coerce_int(ub.get("book_id"), 0)
            if bid > 0 and bid not in user_book_by_book:
                user_book_by_book[bid] = ub

        # Group list_book memberships by book_id
        list_book_ids_by_book: dict[int, dict[int, int]] = {}
        for user_list in me_data.get("lists", []):
            if not isinstance(user_list, dict):
                continue
            list_id = coerce_int(user_list.get("id"), 0)
            if list_id < 1:
                continue
            for lb in user_list.get("list_books", []):
                if not isinstance(lb, dict):
                    continue
                bid = coerce_int(lb.get("book_id"), 0)
                lb_id = coerce_int(lb.get("id"), 0)
                if bid > 0 and lb_id > 0:
                    list_book_ids_by_book.setdefault(bid, {})[list_id] = lb_id

        states: dict[int, HardcoverBookTargetState] = {}
        for bid in book_ids:
            ub = user_book_by_book.get(bid)
            states[bid] = HardcoverBookTargetState(
                user_book_id=coerce_int(ub.get("id"), 0) or None if ub else None,
                status_id=coerce_int(ub.get("status_id"), 0) or None if ub else None,
                list_book_ids=list_book_ids_by_book.get(bid, {}),
            )
        return states

    def get_book_targets_batch(self, book_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Get writable Hardcover list/status targets for multiple books."""
        if not self.api_key or not book_ids:
            return {bid: [] for bid in book_ids}

        int_ids = []
        id_map: dict[int, str] = {}
        for bid in book_ids:
            int_id = coerce_int(bid, 0)
            if int_id > 0:
                int_ids.append(int_id)
                id_map[int_id] = bid

        if not int_ids:
            return {bid: [] for bid in book_ids}

        states = self._fetch_book_target_states_batch(int_ids)
        writable_options: list[dict[str, Any]] = [
            dict(option)
            for option in self.get_user_lists()
            if option.get("group") in HARDCOVER_WRITABLE_TARGET_GROUPS
        ]

        results: dict[str, list[dict[str, Any]]] = {}
        for int_id, str_id in id_map.items():
            state = states.get(
                int_id,
                HardcoverBookTargetState(
                    user_book_id=None,
                    status_id=None,
                    list_book_ids={},
                ),
            )
            options = [dict(opt) for opt in writable_options]
            for option in options:
                value = str(option.get("value") or "").strip()
                option["checked"] = self._is_target_checked(value, state)
                option["writable"] = True
            results[str_id] = options

        # Fill in any book_ids that didn't parse as valid ints
        for bid in book_ids:
            if bid not in results:
                results[bid] = []

        return results

    def _get_writable_targets(self) -> set[str]:
        """Return the set of writable Hardcover targets for the current user."""
        writable_targets: set[str] = set()
        for option in self.get_user_lists():
            value = str(option.get("value") or "").strip()
            if (
                option.get("group") in HARDCOVER_WRITABLE_TARGET_GROUPS
                and value
                and value.startswith((HARDCOVER_STATUS_PREFIX, HARDCOVER_LIST_ID_PREFIX))
            ):
                writable_targets.add(value)
        return writable_targets

    def _is_target_checked(self, target: str, state: HardcoverBookTargetState) -> bool:
        """Return whether a target is currently selected for the book."""
        if target.startswith(HARDCOVER_STATUS_PREFIX):
            return state.status_id == self._parse_prefixed_int(target)
        if target.startswith(HARDCOVER_LIST_ID_PREFIX):
            return self._parse_prefixed_int(target) in state.list_book_ids
        return False

    def _set_status_target_state(
        self,
        book_id: int,
        status_id: int,
        *,
        selected: bool,
        state: HardcoverBookTargetState,
    ) -> bool:
        """Set whether the book belongs to a Hardcover status shelf."""
        if selected:
            if state.user_book_id is None:
                result = self._execute_query(
                    INSERT_USER_BOOK_MUTATION,
                    {"bookId": book_id, "statusId": status_id},
                    raise_on_error=True,
                )
                self._check_mutation_result(result, "insert_user_book")
                return True

            if state.status_id == status_id:
                return False

            result = self._execute_query(
                UPDATE_USER_BOOK_MUTATION,
                {"userBookId": state.user_book_id, "statusId": status_id},
                raise_on_error=True,
            )
            self._check_mutation_result(result, "update_user_book")
            return True

        if state.user_book_id is None or state.status_id != status_id:
            return False

        result = self._execute_query(
            DELETE_USER_BOOK_MUTATION,
            {"userBookId": state.user_book_id},
            raise_on_error=True,
        )
        self._check_mutation_result(result, "delete_user_book", check_error=False)
        return True

    def _set_list_target_state(
        self,
        book_id: int,
        list_id: int,
        *,
        selected: bool,
        state: HardcoverBookTargetState,
    ) -> bool:
        """Set whether the book belongs to a Hardcover list."""
        list_book_id = state.list_book_ids.get(list_id)

        if selected:
            if list_book_id is not None:
                return False

            result = self._execute_query(
                INSERT_LIST_BOOK_MUTATION,
                {"bookId": book_id, "listId": list_id},
                raise_on_error=True,
            )
            self._check_mutation_result(result, "insert_list_book")
            return True

        if list_book_id is None:
            return False

        result = self._execute_query(
            DELETE_LIST_BOOK_MUTATION,
            {"listBookId": list_book_id},
            raise_on_error=True,
        )
        self._check_mutation_result(result, "delete_list_book", check_error=False)
        return True

    def _invalidate_book_target_caches(
        self,
        *,
        connected_user_id: str | None,
        status_ids: set[int],
        list_ids: set[int],
    ) -> None:
        """Invalidate caches affected by a target membership change."""
        metadata_cache = get_metadata_cache()

        if connected_user_id:
            metadata_cache.invalidate(cache_key("hardcover:user_lists", connected_user_id))
            for status_id in status_ids:
                metadata_cache.invalidate_prefix(
                    cache_key("hardcover:user_books:status", connected_user_id, status_id)
                )

        scope = self._list_cache_scope()
        if scope is not None:
            for list_id in list_ids:
                # The trailing colon keeps list 42 from also clearing list 421.
                metadata_cache.invalidate_prefix(
                    f"{cache_key('hardcover:list:id', scope, list_id)}:"
                )

    @staticmethod
    def _parse_prefixed_int(value: str, label: str = "target") -> int:
        """Parse an integer from a colon-prefixed value like 'status:1' or 'id:42'."""
        try:
            return int(value.split(":", 1)[1])
        except (IndexError, ValueError) as exc:
            msg = f"Invalid Hardcover {label}"
            raise ValueError(msg) from exc

    @staticmethod
    def _check_mutation_result(result: Any, key: str, *, check_error: bool = True) -> None:
        """Raise if a Hardcover mutation failed.

        When *check_error* is True (the default) the ``error`` field inside
        the payload is inspected and surfaced as a ``ValueError``.  Pass
        ``check_error=False`` for delete mutations that don't return an
        error field.
        """
        payload = result.get(key, {}) if isinstance(result, dict) else {}
        if isinstance(payload, dict):
            if check_error:
                error_text = str(payload.get("error") or "").strip()
                if error_text:
                    raise ValueError(error_text)
            if payload.get("id") is not None:
                return
        msg = "Hardcover could not complete this action"
        raise RuntimeError(msg)

    def search(self, options: MetadataSearchOptions) -> list[BookMetadata]:
        """Search for books using Hardcover's search API."""
        return self.search_paginated(options).books

    def search_paginated(self, options: MetadataSearchOptions) -> SearchResult:
        """Search for books with pagination info."""
        if not self.api_key:
            logger.warning("Hardcover API key not configured")
            return SearchResult(books=[], page=options.page, total_found=0, has_more=False)

        # Allow pasting a Hardcover list URL directly in the search input
        list_url_parts = self._detect_list_url(options.query)
        if list_url_parts:
            owner_username, list_slug = list_url_parts
            return self._fetch_list_books(list_slug, owner_username, options.page, options.limit)

        # Advanced filter list selector (shared fetch path with URL detection)
        list_value_from_field = str(options.fields.get("hardcover_list", "")).strip()
        if list_value_from_field:
            if list_value_from_field.startswith(HARDCOVER_STATUS_PREFIX):
                try:
                    status_id = self._parse_prefixed_int(list_value_from_field, "status")
                    return self._fetch_current_user_books_by_status(
                        status_id, options.page, options.limit
                    )
                except ValueError:
                    logger.debug("Invalid Hardcover status field value: %s", list_value_from_field)
                    return SearchResult(books=[], page=options.page, total_found=0, has_more=False)
            if list_value_from_field.startswith(HARDCOVER_LIST_ID_PREFIX):
                try:
                    list_id = self._parse_prefixed_int(list_value_from_field, "list")
                    return self._fetch_list_books_by_id(list_id, options.page, options.limit)
                except ValueError:
                    logger.debug("Invalid hardcover_list field value: %s", list_value_from_field)
                    return SearchResult(books=[], page=options.page, total_found=0, has_more=False)
            return self._fetch_list_books(list_value_from_field, None, options.page, options.limit)

        genre_value = str(options.fields.get("genre", "")).strip()
        if genre_value:
            genre = _resolve_hardcover_genre(genre_value)
            if not genre:
                return SearchResult(books=[], page=options.page, total_found=0, has_more=False)
            exclude_compilations = coerce_bool(
                app_config.get("HARDCOVER_EXCLUDE_COMPILATIONS", False),
                default=False,
            )
            exclude_unreleased = coerce_bool(
                app_config.get("HARDCOVER_EXCLUDE_UNRELEASED", False),
                default=False,
            )
            return self._fetch_genre_books(
                genre[0],
                options.page,
                options.limit,
                options.sort.value,
                exclude_compilations,
                exclude_unreleased,
            )

        series_value_from_field = str(options.fields.get("series", "")).strip()
        if series_value_from_field:
            resolved_series = self._resolve_series_search_value(series_value_from_field)
            if not resolved_series:
                return SearchResult(books=[], page=options.page, total_found=0, has_more=False)
            exclude_compilations = coerce_bool(
                app_config.get("HARDCOVER_EXCLUDE_COMPILATIONS", False),
                default=False,
            )
            exclude_unreleased = coerce_bool(
                app_config.get("HARDCOVER_EXCLUDE_UNRELEASED", False),
                default=False,
            )
            return self._fetch_series_books_by_id(
                int(resolved_series["id"]),
                options.page,
                options.limit,
                exclude_compilations=exclude_compilations,
                exclude_unreleased=exclude_unreleased,
            )

        author_value_from_field = str(options.fields.get("author", "")).strip()
        if author_value_from_field.startswith(HARDCOVER_LIST_ID_PREFIX):
            try:
                author_id = self._parse_prefixed_int(author_value_from_field, "author id")
            except ValueError:
                logger.debug("Invalid Hardcover author id field value: %s", author_value_from_field)
                return SearchResult(books=[], page=options.page, total_found=0, has_more=False)
            exclude_compilations = coerce_bool(
                app_config.get("HARDCOVER_EXCLUDE_COMPILATIONS", False),
                default=False,
            )
            exclude_unreleased = coerce_bool(
                app_config.get("HARDCOVER_EXCLUDE_UNRELEASED", False),
                default=False,
            )
            return self._fetch_author_books_by_id(
                author_id,
                options.page,
                options.limit,
                exclude_compilations=exclude_compilations,
                exclude_unreleased=exclude_unreleased,
                sort=options.sort,
            )
        if author_value_from_field:
            other_field_values = {
                key: str(value).strip()
                for key, value in options.fields.items()
                if key != "author" and str(value).strip()
            }
            if not other_field_values and not options.query.strip():
                resolved_author_id = self._resolve_author_search_value(author_value_from_field)
                if resolved_author_id is None:
                    return SearchResult(books=[], page=options.page, total_found=0, has_more=False)
                exclude_compilations = coerce_bool(
                    app_config.get("HARDCOVER_EXCLUDE_COMPILATIONS", False),
                    default=False,
                )
                exclude_unreleased = coerce_bool(
                    app_config.get("HARDCOVER_EXCLUDE_UNRELEASED", False),
                    default=False,
                )
                return self._fetch_author_books_by_id(
                    resolved_author_id,
                    options.page,
                    options.limit,
                    exclude_compilations=exclude_compilations,
                    exclude_unreleased=exclude_unreleased,
                    sort=options.sort,
                )

        # Handle ISBN search separately
        if options.search_type == SearchType.ISBN:
            result = self.search_by_isbn(options.query)
            books = [result] if result else []
            return SearchResult(books=books, page=1, total_found=len(books), has_more=False)

        # Build cache key from options (include fields and settings for cache differentiation)
        fields_key = ":".join(f"{k}={v}" for k, v in sorted(options.fields.items()))
        exclude_compilations = coerce_bool(
            app_config.get("HARDCOVER_EXCLUDE_COMPILATIONS", False),
            default=False,
        )
        exclude_unreleased = coerce_bool(
            app_config.get("HARDCOVER_EXCLUDE_UNRELEASED", False),
            default=False,
        )
        cache_key = f"{options.query}:{options.search_type.value}:{options.sort.value}:{options.limit}:{options.page}:{fields_key}:excl_comp={exclude_compilations}:excl_unrel={exclude_unreleased}"
        base_cache_key = f"{options.query}:{options.search_type.value}:{options.sort.value}:{options.limit}:{fields_key}:excl_comp={exclude_compilations}:excl_unrel={exclude_unreleased}"
        return self._search_cached(cache_key, base_cache_key, options)

    def _execute_query_jobs(
        self,
        jobs: list[tuple[str, str, dict[str, Any], bool]],
    ) -> list[Any]:
        """Run independent Hardcover requests concurrently, keeping input order."""
        from concurrent.futures import ThreadPoolExecutor

        def run(job: tuple[str, str, dict[str, Any], bool]) -> Any:
            label, query, variables, is_search = job
            result = (
                self._execute_search_query(query, variables)
                if is_search
                else self._execute_query(query, variables)
            )
            if not result:
                raise RuntimeError(f"Hardcover {label} fetch failed")
            return result

        if len(jobs) <= 1:
            return [run(job) for job in jobs]
        with ThreadPoolExecutor(max_workers=min(2, len(jobs))) as executor:
            return list(executor.map(run, jobs))

    @cacheable(
        ttl_key="METADATA_CACHE_SEARCH_TTL", ttl_default=300, key_prefix="hardcover:rating-block"
    )
    def _fetch_rating_block_cached(
        self,
        base_cache_key: str,
        graphql_query: str,
        variables: dict[str, Any],
        start_page: int,
        end_page: int,
    ) -> list[Any]:
        """Fetch and cache one complete bounded rating/popularity block."""
        del base_cache_key  # used only for the cache key
        pages = range(start_page, end_page + 1)
        popularity_variables = {
            **variables,
            "sort": SORT_MAPPING[SortOrder.POPULARITY],
        }
        jobs = [
            (
                f"rating pool page {page_number}",
                graphql_query,
                {**variables, "page": page_number},
                True,
            )
            for page_number in pages
        ] + [
            (
                f"popularity pool page {page_number}",
                graphql_query,
                {**popularity_variables, "page": page_number},
                True,
            )
            for page_number in pages
        ]
        results = self._execute_query_jobs(jobs)
        page_count = len(pages)
        block_hits: list[Any] = []
        for result in results[:page_count]:
            page_hits, _ = _extract_typesense_hits(result)
            block_hits.extend(page_hits)
        for result in results[page_count:]:
            popularity_hits, _ = _extract_typesense_hits(result)
            block_hits.extend(popularity_hits)
        return block_hits

    @cacheable(ttl_key="METADATA_CACHE_SEARCH_TTL", ttl_default=300, key_prefix="hardcover:search")
    def _search_cached(
        self,
        cache_key: str,
        base_cache_key: str,
        options: MetadataSearchOptions,
    ) -> SearchResult:
        """Return cached Hardcover search results."""
        # Determine query and fields based on custom search fields
        # Note: Hardcover API requires 'weights' when using 'fields' parameter
        author_value = options.fields.get("author", "").strip()
        title_value = options.fields.get("title", "").strip()

        # Build query and field configuration based on which fields are provided
        query, search_fields, search_weights = self._build_search_params(
            options.query, author_value, title_value, ""
        )

        # Build GraphQL query - include fields/weights parameters only when needed
        if search_fields:
            graphql_query = """
            query SearchBooks($query: String!, $limit: Int!, $page: Int!, $sort: String, $fields: String, $weights: String) {
                search(query: $query, query_type: "Book", per_page: $limit, page: $page, sort: $sort, fields: $fields, weights: $weights) {
                    error
                    results
                }
            }
            """
        else:
            graphql_query = """
            query SearchBooks($query: String!, $limit: Int!, $page: Int!, $sort: String) {
                search(query: $query, query_type: "Book", per_page: $limit, page: $page, sort: $sort) {
                    error
                    results
                }
            }
            """

        # Map abstract sort order to Hardcover's sort parameter
        sort_param = SORT_MAPPING.get(options.sort, SORT_MAPPING[SortOrder.RELEVANCE])

        variables = {
            "query": query,
            "limit": options.limit,
            "page": options.page,
            "sort": sort_param,
        }

        if search_fields:
            variables["fields"] = search_fields
            variables["weights"] = search_weights

        try:
            result = self._execute_search_query(graphql_query, variables)
            if not result:
                logger.debug("Hardcover search: No result from API")
                return SearchResult(books=[], page=options.page, total_found=0, has_more=False)

            # Extract hits from Typesense response
            hits, found_count = _extract_typesense_hits(result)
            page_hits = list(hits)
            page_size = max(1, len(page_hits))
            exclude_compilations = coerce_bool(
                app_config.get("HARDCOVER_EXCLUDE_COMPILATIONS", False),
                default=False,
            )
            exclude_unreleased = coerce_bool(
                app_config.get("HARDCOVER_EXCLUDE_UNRELEASED", False),
                default=False,
            )
            current_year = datetime.now(UTC).year
            rating_more_upstream = False
            rating_eligible_total = 0
            if options.sort == SortOrder.RATING and not page_hits:
                if options.page > 1:
                    return SearchResult(
                        books=[], page=options.page, total_found=found_count, has_more=False
                    )
                if found_count > 0:
                    raise RuntimeError(
                        "Hardcover rating search returned no hits for a non-empty result set"
                    )
            if options.sort == SortOrder.RATING and page_hits:
                # Rank each bounded block on its own, then append it after earlier
                # blocks. Completed blocks keep their order, so later pages never
                # repeat or skip earlier books.
                page_size = max(
                    1,
                    min(options.limit or HARDCOVER_PAGE_SIZE, HARDCOVER_PAGE_SIZE),
                )
                total_pages = max(1, math.ceil(found_count / page_size))
                needed_eligible = options.page * page_size
                seen_book_ids: set[int] = set()
                combined_hits: list[Any] = []
                block_index = 0
                end_page = 0
                block_variables = {**variables, "page": 1}
                while len(combined_hits) < needed_eligible:
                    start_page = block_index * HARDCOVER_RATING_POOL_PAGES + 1
                    if start_page > total_pages:
                        break
                    end_page = min(
                        total_pages,
                        (block_index + 1) * HARDCOVER_RATING_POOL_PAGES,
                    )
                    block_raw_hits = self._fetch_rating_block_cached(
                        base_cache_key,
                        graphql_query,
                        block_variables,
                        start_page,
                        end_page,
                    )
                    block_seen_ids: set[int] = set()
                    block_hits: list[Any] = []
                    for hit in block_raw_hits:
                        item = _unwrap_hit_document(hit)
                        if item is None:
                            continue
                        book_id = coerce_int(item.get("id"), 0)
                        if book_id > 0:
                            if book_id in seen_book_ids or book_id in block_seen_ids:
                                continue
                            block_seen_ids.add(book_id)
                        if exclude_compilations and item.get("compilation"):
                            continue
                        if exclude_unreleased:
                            release_year = item.get("release_year")
                            if (
                                release_year is not None
                                and coerce_int(release_year, 0) > current_year
                            ):
                                continue
                        block_hits.append(hit)
                    block_hits.sort(key=_weighted_rating_hit_key, reverse=True)
                    combined_hits.extend(block_hits)
                    seen_book_ids.update(block_seen_ids)
                    if end_page >= total_pages:
                        break
                    block_index += 1
                rating_more_upstream = end_page < total_pages and len(seen_book_ids) < found_count
                rating_eligible_total = len(combined_hits)
                hits = combined_hits
            primary_hit_count = page_size if options.sort == SortOrder.RATING else len(hits)

            # Parse hits, filtering compilations and unreleased books if enabled
            candidates: list[tuple[dict[str, Any], str | None]] = []
            for hit in hits:
                item = _unwrap_hit_document(hit)
                if item is None:
                    continue
                if exclude_compilations and item.get("compilation"):
                    continue
                if exclude_unreleased:
                    release_year = item.get("release_year")
                    if release_year is not None and release_year > current_year:
                        continue
                candidates.append((item, _matched_alternative_title(hit, item)))

            if options.sort == SortOrder.RATING:
                page_start = (options.page - 1) * primary_hit_count
                candidates = candidates[page_start : page_start + primary_hit_count]

            audio_ids: set[int] = set()
            for item, _matched_title in candidates:
                if not item.get("has_audiobook") or coerce_int(item.get("audio_seconds"), 0) > 0:
                    continue
                book_id = coerce_int(item.get("id"), 0)
                if book_id > 0:
                    audio_ids.add(book_id)
            if audio_ids:
                audio_seconds_by_id = self._fetch_search_audio_seconds(sorted(audio_ids))
                for item, _matched_title in candidates:
                    book_id = coerce_int(item.get("id"), 0)
                    audio_seconds = audio_seconds_by_id.get(book_id, 0)
                    if audio_seconds > 0 and coerce_int(item.get("audio_seconds"), 0) <= 0:
                        item["audio_seconds"] = audio_seconds

            books = []
            for item, matched_title in candidates:
                book = self._parse_search_result(item, matched_title=matched_title)
                if book:
                    books.append(book)

            logger.info(
                "Hardcover search '%s' (fields=%s) returned %s results",
                query,
                search_fields,
                len(books),
            )

            # Calculate if there are more results
            if options.sort == SortOrder.RATING:
                page_start = (options.page - 1) * primary_hit_count
                has_more = rating_more_upstream or (
                    page_start + len(candidates) < rating_eligible_total
                )
                total_found = found_count
            else:
                results_so_far = (options.page - 1) * HARDCOVER_PAGE_SIZE + primary_hit_count
                has_more = results_so_far < found_count
                total_found = found_count

            return SearchResult(
                books=books, page=options.page, total_found=total_found, has_more=has_more
            )

        except AttributeError, KeyError, TypeError, ValueError:
            logger.exception("Hardcover search error")
            return SearchResult(books=[], page=options.page, total_found=0, has_more=False)

    def _fetch_search_audio_seconds(self, book_ids: list[int]) -> dict[int, int]:
        """Batch-fetch audiobook lengths for search hits that advertise an audiobook."""
        if not book_ids:
            return {}
        graphql_query = """
        query SearchAudioSeconds($ids: [Int!]!) {
            books(where: {id: {_in: $ids}}, limit: 100) {
                id
                audio_seconds
                default_audio_edition {
                    audio_seconds
                }
            }
        }
        """
        try:
            result = self._execute_query(graphql_query, {"ids": book_ids})
        except Exception:
            logger.exception("Hardcover search audio length lookup failed")
            return {}
        if not isinstance(result, dict):
            return {}
        books = result.get("books")
        if not isinstance(books, list):
            return {}
        audio_by_id: dict[int, int] = {}
        for entry in books:
            if not isinstance(entry, dict):
                continue
            book_id = coerce_int(entry.get("id"), 0)
            if book_id <= 0:
                continue
            edition = entry.get("default_audio_edition")
            edition_audio = (
                coerce_int(edition.get("audio_seconds"), 0) if isinstance(edition, dict) else 0
            )
            audio_seconds = max(coerce_int(entry.get("audio_seconds"), 0), edition_audio)
            if audio_seconds > 0:
                audio_by_id[book_id] = audio_seconds
        return audio_by_id

    @cacheable(ttl_key="METADATA_CACHE_BOOK_TTL", ttl_default=600, key_prefix="hardcover:book")
    def get_book(self, book_id: str) -> BookMetadata | None:
        """Get book details by Hardcover ID."""
        if not self.api_key:
            logger.warning("Hardcover API key not configured")
            return None

        # Query for specific book by ID
        # Use contributions with filter to get only primary authors (not translators/narrators)
        # Also include cached_contributors as fallback if contributions is empty
        # Include featured_book_series for series info
        # Include editions with titles and languages for localized search support
        graphql_query = """
        query GetBook($id: Int!) {
            books(where: {id: {_eq: $id}}, limit: 1) {
                id
                title
                subtitle
                slug
                release_date
                headline
                description
                pages
                audio_seconds
                rating
                ratings_count
                users_count
                ratings_distribution
                editions_count
                literary_type_id
                cached_similar_book_ids
                cached_image
                cached_tags
                cached_contributors
                contributions(where: {contribution: {_eq: "Author"}}) {
                    author {
                        name
                    }
                }
                default_physical_edition {
                    isbn_10
                    isbn_13
                    pages
                    publisher {
                        name
                    }
                    language {
                        language
                    }
                }
                default_ebook_edition {
                    pages
                    publisher {
                        name
                    }
                    language {
                        language
                    }
                }
                default_audio_edition {
                    audio_seconds
                    language {
                        language
                    }
                }
                featured_book_series {
                    position
                    series {
                        id
                        name
                        primary_books_count
                    }
                }
                editions(
                    distinct_on: language_id
                    order_by: [{language_id: asc}, {users_count: desc}]
                    limit: 200
                ) {
                    title
                    language {
                        language
                        code2
                        code3
                    }
                }
                release_editions: editions(
                    where: {reading_format_id: {_in: [2, 4]}, title: {_is_null: false}}
                    distinct_on: [language_id, reading_format_id, title]
                    order_by: [
                        {language_id: asc}, {reading_format_id: asc}, {title: asc}
                        {users_count: desc_nulls_last}
                    ]
                    limit: 200
                ) {
                    title
                    reading_format_id
                    users_count
                    language {
                        language
                        code2
                        code3
                    }
                }
            }
        }
        """

        try:
            book_id_int = int(book_id)
            # A failed lookup is not "no such book": let throttling and outages reach the
            # caller instead of coming back as None.
            result = self._execute_query(graphql_query, {"id": book_id_int}, raise_on_error=True)
            if not result:
                return None

            books = result.get("books", [])
            if not books:
                return None

            book = books[0]
            if isinstance(book, dict):
                similar_ids = book.get("cached_similar_book_ids") or []
                if isinstance(similar_ids, list):
                    book = {**book, "_similar_books": self._fetch_similar_books(similar_ids)}
            if isinstance(book, dict) and isinstance(book.get("release_editions"), list):
                book = {
                    **book,
                    "release_editions": self._fetch_remaining_release_editions(
                        book_id_int, book["release_editions"]
                    ),
                }

            return self._parse_book(book)

        except HardcoverGraphQLError:
            logger.exception("Hardcover rejected the book lookup for %s", book_id)
            return None
        except ValueError:
            logger.exception("Invalid book ID: %s", book_id)
            return None
        except AttributeError, KeyError, TypeError:
            logger.exception("Hardcover get_book error")
            return None

    def _fetch_similar_books(self, raw_ids: list[Any], limit: int = 8) -> list[SimilarBook]:
        """Fetch minimal records for Hardcover's cached similar-book ids."""
        ids: list[int] = []
        for raw_id in raw_ids:
            parsed = coerce_int(raw_id, 0)
            if parsed > 0 and parsed not in ids:
                ids.append(parsed)
            if len(ids) >= limit:
                break
        if not ids:
            return []
        query = """
        query SimilarBooks($ids: [Int!]!) {
            books(where: {id: {_in: $ids}}, limit: 50) {
                id
                title
                slug
                release_date
                cached_image
                cached_contributors
                contributions(where: {contribution: {_eq: "Author"}}) {
                    author {
                        name
                    }
                }
            }
        }
        """
        try:
            result = self._execute_query(query, {"ids": ids})
        except Exception:
            logger.debug("Hardcover similar-books lookup failed", exc_info=True)
            return []
        if not isinstance(result, dict):
            return []
        rows = result.get("books")
        if not isinstance(rows, list):
            return []
        by_id: dict[int, dict[str, Any]] = {}
        for row in rows:
            if isinstance(row, dict):
                row_id = coerce_int(row.get("id"), 0)
                if row_id > 0:
                    by_id[row_id] = row
        similar: list[SimilarBook] = []
        for wanted_id in ids:
            row = by_id.get(wanted_id)
            if not row:
                continue
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            authors: list[str] = []
            for contribution in row.get("contributions") or []:
                if isinstance(contribution, dict):
                    author = contribution.get("author")
                    if isinstance(author, dict) and author.get("name"):
                        authors.append(str(author["name"]))
            if not authors:
                for contributor in row.get("cached_contributors") or []:
                    if isinstance(contributor, dict):
                        author = contributor.get("author")
                        if isinstance(author, dict) and author.get("name"):
                            authors.append(str(author["name"]))
                        elif contributor.get("name"):
                            authors.append(str(contributor["name"]))
                    elif isinstance(contributor, str):
                        authors.append(contributor)
            similar.append(
                SimilarBook(
                    provider_id=str(wanted_id),
                    title=title,
                    authors=[" ".join(name.split()) for name in authors],
                    cover_url=_extract_cover_url(row, "cached_image", "image"),
                    publish_year=_extract_publish_year(row),
                    source_url=_build_source_url(row.get("slug", "")),
                )
            )
        return similar

    def _fetch_remaining_release_editions(
        self, book_id_int: int, initial_rows: list[Any]
    ) -> list[Any]:
        """Page additional release editions when the initial 200-row cap is reached."""
        if len(initial_rows) < 200:
            return initial_rows

        rows = list(initial_rows)
        paged_query = """
        query GetBookReleaseEditions($id: Int!, $offset: Int!) {
            books(where: {id: {_eq: $id}}, limit: 1) {
                release_editions: editions(
                    where: {reading_format_id: {_in: [2, 4]}, title: {_is_null: false}}
                    distinct_on: [language_id, reading_format_id, title]
                    order_by: [
                        {language_id: asc}, {reading_format_id: asc}, {title: asc}
                        {users_count: desc_nulls_last}
                    ]
                    limit: 200
                    offset: $offset
                ) {
                    title
                    reading_format_id
                    users_count
                    language {
                        language
                        code2
                        code3
                    }
                }
            }
        }
        """
        for offset in range(200, 2000, 200):
            try:
                page_result = self._execute_query(
                    paged_query, {"id": book_id_int, "offset": offset}, raise_on_error=True
                )
            except HardcoverGraphQLError, RuntimeError:
                break
            page_books = (page_result or {}).get("books") or []
            if not page_books:
                break
            page_rows = page_books[0].get("release_editions") or []
            if not page_rows:
                break
            rows.extend(page_rows)
            if len(page_rows) < 200:
                break
        return rows

    @cacheable(ttl_key="METADATA_CACHE_BOOK_TTL", ttl_default=600, key_prefix="hardcover:isbn")
    def search_by_isbn(self, isbn: str) -> BookMetadata | None:
        """Search for a book by ISBN-10 or ISBN-13."""
        if not self.api_key:
            logger.warning("Hardcover API key not configured")
            return None

        # Clean ISBN (remove hyphens)
        clean_isbn = isbn.replace("-", "").strip()

        # Search for editions with matching ISBN
        # Use contributions with filter to get only primary authors (not translators/narrators)
        graphql_query = """
        query SearchByISBN($isbn: String!) {
            editions(
                where: {
                    _or: [
                        {isbn_10: {_eq: $isbn}},
                        {isbn_13: {_eq: $isbn}}
                    ]
                },
                limit: 1
            ) {
                isbn_10
                isbn_13
                book {
                    id
                    title
                    subtitle
                    slug
                    release_date
                    headline
                    description
                    pages
                    audio_seconds
                    default_audio_edition {
                        audio_seconds
                    }
                    cached_image
                    cached_tags
                    contributions(where: {contribution: {_eq: "Author"}}) {
                        author {
                            name
                        }
                    }
                }
            }
        }
        """

        try:
            result = self._execute_query(graphql_query, {"isbn": clean_isbn})
            if not result:
                return None

            editions = result.get("editions", [])
            if not editions:
                logger.debug("No Hardcover book found for ISBN: %s", isbn)
                return None

            edition = editions[0]
            book_data = edition.get("book", {})
            if not book_data:
                return None

            # Add ISBN data from edition to book data
            book_data["isbn_10"] = edition.get("isbn_10")
            book_data["isbn_13"] = edition.get("isbn_13")

            return self._parse_book(book_data)

        except AttributeError, IndexError, KeyError, TypeError, ValueError:
            logger.exception("Hardcover ISBN search error")
            return None

    def _post_with_backoff(self, payload: dict[str, Any]) -> requests.Response:
        """POST one GraphQL request, paced by the shared limiter, retrying a 429.

        Raises HardcoverRateLimitError when the retries run out or Hardcover asks for a
        wait longer than HARDCOVER_RETRY_AFTER_CAP_SECONDS.
        """
        for attempt in range(1, HARDCOVER_RATE_LIMIT_ATTEMPTS + 1):
            _rate_limiter.acquire()
            response = self.session.post(
                HARDCOVER_API_URL,
                json=payload,
                timeout=15,
            )
            if response.status_code != HTTPStatus.TOO_MANY_REQUESTS:
                return response

            wait = _throttle_wait_seconds(response, attempt)
            if wait > HARDCOVER_RETRY_AFTER_CAP_SECONDS:
                msg = f"Hardcover rate limit reached; it asked for a {wait:.0f}s wait"
                raise HardcoverRateLimitError(msg)
            if attempt == HARDCOVER_RATE_LIMIT_ATTEMPTS:
                msg = f"Hardcover rate limit still hit after {attempt} attempts"
                raise HardcoverRateLimitError(msg)
            logger.warning(
                "Hardcover rate limited (429); retrying in %.0fs (attempt %d/%d)",
                wait,
                attempt,
                HARDCOVER_RATE_LIMIT_ATTEMPTS,
            )
            _rate_limiter.penalize(wait)
        msg = "unreachable"  # the loop always returns or raises
        raise AssertionError(msg)

    def _execute_query(
        self,
        query: str,
        variables: dict[str, Any],
        *,
        raise_on_error: bool = False,
    ) -> dict | None:
        """Execute a GraphQL query and return data or None on error."""

        def _raise_graphql_error(message: str) -> None:
            raise HardcoverGraphQLError(message)

        try:
            response = self._post_with_backoff({"query": query, "variables": variables})
            response.raise_for_status()

            data = response.json()

            if "errors" in data:
                logger.error("GraphQL errors: %s", data["errors"])
                if raise_on_error:
                    message = (
                        _extract_graphql_error_message(data) or "Hardcover rejected this request"
                    )
                    _raise_graphql_error(message)
                return None

            return data.get("data")

        except requests.Timeout as e:
            logger.warning("Hardcover API request timed out")
            if raise_on_error:
                msg = "Hardcover API request timed out"
                raise RuntimeError(msg) from e
            return None
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == HTTPStatus.UNAUTHORIZED:
                logger.exception("Hardcover API key is invalid")
                if raise_on_error:
                    msg = "Hardcover API key is invalid"
                    raise RuntimeError(msg) from e
            else:
                logger.exception("Hardcover API HTTP error")
                if raise_on_error:
                    msg = f"Hardcover API HTTP error: {e}"
                    raise RuntimeError(msg) from e
            return None
        except HardcoverGraphQLError:
            raise
        except HardcoverRateLimitError as e:
            logger.warning("Hardcover API: %s", e)
            if raise_on_error:
                raise
            return None
        except ValueError as e:
            logger.exception("Hardcover API returned invalid JSON")
            if raise_on_error:
                msg = "Hardcover API returned an invalid response"
                raise RuntimeError(msg) from e
            return None
        except (TypeError, requests.RequestException) as e:
            logger.exception("Hardcover API request failed")
            if raise_on_error:
                msg = "Hardcover API request failed"
                raise RuntimeError(msg) from e
            return None

    def _execute_search_query(self, query: str, variables: dict[str, Any]) -> dict | None:
        """Execute a search query, retrying without ``sort`` if Hardcover rejects it.

        Returns None when the search was rejected, so callers report an empty
        result rather than silently treating a failure as "nothing matched".
        """
        global _sort_fallback_until

        sort = variables.get("sort")
        if sort and time.monotonic() < _sort_fallback_until:
            variables = _without_sort(variables)
            sort = None

        result = self._execute_query(query, variables)
        if not _search_payload_rejected(result):
            return result

        reason = _search_rejection_reason(result)
        if not sort:
            logger.error(
                "Hardcover rejected this search (query_type=%s, fields=%s): %s",
                variables.get("queryType", "Book"),
                variables.get("fields"),
                reason or "no error message",
            )
            return None

        retry = self._execute_query(query, _without_sort(variables))
        if _search_payload_rejected(retry):
            # The sort was not the culprit, so leave sorting alone for other searches.
            logger.error(
                "Hardcover rejected this search (query_type=%s, fields=%s) with and without "
                "a sort order: %s",
                variables.get("queryType", "Book"),
                variables.get("fields"),
                _search_rejection_reason(retry) or reason or "no error message",
            )
            return None

        logger.warning(
            "Hardcover rejected sort '%s' (%s); dropping the sort order from searches for %ss",
            sort,
            reason or "no error message",
            int(SORT_FALLBACK_TTL),
        )
        _sort_fallback_until = time.monotonic() + SORT_FALLBACK_TTL
        return retry

    def _parse_search_result(
        self, item: dict, matched_title: str | None = None
    ) -> BookMetadata | None:
        """Parse a search result item into BookMetadata.

        ``matched_title`` is the alternative (usually translated) title the search
        matched; when given, it replaces the work's original title, so a search for a
        translation by name stays in that translation's language.
        """
        try:
            book_id = item.get("id") or item.get("document", {}).get("id")
            title = item.get("title") or item.get("document", {}).get("title")

            if not book_id or not title:
                return None

            # Extract authors - use contribution_types to filter author_names if available
            authors = []

            author_names = item.get("author_names", [])
            if isinstance(author_names, str):
                author_names = [author_names]

            contribution_types = item.get("contribution_types", [])

            # If we have parallel arrays, filter to only "Author" contributions
            if contribution_types and len(contribution_types) == len(author_names):
                for name, contrib_type in zip(author_names, contribution_types, strict=True):
                    if contrib_type == "Author":
                        authors.append(name)
            elif author_names:
                # No contribution_types or length mismatch - use all names as fallback
                authors = author_names

            # Normalize whitespace in author names (some API data has multiple spaces)
            authors = [" ".join(name.split()) for name in authors]

            search_author = _simplify_author_for_search(authors[0]) if authors else None

            cover_url = _extract_cover_url(item, "image")
            publish_year = _extract_publish_year(item)
            source_url = _build_source_url(item.get("slug", ""))

            # Build display fields from Hardcover-specific data
            display_fields = []

            # Rating (e.g., "4.5 (3,764)")
            rating = item.get("rating")
            ratings_count = item.get("ratings_count")
            if rating is not None:
                rating_str = f"{rating:.1f}"
                if ratings_count:
                    rating_str += f" ({ratings_count:,})"
                display_fields.append(DisplayField(label="Rating", value=rating_str, icon="star"))

            # Readers (users who have this book)
            users_count = item.get("users_count")
            if users_count:
                try:
                    readers_value = f"{int(users_count):,}"
                except TypeError, ValueError:
                    readers_value = str(users_count)
                display_fields.append(
                    DisplayField(label="Readers", value=readers_value, icon="users")
                )

            pages = coerce_int(item.get("pages"), 0)
            if pages:
                display_fields.append(DisplayField(label="Pages", value=f"{pages:,}", icon="book"))

            audio_seconds = coerce_int(item.get("audio_seconds"), 0)
            if audio_seconds > 0:
                hours, remainder = divmod(audio_seconds, 3600)
                minutes = remainder // 60
                if hours and minutes:
                    audio_value = f"{hours}h {minutes}m"
                elif hours:
                    audio_value = f"{hours}h"
                else:
                    audio_value = f"{max(minutes, 1)}m"
                display_fields.append(
                    DisplayField(label="Audiobook", value=audio_value, icon="clock")
                )

            # Combine headline and description if both present
            headline = item.get("headline")
            description = item.get("description")
            full_description = _combine_headline_description(headline, description)

            # Extract subtitle if available in search results
            subtitle = item.get("subtitle")
            series_id, series_name, series_position, series_count = _featured_series_fields(
                item.get("featured_series") or (item.get("document") or {}).get("featured_series")
            )
            # Without the series, "Jack Reacher: A Novel" would be searched as "Jack Reacher".
            search_title = _compute_search_title(title, subtitle, series_name=series_name)

            if matched_title and matched_title != title:
                # The subtitle belongs to the original title, not to the translation.
                title, subtitle, search_title = matched_title, None, matched_title

            return BookMetadata(
                provider="hardcover",
                provider_id=str(book_id),
                title=title,
                subtitle=subtitle,
                search_title=search_title,
                search_author=search_author,
                provider_display_name="Hardcover",
                authors=authors,
                cover_url=cover_url,
                description=full_description,
                publish_year=publish_year,
                source_url=source_url,
                series_id=series_id,
                series_name=series_name,
                series_position=series_position,
                series_count=series_count,
                display_fields=display_fields,
            )

        except (AttributeError, KeyError, TypeError, ValueError) as e:
            logger.debug("Failed to parse Hardcover search result: %s", e)
            return None

    def _parse_book(self, book: dict) -> BookMetadata:
        """Parse a book object into BookMetadata."""
        title = str(book.get("title") or "")
        subtitle = book.get("subtitle")

        # Extract authors - try contributions first (filtered), fall back to cached_contributors
        authors = []
        contributions = book.get("contributions") or []
        cached_contributors = book.get("cached_contributors") or []

        # Try contributions first (filtered to "Author" role only - cleaner data)
        for contrib in contributions:
            author = contrib.get("author", {})
            if author and author.get("name"):
                authors.append(author["name"])

        # Fallback to cached_contributors if no authors found
        if not authors:
            for contrib in cached_contributors:
                if isinstance(contrib, dict):
                    # Handle nested structure: {"author": {"name": "..."}, "contribution": ...}
                    if contrib.get("author", {}).get("name"):
                        authors.append(contrib["author"]["name"])
                    # Handle flat structure: {"name": "..."}
                    elif contrib.get("name"):
                        authors.append(contrib["name"])
                elif isinstance(contrib, str):
                    authors.append(contrib)

        # Normalize whitespace in author names (some API data has multiple spaces)
        authors = [" ".join(name.split()) for name in authors]

        search_author = _simplify_author_for_search(authors[0]) if authors else None

        cover_url = _extract_cover_url(book, "cached_image", "image")
        publish_year = _extract_publish_year(book)

        # Extract genres from cached_tags. Hardcover returns a category map
        # (Genre, Mood, Tag, ...) whose entries are tag objects sorted by votes.
        raw_genres: list[str] = []
        cached_tags = book.get("cached_tags")
        if isinstance(cached_tags, dict):
            for category in ("Genre", "Tag"):
                for tag in cached_tags.get(category) or []:
                    if isinstance(tag, dict) and tag.get("tag"):
                        raw_genres.append(str(tag["tag"]))
                    elif isinstance(tag, str):
                        raw_genres.append(tag)
                if raw_genres:
                    break
        elif isinstance(cached_tags, list):
            for tag in cached_tags:
                if isinstance(tag, dict) and tag.get("tag"):
                    raw_genres.append(str(tag["tag"]))
                elif isinstance(tag, str):
                    raw_genres.append(tag)

        genres = []
        seen_genres: set[str] = set()
        for raw_genre in raw_genres:
            genre = " ".join(raw_genre.split())
            normalized = genre.lower()
            if not genre or normalized in seen_genres:
                continue
            # Drop compound duplicates whose parts are already covered.
            parts = [part.strip().lower() for part in genre.split("&") if part.strip()]
            if len(parts) > 1 and all(part in seen_genres for part in parts):
                continue
            seen_genres.add(normalized)
            genres.append(genre)

        moods: list[str] = []
        if isinstance(cached_tags, dict):
            seen_moods: set[str] = set()
            for tag in cached_tags.get("Mood") or []:
                if isinstance(tag, dict) and tag.get("tag"):
                    mood = " ".join(str(tag["tag"]).split())
                elif isinstance(tag, str):
                    mood = " ".join(tag.split())
                else:
                    continue
                normalized_mood = mood.lower()
                if not mood or normalized_mood in seen_moods:
                    continue
                seen_moods.add(normalized_mood)
                moods.append(mood)

        # Get ISBN from direct fields, default_physical_edition, or editions
        isbn_10 = book.get("isbn_10")
        isbn_13 = book.get("isbn_13")

        if not isbn_10 and not isbn_13:
            # Try default_physical_edition first
            edition = book.get("default_physical_edition")
            if edition:
                isbn_10 = edition.get("isbn_10")
                isbn_13 = edition.get("isbn_13")

            # Fallback to editions array
            if not isbn_10 and not isbn_13 and book.get("editions"):
                for ed in book["editions"]:
                    if not isbn_10 and ed.get("isbn_10"):
                        isbn_10 = ed["isbn_10"]
                    if not isbn_13 and ed.get("isbn_13"):
                        isbn_13 = ed["isbn_13"]
                    if isbn_10 and isbn_13:
                        break

        physical_edition = book.get("default_physical_edition")
        physical_edition = physical_edition if isinstance(physical_edition, dict) else {}
        ebook_edition = book.get("default_ebook_edition")
        ebook_edition = ebook_edition if isinstance(ebook_edition, dict) else {}
        audio_edition = book.get("default_audio_edition")
        audio_edition = audio_edition if isinstance(audio_edition, dict) else {}

        publisher = None
        for edition in (physical_edition, ebook_edition):
            publisher_data = edition.get("publisher")
            if isinstance(publisher_data, dict) and publisher_data.get("name"):
                publisher = str(publisher_data["name"]).strip() or None
                if publisher:
                    break

        book_language = None
        for edition in (physical_edition, ebook_edition, audio_edition):
            language_data = edition.get("language")
            if isinstance(language_data, dict) and language_data.get("language"):
                book_language = str(language_data["language"]).strip() or None
                if book_language:
                    break

        pages = coerce_int(book.get("pages"), 0)
        if not pages:
            pages = coerce_int(physical_edition.get("pages"), 0) or coerce_int(
                ebook_edition.get("pages"), 0
            )
        audio_seconds = coerce_int(book.get("audio_seconds"), 0) or coerce_int(
            audio_edition.get("audio_seconds"), 0
        )

        source_url = _build_source_url(book.get("slug", ""))

        # Combine headline and description if both present
        headline = book.get("headline")
        description = book.get("description")
        full_description = _combine_headline_description(headline, description)

        # Extract series info from featured_book_series
        series_id, series_name, series_position, series_count = _featured_series_fields(
            book.get("featured_book_series")
        )

        # Extract titles by language from editions
        # This allows searching with localized titles when language filter is active
        titles_by_language: dict[str, str] = {}
        editions = book.get("editions", [])
        for edition in editions:
            edition_title = edition.get("title")
            lang_data = edition.get("language")
            if edition_title and lang_data:
                # Store by various language identifiers for flexible matching
                # Language name (e.g., "German", "English")
                lang_name = lang_data.get("language")
                # 2-letter code (e.g., "de", "en")
                code2 = lang_data.get("code2")
                # 3-letter code (e.g., "deu", "eng")
                code3 = lang_data.get("code3")

                # Store with all available keys (first title wins for each language)
                if lang_name and lang_name not in titles_by_language:
                    titles_by_language[lang_name] = edition_title
                if code2 and code2 not in titles_by_language:
                    titles_by_language[code2] = edition_title
                if code3 and code3 not in titles_by_language:
                    titles_by_language[code3] = edition_title

        edition_titles: dict[str, dict[str, list[str]]] = {}
        # Distinct-on ordering groups titles first; give the limited search
        # budget to editions with more Hardcover readers, with stable ties.
        release_editions = sorted(
            book.get("release_editions") or [],
            key=lambda edition: coerce_int(edition.get("users_count"), 0),
            reverse=True,
        )
        for edition in release_editions:
            content_type = _RELEASE_FORMATS.get(edition.get("reading_format_id"))
            edition_title = (edition.get("title") or "").strip()
            if not content_type or not edition_title:
                continue
            language = edition.get("language") or {}
            code = next(
                (
                    normalized
                    for key in ("code2", "code3", "language")
                    if (normalized := normalize_language(language.get(key)))
                ),
                None,
            )
            if code:
                edition_titles.setdefault(content_type, {}).setdefault(code, []).append(
                    edition_title
                )

        # Build display fields from Hardcover-specific metrics
        display_fields: list[DisplayField] = []

        rating = book.get("rating")
        ratings_count = book.get("ratings_count")
        if rating is not None:
            try:
                rating_str = f"{float(rating):.1f}"
            except TypeError, ValueError:
                rating_str = str(rating)

            if ratings_count:
                with suppress(TypeError, ValueError):
                    rating_str += f" ({int(ratings_count):,})"

            display_fields.append(DisplayField(label="Rating", value=rating_str, icon="star"))

        users_count = book.get("users_count")
        if users_count:
            try:
                readers_value = f"{int(users_count):,}"
            except TypeError, ValueError:
                readers_value = str(users_count)
            display_fields.append(DisplayField(label="Readers", value=readers_value, icon="users"))

        if pages:
            display_fields.append(DisplayField(label="Pages", value=f"{pages:,}", icon="book"))

        if audio_seconds > 0:
            hours, remainder = divmod(audio_seconds, 3600)
            minutes = remainder // 60
            if hours and minutes:
                audio_value = f"{hours}h {minutes}m"
            elif hours:
                audio_value = f"{hours}h"
            else:
                audio_value = f"{max(minutes, 1)}m"
            display_fields.append(DisplayField(label="Audiobook", value=audio_value, icon="clock"))

        raw_release_date = book.get("release_date")
        publication_date = (
            str(raw_release_date).strip() if isinstance(raw_release_date, str) else None
        )
        literary_type_id = coerce_int(book.get("literary_type_id"), 0)
        literary_type = {1: "Fiction", 2: "Nonfiction"}.get(literary_type_id)
        edition_count = coerce_int(book.get("editions_count"), 0) or None

        rating_counts = [0, 0, 0, 0, 0]
        raw_distribution = book.get("ratings_distribution")
        if isinstance(raw_distribution, list):
            for entry in raw_distribution:
                if not isinstance(entry, dict):
                    continue
                rating_value = entry.get("rating")
                count_value = coerce_int(entry.get("count"), 0)
                if rating_value is None or count_value <= 0:
                    continue
                try:
                    normalized_rating = float(rating_value)
                except TypeError, ValueError:
                    continue
                if normalized_rating <= 0:
                    continue
                bucket = min(5, max(1, math.ceil(normalized_rating)))
                rating_counts[bucket - 1] += count_value

        return BookMetadata(
            provider="hardcover",
            provider_id=str(book["id"]),
            title=title,
            subtitle=subtitle,
            search_title=_compute_search_title(title, subtitle, series_name=series_name),
            search_author=search_author,
            provider_display_name="Hardcover",
            authors=authors,
            isbn_10=isbn_10,
            isbn_13=isbn_13,
            cover_url=cover_url,
            description=full_description,
            publisher=publisher,
            publish_year=publish_year,
            language=book_language,
            genres=genres,
            source_url=source_url,
            series_id=series_id,
            series_name=series_name,
            series_position=series_position,
            series_count=series_count,
            titles_by_language=titles_by_language,
            edition_titles=edition_titles,
            display_fields=display_fields,
            rating_counts=rating_counts,
            moods=moods,
            similar_books=book.get("_similar_books") or [],
            publication_date=publication_date or None,
            literary_type=literary_type,
            edition_count=edition_count,
        )


def _test_hardcover_connection(current_values: dict[str, Any] | None = None) -> dict[str, Any]:
    """Test the Hardcover API connection using current form values."""
    from shelfmark.core.config import config as app_config

    current_values = current_values or {}

    # Use current form values first, fall back to saved config
    raw_key = current_values.get("HARDCOVER_API_KEY") or app_config.get("HARDCOVER_API_KEY", "")
    api_key = _normalize_hardcover_api_key(raw_key)

    key_len = len(api_key) if api_key else 0
    logger.debug("Hardcover test: key length=%s", key_len)

    if not api_key:
        # Clear any stored connection metadata since there's no key
        _save_connected_user(None, None)
        return {"success": False, "message": "API key is required"}

    is_prefixed_key = api_key.startswith(HARDCOVER_API_KEY_PREFIX)
    if not is_prefixed_key and key_len < HARDCOVER_API_KEY_MIN_LENGTH:
        return {
            "success": False,
            "message": (
                f"API key seems too short ({key_len} chars). Expected a key starting "
                f"with {HARDCOVER_API_KEY_PREFIX} or {HARDCOVER_API_KEY_MIN_LENGTH}+ chars."
            ),
        }

    connection_result = {"success": False, "message": "API request failed - check your API key"}
    try:
        provider = HardcoverProvider(api_key=api_key)
        # Use the 'me' query to test connection (recommended by API docs)
        result = provider._execute_query("query { me { id, username } }", {})
        if result is not None:
            # Handle both single object and array response formats
            me_data = result.get("me", {})
            if isinstance(me_data, list) and me_data:
                me_data = me_data[0]
            user_id = (
                str(me_data.get("id"))
                if isinstance(me_data, dict) and me_data.get("id") is not None
                else None
            )
            username = (
                me_data.get("username", "Unknown") if isinstance(me_data, dict) else "Unknown"
            )

            # Save connected user metadata for persistent display + per-user list caching
            _save_connected_user(user_id, username)
            connection_result = {"success": True, "message": f"Connected as: {username}"}
        else:
            _save_connected_user(None, None)
    except (AttributeError, KeyError, requests.RequestException, TypeError, ValueError) as e:
        logger.exception("Hardcover connection test failed")
        _save_connected_user(None, None)
        return {"success": False, "message": f"Connection failed: {e!s}"}

    return connection_result


def _save_connected_user(user_id: str | None, username: str | None) -> None:
    """Save or clear connected user metadata in config."""
    from shelfmark.core.settings_registry import load_config_file, save_config_file

    config = load_config_file("hardcover")
    if user_id:
        config["_connected_user_id"] = user_id
    else:
        config.pop("_connected_user_id", None)

    if username:
        config["_connected_username"] = username
    else:
        config.pop("_connected_username", None)

    save_config_file("hardcover", config)


def _get_connected_username() -> str | None:
    """Get the stored connected username."""
    from shelfmark.core.settings_registry import load_config_file

    config = load_config_file("hardcover")
    return config.get("_connected_username")


def _get_connected_user_id() -> str | None:
    """Get the stored connected Hardcover user id."""
    from shelfmark.core.settings_registry import load_config_file

    config = load_config_file("hardcover")
    value = config.get("_connected_user_id")
    return str(value) if value is not None else None


# Hardcover sort options for settings UI
_HARDCOVER_SORT_OPTIONS = [
    {"value": "relevance", "label": "Most relevant"},
    {"value": "popularity", "label": "Most popular"},
    {"value": "rating", "label": "Highest rated"},
    {"value": "newest", "label": "Newest"},
    {"value": "oldest", "label": "Oldest"},
]


@register_settings("hardcover", "Hardcover", icon="book", order=51, group="metadata_providers")
def hardcover_settings() -> list[SettingsField]:
    """Hardcover metadata provider settings."""
    # Check for connected username to show status
    connected_user = _get_connected_username()
    test_button_description = (
        f"Connected as: {connected_user}" if connected_user else "Verify your API key works"
    )

    return [
        HeadingField(
            key="hardcover_heading",
            title="Hardcover",
            description="A modern book tracking and discovery platform with a comprehensive API.",
            link_url="https://hardcover.app",
            link_text="hardcover.app",
        ),
        CheckboxField(
            key="HARDCOVER_ENABLED",
            label="Enable Hardcover",
            description="Enable Hardcover as a metadata provider for book searches",
            default=False,
        ),
        PasswordField(
            key="HARDCOVER_API_KEY",
            # Sent only to a host fixed in code.
            bound_to=(),
            label="API Key",
            description="Get your API key from hardcover.app/account/api (starts with hc_pat_)",
            required=True,
        ),
        ActionButton(
            key="test_connection",
            sends=("HARDCOVER_API_KEY",),
            label="Test Connection",
            description=test_button_description,
            style="primary",
            callback=_test_hardcover_connection,
        ),
        SelectField(
            key="HARDCOVER_DEFAULT_SORT",
            label="Default Sort Order",
            description="Default sort order for Hardcover search results.",
            options=_HARDCOVER_SORT_OPTIONS,
            default="relevance",
        ),
        CheckboxField(
            key="HARDCOVER_EXCLUDE_COMPILATIONS",
            label="Exclude Compilations",
            description="Filter out compilations, anthologies, and omnibus editions from search results",
            default=False,
        ),
        CheckboxField(
            key="HARDCOVER_EXCLUDE_UNRELEASED",
            label="Exclude Unreleased Books",
            description="Filter out books with a release year in the future",
            default=False,
        ),
        CheckboxField(
            key="HARDCOVER_AUTO_REMOVE_ON_DOWNLOAD",
            label="Auto-Remove from List on Download",
            description="Automatically remove a book from the active Hardcover list when you download it",
            default=True,
        ),
    ]
