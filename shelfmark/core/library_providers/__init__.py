"""Library ownership providers.

Each provider indexes one library the user already owns into matchable
``LibraryEntry`` rows. ``shelfmark.core.library_index`` caches those rows per provider
and answers whether a requested book is already on the shelf.

Adding a library
================

A provider is a module in this package with a class that has the :class:`LibraryProvider`
shape, plus one line in :func:`all_providers`. Nothing above that function knows which
libraries exist. Calibre (``calibre.py``) and Audiobookshelf (``audiobookshelf.py``) are
the two to copy from.

What the class supplies
-----------------------

``name``
    A short, lower case, stable id. It is the cache key and the name the Test button
    passes to ``library_index.test_connection``, so it must be unique and must not change.
``display_name``
    What a person reads in logs and messages.
``content_types``
    The formats the library holds: ``"ebook"``, ``"audiobook"`` or both. A lookup only
    consults providers that hold the content type being asked about.
``__init__(overrides=None)``
    ``overrides`` are the unsaved values of the settings form. Read every setting through
    :func:`setting` with them, never straight from the config, so the Test button works
    before Save.
``is_enabled()``
    True only when the user turned the check on and the settings it needs are filled in.
    A library is off by default.
``describe()``
    Where the library is, for log lines and Test button messages. It must not contain a
    token or a password.
``fingerprint()``
    A cheap value that changes when the library changes (Calibre uses the file mtime), or
    ``None`` when there is no such thing. A changed fingerprint re-indexes ahead of the
    ten minute cache; ``None`` leaves it to the cache alone.
``fetch_entries()``
    Reads the whole library and returns one :class:`LibraryEntry` per item.

What an entry carries
---------------------

* ``tokens``, ``title_tokens`` and ``context_tokens`` from ``text_match.tokens``. Title
  words go in ``title_tokens``; the series and author words that shelf titles often bake in
  ("Alex Cross 25: Cross Kill") go in ``context_tokens``; ``tokens`` is the union. The matcher
  uses the split to tell "the shelf title says more than the search did" from "the shelf entry
  merely has an author".
* ``isbns`` in every form ``text_match.isbn_variants`` gives, ``asins`` upper cased, and
  ``external_ids`` as ``(metadata provider name, id)`` pairs such as ``("hardcover", "446681")``.
  An identifier match beats a title match, so fill them in whenever the library has them.
* ``item_id``, ``title`` and ``author`` as the library shows them. The ownership check never
  reads these, but the cross-format markers use them to name each copy of a work held in
  both libraries.
* ``series_name`` and ``series_index`` only for an item that is filed under a series. The
  series-gap report reads them, and a position without a series means nothing.
* ``tags`` only if the library keeps free-form tags and something reads them. Behaviour that
  only one library has, such as Audiobookshelf's tag writes, stays in that library's module.

Failures
--------

An empty list is a valid answer ("this library is empty"), so a read that fails or comes back
short must raise instead of returning what it got. ``library_index`` treats any exception as a
failed read: badges fail open (the last good index keeps answering, or nothing counts as
owned), while the Hardcover sync and automatic downloads fail closed, so a library that cannot
be read never makes every book look missing and gets them downloaded again. Audiobookshelf
raises when the server reports items it then lists none of; copy that kind of check for any
library that pages or reports a total.

Settings and secrets
--------------------

Until providers declare their own settings, a new library also needs these, written by hand:

* its fields, enable switch and Test button in ``shelfmark/config/settings.py``, with the
  Test callback calling ``library_index.test_connection(name, current_values)``;
* every password or token field classified in ``shelfmark/core/action_secrets.py``, paired
  with the address field it must not outlive. A test fails until every password field on a
  tab with a Test button is classified, and the pairing is what stops a request that changes
  the address and leaves the secret blank from sending the stored secret to the new host;
* a section in ``docs/library-check.md`` and the new variables in
  ``docs/environment-variables.md``.

Tests
-----

Follow ``tests/core/test_library_provider_calibre.py`` and
``tests/core/test_library_provider_audiobookshelf.py``: entries read from a fixture, the
failure paths (missing file or short read raises), the Test action using form values, and
the matching it enables through ``library_index``. ``tests/core/test_library_provider_contract.py``
checks the shape every provider in :func:`all_providers` must have.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class LibraryEntry:
    """Normalized, matchable representation of one library item."""

    tokens: frozenset[str]
    isbns: frozenset[str]
    asins: frozenset[str]
    # (metadata provider name, id in that provider) pairs, e.g. ("hardcover", "446681").
    external_ids: frozenset[tuple[str, str]] = frozenset()
    # Title tokens alone, without the author and series that `tokens` also carries.
    # The matcher needs them to tell "the shelf title says more than the search did"
    # from "the shelf entry merely has an author", which decides whether a shorter
    # search title is the same book or a different one in the same series.
    title_tokens: frozenset[str] = frozenset()
    # Series and author words. Shelf titles often bake these in ("Alex Cross 25:
    # Cross Kill"), so the matcher must not read them as naming a different work.
    context_tokens: frozenset[str] = frozenset()
    # The item's id in its own library (a Calibre book id, an Audiobookshelf item id)
    # and the title as the library shows it. The cross-format markers use them to name
    # each copy of a work held in both libraries and to address the write back. The
    # ownership check reads only the title, for the volume numbers and set words in it.
    item_id: str = ""
    title: str = ""
    # The first author as the library shows it, None when it shows none. The
    # cross-format markers name each copy by it; the series-gap report uses it to
    # find the series on Hardcover.
    author: str | None = None
    # Free-form tags the library keeps on the item. Audiobookshelf fills these; the
    # cross-format markers read them to tell their own tag from everyone else's.
    tags: frozenset[str] = frozenset()
    # The library's own series name and position, as entered there, for the series-gap
    # report and for matching a searched title that ends in "Series, Book N". None when
    # the item is not filed under a series or has no position.
    series_name: str | None = None
    series_index: float | None = None


class LibraryProvider(Protocol):
    """One owned-book library the ownership check can consult."""

    name: str
    display_name: str
    content_types: frozenset[str]

    def is_enabled(self) -> bool: ...

    def fetch_entries(self) -> list[LibraryEntry]: ...

    def describe(self) -> str: ...

    def fingerprint(self) -> object | None:
        """Cheap change token (e.g. a file mtime); None when the library has none."""
        ...


def setting(
    config: Any, key: str, default: object = "", overrides: Mapping[str, Any] | None = None
) -> object:
    """Read ``key`` from ``config``, preferring a non-empty unsaved form value in ``overrides``."""
    if overrides:
        value = overrides.get(key)
        if value not in (None, ""):
            return value
    return config.get(key, default)


def all_providers(overrides: Mapping[str, Any] | None = None) -> list[LibraryProvider]:
    """Concrete providers, in a fixed order. ``overrides`` are unsaved form values.

    Adding a library means writing a module with the :class:`LibraryProvider` shape and
    listing it here. Nothing above this function knows which libraries exist.
    """
    from shelfmark.core.library_providers.audiobookshelf import AudiobookshelfLibrary
    from shelfmark.core.library_providers.calibre import CalibreLibrary

    return [CalibreLibrary(overrides), AudiobookshelfLibrary(overrides)]
