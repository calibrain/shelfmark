"""Find provider folders, validate them and import the ones that are turned on.

A provider is code that runs in Shelfmark's process with its permissions. The loader cannot make
that safe. Its job is limited to keeping a broken or careless provider from taking the app with it:

- a provider that is off is not imported, so nothing it would register exists;
- an import that raises is logged and skipped, and what it had registered is rolled back;
- a provider may not replace anything already registered, built-in or from another provider.
"""

import sys
import types
from dataclasses import dataclass, field
from enum import StrEnum
from importlib import util
from typing import TYPE_CHECKING

from shelfmark import metadata_providers, release_sources
from shelfmark.core import settings_registry
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.providers.guard import guard_kwargs_factory, guard_metadata_provider
from shelfmark.providers.manifest import MANIFEST_FILE, ManifestError, read_manifest
from shelfmark.providers.state import read_enabled

if TYPE_CHECKING:
    from pathlib import Path

    from shelfmark.providers.manifest import ProviderManifest

logger = setup_logger(__name__)

NAMESPACE = "shelfmark_providers"
METADATA_GROUP = "metadata_providers"
FIRST_PROVIDER_TAB_ORDER = 60


class ProviderState(StrEnum):
    """What became of one provider folder at startup."""

    DISABLED = "disabled"
    LOADED = "loaded"
    FAILED = "failed"
    INVALID = "invalid"


@dataclass
class ProviderStatus:
    """One provider folder and what the loader did with it."""

    id: str
    path: str
    state: ProviderState
    manifest: ProviderManifest | None = None
    error: str | None = None
    release_sources: list[str] = field(default_factory=list)
    metadata_providers: list[str] = field(default_factory=list)
    settings_tabs: list[str] = field(default_factory=list)


_statuses: list[ProviderStatus] = []
_provider_source_names: set[str] = set()
_placed_tabs: list[str] = []


def get_statuses() -> list[ProviderStatus]:
    """Every provider folder found at startup, whatever became of it."""
    return list(_statuses)


def is_provider_source(name: str) -> bool:
    """Whether a registered release source came from a provider folder."""
    return name in _provider_source_names


def _registries() -> list[dict]:
    """Every registry a provider adds to, so a failed or overreaching load can be undone."""
    return [
        release_sources._SOURCES,
        release_sources._HANDLERS,
        metadata_providers._PROVIDERS,
        metadata_providers._PROVIDER_KWARGS_FACTORIES,
        settings_registry._SETTINGS_REGISTRY,
        settings_registry._GROUPS_REGISTRY,
        settings_registry._ON_SAVE_HANDLERS,
    ]


def _place_settings_tabs(manifest: ProviderManifest, tab_names: list[str]) -> None:
    """Put a provider's settings tabs after the built-in ones, in the section it belongs to."""
    metadata_only = manifest.provides == ("metadata_provider",)
    can_group = METADATA_GROUP in settings_registry._GROUPS_REGISTRY
    for name in tab_names:
        tab = settings_registry._SETTINGS_REGISTRY[name]
        if tab.group is None and metadata_only and can_group:
            tab.group = METADATA_GROUP
        tab.order = FIRST_PROVIDER_TAB_ORDER + len(_placed_tabs)
        _placed_tabs.append(name)


def _import(folder: Path, module_name: str) -> None:
    spec = util.spec_from_file_location(
        module_name,
        folder / "__init__.py",
        submodule_search_locations=[str(folder)],
    )
    if spec is None or spec.loader is None:
        msg = "__init__.py is not importable"
        raise ImportError(msg)
    module = util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)


def _new_keys(registry: dict, snapshot: dict) -> list[str]:
    return sorted(set(registry) - set(snapshot))


def _resolve_settings(tab_names: list[str]) -> None:
    """Evaluate every setting a provider registered, so one that cannot be read fails the load."""
    for name in tab_names:
        tab = settings_registry._SETTINGS_REGISTRY[name]
        for settings_field in settings_registry.iter_value_fields(tab):
            settings_registry.get_setting_value(settings_field, name)


def _sync_settings_env(tab_names: list[str]) -> None:
    """Persist the environment values of a provider's settings, as is done for the built-in ones."""
    for name in tab_names:
        try:
            settings_registry.sync_tab_env_to_config(settings_registry._SETTINGS_REGISTRY[name])
        except Exception:
            logger.exception("Cannot sync the environment values of the %s settings", name)


