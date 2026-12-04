"""The title MyAnonamouse is searched by.

MAM requires every query word to match its catalogue, so a word the tracker does not
have turns a book it holds into zero results, and metadata providers put words in the
title that MAM's own titles leave out: a series prefix and a volume number. Hardcover's
"Magic: The Gathering - Ravnica - War of the Spark: 1" finds nothing on MAM, where the
book is "War of the Spark: Ravnica"; "War of the Spark" finds it.
"""

from __future__ import annotations

import re

from shelfmark.core.text_match import is_genre_descriptor
from shelfmark.release_sources.prowlarr.mam import prowlarr_search_text

_SERIES_WORD = r"(?:book|vol(?:ume)?|part|no)\.?"
_NUMBER = r"\d+(?:\.\d+)?"
# A bare four-digit year is part of the title: "Best American Short Stories, 2019".
_BARE_NUMBER = rf"(?!(?:1[5-9]|20)\d\d\b){_NUMBER}"
_VOLUME = rf"(?:(?:{_SERIES_WORD}\s*|\#\s*){_NUMBER}|{_BARE_NUMBER})"

# Only a number set off from the title counts: "Fahrenheit 451" and "Catch-22" keep theirs.
_SERIES_NUMBER = re.compile(
    rf"""(?ix)
    (?:
        \s+[-\u2013\u2014]\s+{_VOLUME}
      | \s*[:,]\s*{_VOLUME}
      | \s*[(\[]\s*{_VOLUME}\s*[)\]]
      | \s*\#\s*{_NUMBER}
      | \s+(?:book|vol(?:ume)?)\.?\s*{_NUMBER}
    )\s*$
    """
)
# Spaced dashes only, so hyphenated words survive.
_SEGMENT_SEPARATOR = re.compile(r"\s+[-–—]\s+")
_SERIES_PREFIX_SEPARATOR = r"\s*(?::|\s[-–—])\s*"


def _last_segment(title: str) -> str:
    return _SEGMENT_SEPARATOR.split(title)[-1].strip()


def _without_subtitle(title: str) -> str:
    """The title without a colon subtitle in its last dash segment."""
    separators = list(_SEGMENT_SEPARATOR.finditer(title))
    start = separators[-1].end() if separators else 0
    colon = title.find(":", start)
    return title[:colon].strip() if colon > start else title


def core_title(title: str, series_name: str | None = None) -> str:
    """The title without its series prefix, trailing series number or genre subtitle.

    Only a title that starts with its series is cut down to its last dash segment:
    "Magic: The Gathering - Ravnica - War of the Spark" is "War of the Spark" in the
    "Magic: The Gathering" series. Without that, the dash may set off a subtitle, and
    "The Hobbit - Or There and Back Again" keeps both parts.

    Returns the input unchanged when stripping would leave nothing.
    """
    original = " ".join(title.split())
    stripped = original
    in_series = False
    if series_name:
        series = re.escape(" ".join(series_name.split()))
        stripped, in_series = re.subn(rf"(?i)^{series}{_SERIES_PREFIX_SEPARATOR}", "", stripped)
    # Trailing volume numbers and genre subtitles, in any order, before picking the last
    # segment: "Dune - Book 1 - A Novel" and "Dune - A Novel - #1" are both "Dune".
    while True:
        trimmed = _SERIES_NUMBER.sub("", stripped)
        separators = list(_SEGMENT_SEPARATOR.finditer(trimmed))
        if separators and is_genre_descriptor(trimmed[separators[-1].end() :]):
            trimmed = trimmed[: separators[-1].start()]
        if trimmed == stripped:
            break
        stripped = trimmed
    if in_series:
        stripped = _last_segment(stripped)
    return stripped.strip() or original


def mam_fallback_queries(
    title: str,
    isbns: list[str],
    *,
    series_name: str | None = None,
    already_sent: list[str] | None = None,
) -> list[str]:
    """Looser MAM queries to try, in order, once the first ones found nothing.

    The title without its subtitle, then its last dash segment (the title itself when
    the series was not recognised in front of it), then one ISBN. Each is another MAM
    request, and Prowlarr backs an indexer off after repeated failures, so the list
    stays short.
    Queries are compared as Prowlarr sends them, so punctuation alone never makes
    a query new.
    """
    core = core_title(title, series_name)
    candidates = [_without_subtitle(core), _without_subtitle(_last_segment(core))]
    if isbns:
        candidates.append(isbns[0])

    sent = {prowlarr_search_text(q).lower() for q in already_sent or []}
    queries: list[str] = []
    for query in candidates:
        key = prowlarr_search_text(query).lower()
        if key and key not in sent:
            sent.add(key)
            queries.append(query)
    return queries
