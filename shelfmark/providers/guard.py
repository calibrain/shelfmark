"""Keep an unexpected error from a provider's metadata provider from escaping as a bare 500."""

import sqlite3
from functools import wraps
from typing import TYPE_CHECKING, Any

from shelfmark.core.logger import setup_logger

if TYPE_CHECKING:
    from collections.abc import Callable

    from shelfmark.metadata_providers import MetadataProvider

logger = setup_logger(__name__)

_HANDLED_BY_ROUTES = (
    NotImplementedError,
    ValueError,
    OSError,
    TypeError,
    RuntimeError,
    sqlite3.Error,
)
_METHODS = (
    "__init__",
    "search",
    "search_paginated",
    "get_book",
    "search_by_isbn",
    "is_available",
    "get_search_field_options",
    "get_book_targets",
    "get_book_targets_batch",
    "set_book_target_state",
)


def _guarded(name: str, call: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(call)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return call(*args, **kwargs)
        except _HANDLED_BY_ROUTES:
            raise
        except Exception as exc:
            logger.exception("Metadata provider %s failed in %s", name, call.__name__)
            msg = f"Metadata provider {name} failed ({type(exc).__name__})"
            raise RuntimeError(msg) from exc

    return wrapper


def guard_metadata_provider(name: str, provider: type[MetadataProvider]) -> None:
    """Make every error ``provider`` raises one of the kinds the metadata routes already handle."""
    for method in _METHODS:
        call = getattr(provider, method, None)
        if call is not None:
            setattr(provider, method, _guarded(name, call))


def guard_kwargs_factory(
    name: str, factory: Callable[[], dict[str, Any]]
) -> Callable[[], dict[str, Any]]:
    """The same for the function that builds a provider's constructor arguments."""
    return _guarded(name, factory)
