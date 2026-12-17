"""Which providers an admin has turned on."""

import json
from typing import TYPE_CHECKING

from shelfmark.core.logger import setup_logger

if TYPE_CHECKING:
    from pathlib import Path

logger = setup_logger(__name__)

STATE_FILE = ".state.json"


def read_enabled(directory: Path) -> set[str]:
    """Ids of the providers turned on in ``<directory>/.state.json``.

    A provider is off until it is listed, so a missing, unreadable or malformed file means
    none are on.
    """
    path = directory / STATE_FILE
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return set()
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        logger.exception("Cannot read %s; treating every provider as off", path)
        return set()

    enabled = data.get("enabled") if isinstance(data, dict) else None
    if not isinstance(enabled, list):
        logger.warning("%s has no 'enabled' list; treating every provider as off", path)
        return set()
    return {item for item in enabled if isinstance(item, str)}