def _load_one(folder: Path, manifest: ProviderManifest) -> ProviderStatus:
    status = ProviderStatus(
        id=manifest.id, path=str(folder), state=ProviderState.FAILED, manifest=manifest
    )
    module_name = f"{NAMESPACE}.{manifest.id}"
    registries = _registries()
    before = [dict(registry) for registry in registries]
    placed_before = list(_placed_tabs)
    source_names_before = set(_provider_source_names)

    def roll_back() -> None:
        for registry, snapshot in zip(registries, before, strict=True):
            registry.clear()
            registry.update(snapshot)
        _placed_tabs[:] = placed_before
        _provider_source_names.intersection_update(source_names_before)
        for name in [n for n in sys.modules if n == module_name or n.startswith(module_name + ".")]:
            del sys.modules[name]

    try:
        _import(folder, module_name)
        replaced = sorted(
            str(key)
            for registry, snapshot in zip(registries, before, strict=True)
            for key, value in snapshot.items()
            if registry.get(key) is not value
        )
        if replaced:
            msg = f"tried to replace already registered {', '.join(replaced)}"
            raise RuntimeError(msg)  # noqa: TRY301
        without_handler = set(_new_keys(release_sources._SOURCES, before[0])) - set(
            _new_keys(release_sources._HANDLERS, before[1])
        )
        if without_handler:
            msg = f"registers release source {', '.join(sorted(without_handler))} without a download handler"
            raise RuntimeError(msg)  # noqa: TRY301
        status.release_sources = _new_keys(release_sources._SOURCES, before[0])
        status.metadata_providers = _new_keys(metadata_providers._PROVIDERS, before[2])
        status.settings_tabs = _new_keys(settings_registry._SETTINGS_REGISTRY, before[4])
        _place_settings_tabs(manifest, status.settings_tabs)
        _resolve_settings(status.settings_tabs)
        _provider_source_names.update(status.release_sources)
        for provider_name in status.metadata_providers:
            guard_metadata_provider(provider_name, metadata_providers._PROVIDERS[provider_name])
            factory = metadata_providers._PROVIDER_KWARGS_FACTORIES.get(provider_name)
            if factory is not None:
                metadata_providers._PROVIDER_KWARGS_FACTORIES[provider_name] = guard_kwargs_factory(
                    provider_name, factory
                )
    except Exception as exc:
        roll_back()
        status.release_sources = []
        status.metadata_providers = []
        status.settings_tabs = []
        status.error = f"{type(exc).__name__}: {exc}"
        logger.exception("Provider %s failed to load and was skipped", manifest.id)
        return status

    status.state = ProviderState.LOADED
    _sync_settings_env(status.settings_tabs)

    if not status.release_sources and not status.metadata_providers:
        logger.warning(
            "Provider %s loaded but registered no source or metadata provider", manifest.id
        )
    logger.info(
        "Loaded provider %s %s (sources: %s; metadata: %s)",
        manifest.id,
        manifest.version,
        ", ".join(status.release_sources) or "-",
        ", ".join(status.metadata_providers) or "-",
    )
    return status


def _candidates(directory: Path) -> list[Path]:
    """Folders directly inside ``directory`` that could be a provider, in a stable order."""
    found = []
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith(("_", ".")) or not entry.is_dir():
            continue
        if not (entry / MANIFEST_FILE).is_file():
            logger.warning("Ignoring %s: it has no %s", entry, MANIFEST_FILE)
            continue
        found.append(entry)
    return found


def load_providers(directory: Path) -> None:
    """Scan ``directory`` and import every provider that is turned on."""
    _statuses.clear()
    _provider_source_names.clear()
    _placed_tabs.clear()
    try:
        is_dir = directory.is_dir()
    except OSError:
        is_dir = False
    if not is_dir:
        return

    try:
        folders = _candidates(directory)
    except OSError:
        logger.exception("Cannot read the providers folder %s", directory)
        return
    if not folders:
        return

    enabled = read_enabled(directory)
    sys.modules.setdefault(NAMESPACE, types.ModuleType(NAMESPACE))
    sys.modules[NAMESPACE].__path__ = []
    warned = False

    for folder in folders:
        try:
            manifest = read_manifest(folder)
        except ManifestError as exc:
            logger.warning("Provider %s is invalid: %s", folder.name, exc)
            _statuses.append(
                ProviderStatus(
                    id=folder.name, path=str(folder), state=ProviderState.INVALID, error=str(exc)
                )
            )
            continue

        if manifest.id not in enabled:
            logger.info("Provider %s %s is off", manifest.id, manifest.version)
            _statuses.append(
                ProviderStatus(
                    id=manifest.id,
                    path=str(folder),
                    state=ProviderState.DISABLED,
                    manifest=manifest,
                )
            )
            continue

        if not warned:
            logger.warning(
                "Loading providers from %s. They are not reviewed and run with Shelfmark's "
                "permissions.",
                directory,
            )
            warned = True
        _statuses.append(_load_one(folder, manifest))

    if any(status.state is ProviderState.LOADED for status in _statuses):
        try:
            config.refresh(force=True)
        except Exception:
            logger.exception("Cannot refresh the settings after loading providers")
