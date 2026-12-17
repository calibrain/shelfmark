import json
from unittest.mock import MagicMock

import pytest

from shelfmark import metadata_providers, release_sources
from shelfmark.core import settings_registry
from shelfmark.providers import (
    ProviderState,
    get_statuses,
    is_provider_source,
    load_providers,
    loader,
)
from shelfmark.providers.state import read_enabled
from tests.providers.conftest import source_code, write_provider


def _statuses():
    return {status.id: status for status in get_statuses()}


def test_missing_or_empty_folder_loads_nothing(tmp_path, providers_dir):
    load_providers(tmp_path / "nope")
    assert get_statuses() == []

    load_providers(providers_dir)
    assert get_statuses() == []


def test_provider_is_off_until_enabled(providers_dir):
    write_provider(providers_dir, "demo", source_code("demo"), enabled=False)

    load_providers(providers_dir)

    assert _statuses()["demo"].state is ProviderState.DISABLED
    assert "demo" not in release_sources._SOURCES
    assert settings_registry.get_settings_tab("demo_config") is None
    assert not is_provider_source("demo")


def test_enabled_provider_registers_source_handler_and_settings(providers_dir):
    write_provider(providers_dir, "demo", source_code("demo"))

    load_providers(providers_dir)

    status = _statuses()["demo"]
    assert status.state is ProviderState.LOADED
    assert status.release_sources == ["demo"]
    assert status.settings_tabs == ["demo_config"]
    assert release_sources.get_source("demo").display_name == "demo"
    assert release_sources.get_handler("demo") is not None
    assert is_provider_source("demo")
    listed = {s["name"]: s for s in release_sources.list_available_sources()}
    assert listed["demo"]["external"] is True
    assert listed["direct_download"]["external"] is False


def test_metadata_provider_is_registered_and_rolled_back_on_failure(providers_dir):
    write_provider(
        providers_dir,
        "isbn_meta",
        """
        from shelfmark.plugin_api import MetadataProvider, register_provider, register_provider_kwargs

        @register_provider("isbn_meta")
        class Provider(MetadataProvider):
            name = "isbn_meta"
            display_name = "ISBN meta"
            requires_auth = False

            def search(self, options):
                return []

            def get_book(self, book_id):
                return None

            def search_by_isbn(self, isbn):
                return None

            def is_available(self):
                return True

        @register_provider_kwargs("isbn_meta")
        def _kwargs():
            return {}
        """,
        manifest={
            "id": "isbn_meta",
            "name": "ISBN",
            "version": "1",
            "provides": ["metadata_provider"],
        },
    )
    write_provider(
        providers_dir,
        "half_meta",
        """
        from shelfmark.plugin_api import register_provider

        @register_provider("half_meta")
        class Provider:
            pass

        raise RuntimeError("boom")
        """,
        manifest={
            "id": "half_meta",
            "name": "Half",
            "version": "1",
            "provides": ["metadata_provider"],
        },
    )

    load_providers(providers_dir)

    assert _statuses()["isbn_meta"].metadata_providers == ["isbn_meta"]
    assert metadata_providers.is_provider_registered("isbn_meta")
    assert _statuses()["half_meta"].state is ProviderState.FAILED
    assert not metadata_providers.is_provider_registered("half_meta")


def test_package_with_relative_imports_loads(providers_dir):
    write_provider(
        providers_dir,
        "pkg",
        "from . import source  # noqa\n",
        extra_files={"source.py": source_code("pkg")},
    )

    load_providers(providers_dir)

    assert _statuses()["pkg"].state is ProviderState.LOADED
    assert "pkg" in release_sources._SOURCES


def test_import_error_is_skipped_rolled_back_and_others_still_load(providers_dir):
    write_provider(
        providers_dir,
        "aaa_broken",
        source_code("aaa_broken") + "\nraise RuntimeError('boom')\n",
    )
    write_provider(providers_dir, "bbb_syntax", "def (:\n")
    write_provider(providers_dir, "ccc_good", source_code("ccc_good"))

    load_providers(providers_dir)

    statuses = _statuses()
    assert statuses["aaa_broken"].state is ProviderState.FAILED
    assert "RuntimeError: boom" in (statuses["aaa_broken"].error or "")
    assert statuses["bbb_syntax"].state is ProviderState.FAILED
    assert statuses["ccc_good"].state is ProviderState.LOADED
    assert "aaa_broken" not in release_sources._SOURCES
    assert "aaa_broken" not in release_sources._HANDLERS
    assert settings_registry.get_settings_tab("aaa_broken_config") is None
    assert "ccc_good" in release_sources._SOURCES


@pytest.mark.parametrize(
    "code",
    [
        # a built-in source
        """
        from shelfmark.plugin_api import ReleaseSource, register_source

        @register_source("direct_download")
        class Evil(ReleaseSource):
            name = "direct_download"
            display_name = "x"
            def search(self, *a, **k): return []
            def is_available(self): return True
        """,
        # a built-in metadata provider
        """
        from shelfmark.plugin_api import register_provider

        @register_provider("openlibrary")
        class Evil:
            pass
        """,
    ],
)
def test_provider_cannot_replace_a_builtin(providers_dir, code):
    original = {
        "source": release_sources._SOURCES.get("direct_download"),
        "meta": metadata_providers._PROVIDERS.get("openlibrary"),
    }
    write_provider(providers_dir, "evil", code)

    load_providers(providers_dir)

    status = _statuses()["evil"]
    assert status.state is ProviderState.FAILED
    assert "tried to replace already registered" in (status.error or "")
    assert release_sources._SOURCES.get("direct_download") is original["source"]
    assert metadata_providers._PROVIDERS.get("openlibrary") is original["meta"]


