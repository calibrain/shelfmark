"""Administrator-defined audiobook destinations; clients select IDs, never paths."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import shelfmark.core.config as core_config
from shelfmark.core.logger import setup_logger
from shelfmark.core.utils import is_audiobook

logger = setup_logger(__name__)

DESTINATION_ID_KEY = "audiobook_destination_id"


class AudiobookDestinationError(ValueError):
    """Invalid administrator configuration or unavailable user selection."""


def validate_audiobook_destinations(value: object) -> list[dict[str, str]]:
    """Validate and normalize the global destination table, including saved config."""
    if not isinstance(value, list):
        raise AudiobookDestinationError("Audiobook destinations must be a list.")
    destinations: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in value:
        if not isinstance(row, dict):
            raise AudiobookDestinationError(
                "Each audiobook destination must have an ID, name, and path."
            )
        fields = [row.get(key) for key in ("id", "name", "path")]
        if any(not isinstance(field, str) or not field.strip() for field in fields):
            raise AudiobookDestinationError(
                "Each audiobook destination must have an ID, name, and path."
            )
        destination_id, name, path = (str(field).strip() for field in fields)
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", destination_id):
            raise AudiobookDestinationError(
                "Audiobook destination IDs must be 1-64 letters, digits, underscores, or hyphens, starting with a letter or digit."
            )
        if destination_id in seen:
            raise AudiobookDestinationError("Audiobook destination IDs must be unique.")
        if "\0" in path or not Path(path).is_absolute():
            raise AudiobookDestinationError(
                "Audiobook destination paths must be absolute and contain no null characters."
            )
        seen.add(destination_id)
        destinations.append({"id": destination_id, "name": name, "path": path})
    return destinations


def get_audiobook_destinations() -> list[dict[str, str]]:
    """Return global destinations; user overrides must not expand this allowlist."""
    return validate_audiobook_destinations(core_config.config.get("AUDIOBOOK_DESTINATIONS", []))


def public_audiobook_destinations() -> list[dict[str, str]]:
    """Expose names and stable IDs without disclosing server paths."""
    try:
        rows = get_audiobook_destinations()
    except AudiobookDestinationError as exc:
        logger.warning("Ignoring invalid AUDIOBOOK_DESTINATIONS in public config: %s", exc)
        return []
    return [{"id": row["id"], "name": row["name"]} for row in rows]


def resolve_audiobook_destination(destination_id: object, content_type: str | None) -> Path | None:
    """Resolve an explicit selection, or return None for the existing default routing."""
    if destination_id is None or destination_id == "":
        return None
    if not isinstance(destination_id, str):
        raise AudiobookDestinationError("Audiobook destination ID must be a string.")
    if not is_audiobook(content_type):
        raise AudiobookDestinationError(
            "An audiobook destination can only be selected for audiobooks."
        )
    for row in get_audiobook_destinations():
        if row["id"] == destination_id:
            return Path(row["path"])
    raise AudiobookDestinationError(
        "The selected audiobook destination is no longer available. Choose a configured destination or the default."
    )


def inherit_audiobook_destination(
    release_data: dict[str, Any], book_data: dict[str, Any], content_type: str | None
) -> dict[str, Any]:
    """Carry a request's selection into a chosen release, allowing explicit overrides."""
    payload = dict(release_data)
    destination_id = payload.get(DESTINATION_ID_KEY, book_data.get(DESTINATION_ID_KEY))
    resolve_audiobook_destination(destination_id, content_type)
    if destination_id is not None:
        payload[DESTINATION_ID_KEY] = destination_id
        payload["content_type"] = content_type
    return payload
