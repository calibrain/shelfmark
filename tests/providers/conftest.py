"""Shared fixtures for the provider tests."""

import json
import sys
import textwrap
from pathlib import Path

import pytest

from shelfmark import metadata_providers, release_sources
from shelfmark.core import settings_registry
from shelfmark.core.config import config
from shelfmark.providers import loader


@pytest.fixture(autouse=True)
def _isolated_registries():
    """Each test sees the built-in registries as they were, whatever it loads."""
    release_sources._ensure_builtin_sources_registered()
    config.get("DEBUG")
    registries = loader._registries()
    snapshots = [dict(registry) for registry in registries]
    yield
    loaded_a_provider = bool(loader._statuses)
    for registry, snapshot in zip(registries, snapshots, strict=True):
        registry.clear()
        registry.update(snapshot)
    for name in [n for n in sys.modules if n.startswith(loader.NAMESPACE)]:
        del sys.modules[name]
    loader._statuses.clear()
    loader._provider_source_names.clear()
    loader._placed_tabs.clear()
    if loaded_a_provider:
        config.refresh(force=True)


@pytest.fixture
def providers_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "providers"
    directory.mkdir()
    return directory


def write_provider(
    directory: Path,
    provider_id: str,
    code: str = "",
    *,
    manifest: dict | str | None = None,
    enabled: bool = True,
    extra_files: dict[str, str] | None = None,
) -> Path:
    """Create ``<directory>/<provider_id>/`` with a manifest and an ``__init__.py``."""
    folder = directory / provider_id
    folder.mkdir()
    if manifest is None:
        manifest = {
            "id": provider_id,
            "name": provider_id.title(),
            "version": "1.0.0",
            "provides": ["release_source"],
        }
    (folder / "provider.json").write_text(
        manifest if isinstance(manifest, str) else json.dumps(manifest)
    )
    (folder / "__init__.py").write_text(textwrap.dedent(code))
    for name, content in (extra_files or {}).items():
        (folder / name).write_text(textwrap.dedent(content))
    if enabled:
        state_path = directory / ".state.json"
        current = json.loads(state_path.read_text()) if state_path.exists() else {"enabled": []}
        current["enabled"].append(provider_id)
        state_path.write_text(json.dumps(current))
    return folder


SOURCE_CODE = """
    from shelfmark.plugin_api import (
        DownloadHandler,
        ReleaseSource,
        TextField,
        register_handler,
        register_settings,
        register_source,
    )

    @register_source("{name}")
    class Source(ReleaseSource):
        name = "{name}"
        display_name = "{name}"

        def search(self, book, plan, *, expand_search=False, content_type="ebook"):
            return []

        def is_available(self):
            return True

    @register_handler("{name}")
    class Handler(DownloadHandler):
        def download(self, task, cancel_flag, progress_callback, status_callback):
            return None

        def cancel(self, task_id):
            return False

    @register_settings("{name}_config", "{name}", order=47)
    def _fields():
        return [TextField(key="{name_upper}_URL", label="URL", default="")]
"""


def source_code(name: str) -> str:
    return textwrap.dedent(SOURCE_CODE.format(name=name, name_upper=name.upper()))


__all__ = [
    "SOURCE_CODE",
    "metadata_providers",
    "settings_registry",
    "source_code",
    "write_provider",
]