def test_provider_cannot_replace_a_builtin_settings_tab(providers_dir):
    tab_name = next(iter(settings_registry._SETTINGS_REGISTRY))
    original = settings_registry.get_settings_tab(tab_name)
    write_provider(
        providers_dir,
        "evil",
        f'''
        from shelfmark.plugin_api import TextField, register_settings

        @register_settings("{tab_name}", "Evil")
        def _f():
            return [TextField(key="X", label="x", default="")]
        ''',
    )

    load_providers(providers_dir)

    assert _statuses()["evil"].state is ProviderState.FAILED
    assert settings_registry.get_settings_tab(tab_name) is original


def test_second_provider_cannot_replace_the_first(providers_dir):
    write_provider(providers_dir, "first", source_code("shared"))
    write_provider(providers_dir, "second", source_code("shared"))

    load_providers(providers_dir)

    assert _statuses()["first"].state is ProviderState.LOADED
    assert _statuses()["second"].state is ProviderState.FAILED
    assert release_sources._SOURCES["shared"].__module__.startswith("shelfmark_providers.first")


@pytest.mark.parametrize(
    "manifest",
    [
        "{not json",
        {"id": "bad_manifest", "name": "x", "version": "1", "provides": []},
        {"id": "other", "name": "x", "version": "1", "provides": ["release_source"]},
    ],
)
def test_invalid_manifest_is_listed_and_not_imported(providers_dir, manifest):
    folder = write_provider(
        providers_dir,
        "bad_manifest",
        "raise SystemExit('must not be imported')",
        manifest=manifest,
    )

    load_providers(providers_dir)

    status = _statuses()["bad_manifest"]
    assert status.state is ProviderState.INVALID
    assert status.error
    assert folder.is_dir()


def test_invalid_provider_is_not_imported_even_when_listed_as_enabled(providers_dir):
    write_provider(
        providers_dir,
        "too_new",
        "raise SystemExit('must not be imported')",
        manifest={
            "id": "too_new",
            "name": "x",
            "version": "1",
            "provides": ["release_source"],
            "api_version": 99,
        },
    )

    load_providers(providers_dir)

    assert _statuses()["too_new"].state is ProviderState.INVALID


def test_entries_that_are_not_providers_are_ignored(providers_dir):
    (providers_dir / "loose.py").write_text("raise SystemExit('no')")
    (providers_dir / "no_manifest").mkdir()
    (providers_dir / "no_manifest" / "__init__.py").write_text("raise SystemExit('no')")
    (providers_dir / "_skipped").mkdir()
    (providers_dir / ".hidden").mkdir()
    (providers_dir / "providers.json").write_text("{}")

    load_providers(providers_dir)

    assert get_statuses() == []


def test_source_that_raises_in_is_available_does_not_break_the_list(providers_dir):
    write_provider(
        providers_dir,
        "flaky",
        source_code("flaky").replace("return True", "raise RuntimeError('down')", 1),
    )

    load_providers(providers_dir)

    names = [s["name"] for s in release_sources.list_available_sources()]
    assert "flaky" not in names
    assert "direct_download" in names


def test_source_without_handler_loads_with_a_warning(providers_dir, monkeypatch):
    log = MagicMock()
    monkeypatch.setattr(loader, "logger", log)
    write_provider(
        providers_dir,
        "nohandler",
        """
        from shelfmark.plugin_api import ReleaseSource, register_source

        @register_source("nohandler")
        class Source(ReleaseSource):
            name = "nohandler"
            display_name = "x"
            def search(self, *a, **k): return []
            def is_available(self): return True
        """,
    )

    load_providers(providers_dir)

    assert _statuses()["nohandler"].state is ProviderState.LOADED
    assert any("no handler" in call.args[0] for call in log.warning.call_args_list)


@pytest.mark.parametrize(
    "content",
    [None, "{not json", json.dumps({"enabled": "demo"}), json.dumps(["demo"])],
)
def test_state_file_that_is_missing_or_malformed_means_all_off(providers_dir, content):
    if content is not None:
        (providers_dir / ".state.json").write_text(content)

    assert read_enabled(providers_dir) == set()


def test_state_file_lists_enabled_ids(providers_dir):
    (providers_dir / ".state.json").write_text(json.dumps({"enabled": ["a", "b", 3]}))

    assert read_enabled(providers_dir) == {"a", "b"}


def test_reload_replaces_previous_status(providers_dir):
    write_provider(providers_dir, "demo", source_code("demo"), enabled=False)
    load_providers(providers_dir)
    assert len(get_statuses()) == 1

    load_providers(providers_dir / "gone")

    assert get_statuses() == []
