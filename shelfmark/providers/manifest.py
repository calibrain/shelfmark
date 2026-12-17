"""Read and validate a provider's ``provider.json``."""

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from shelfmark.plugin_api import API_VERSION

if TYPE_CHECKING:
    from pathlib import Path

MANIFEST_FILE = "provider.json"
MANIFEST_VERSION = 1

# What a provider can add. Only used to label and filter it; the registries decide what is real.
PROVIDES = ("release_source", "metadata_provider")

_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


class ManifestError(ValueError):
    """A ``provider.json`` that cannot be used. The message is shown to the admin."""


@dataclass(frozen=True)
class ProviderManifest:
    """The validated contents of a provider's ``provider.json``."""

    id: str
    name: str
    version: str
    provides: tuple[str, ...]
    manifest_version: int = MANIFEST_VERSION
    api_version: int = 0
    description: str = ""
    author: str = ""
    homepage: str = ""
    languages: tuple[str, ...] = ()


def _text(data: dict[str, Any], key: str, *, required: bool = False) -> str:
    value = data.get(key)
    if value is None:
        if required:
            msg = f"{key!r} is required"
            raise ManifestError(msg)
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        msg = f"{key!r} must be a non-empty string" if required else f"{key!r} must be a string"
        raise ManifestError(msg)
    return value.strip()


def _integer(data: dict[str, Any], key: str, default: int) -> int:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        msg = f"{key!r} must be a whole number"
        raise ManifestError(msg)
    return value


def _string_list(data: dict[str, Any], key: str) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        msg = f"{key!r} must be a list of strings"
        raise ManifestError(msg)
    return tuple(value)


def parse_manifest(data: object, folder_name: str) -> ProviderManifest:
    """Validate parsed JSON as a manifest for the folder ``folder_name``."""
    if not isinstance(data, dict):
        msg = f"{MANIFEST_FILE} must be a JSON object"
        raise ManifestError(msg)

    manifest_version = _integer(data, "manifest_version", MANIFEST_VERSION)
    if manifest_version > MANIFEST_VERSION:
        msg = f"manifest_version {manifest_version} is newer than this Shelfmark understands"
        raise ManifestError(msg)

    api_version = _integer(data, "api_version", 0)
    if api_version > API_VERSION:
        msg = (
            f"needs plugin API {api_version}, this Shelfmark provides {API_VERSION}; "
            "update Shelfmark or use an older version of the provider"
        )
        raise ManifestError(msg)

    provider_id = _text(data, "id", required=True)
    if not _ID_PATTERN.match(provider_id):
        msg = "'id' must be 2 to 41 characters: a lowercase letter, then lowercase letters, digits or _"
        raise ManifestError(msg)
    if provider_id != folder_name:
        msg = f"'id' {provider_id!r} must equal the folder name {folder_name!r}"
        raise ManifestError(msg)

    provides = _string_list(data, "provides")
    unknown = sorted(set(provides) - set(PROVIDES))
    if not provides or unknown:
        msg = f"'provides' must list at least one of {', '.join(PROVIDES)}"
        if unknown:
            msg += f" (unknown: {', '.join(unknown)})"
        raise ManifestError(msg)

    return ProviderManifest(
        id=provider_id,
        name=_text(data, "name", required=True),
        version=_text(data, "version", required=True),
        provides=tuple(dict.fromkeys(provides)),
        manifest_version=manifest_version,
        api_version=api_version,
        description=_text(data, "description"),
        author=_text(data, "author"),
        homepage=_text(data, "homepage"),
        languages=_string_list(data, "languages"),
    )


def read_manifest(folder: Path) -> ProviderManifest:
    """Read and validate ``<folder>/provider.json``."""
    path = folder / MANIFEST_FILE
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        msg = f"{MANIFEST_FILE} not found"
        raise ManifestError(msg) from None
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"{MANIFEST_FILE} cannot be read: {exc}"
        raise ManifestError(msg) from exc
    except json.JSONDecodeError as exc:
        msg = f"{MANIFEST_FILE} is not valid JSON: {exc}"
        raise ManifestError(msg) from exc
    return parse_manifest(data, folder.name)
