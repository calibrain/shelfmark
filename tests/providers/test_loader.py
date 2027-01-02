import json

import pytest

from shelfmark import metadata_providers, release_sources
from shelfmark.core import settings_registry
from shelfmark.core.config import config
from shelfmark.providers import (
    ProviderState,
    get_statuses,
    is_provider_source,
    load_providers,
)
from shelfmark.providers.loader import FIRST_PROVIDER_TAB_ORDER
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


def test_saved_provider_settings_are_readable_once_it_is_loaded(
    monkeypatch, tmp_path, providers_dir
):
    monkeypatch.setattr(settings_registry, "_get_config_dir", lambda: tmp_path)
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins" / "demo_config.json").write_text(json.dumps({"DEMO_URL": "http://saved"}))
    write_provider(providers_dir, "demo", source_code("demo"))
    config.refresh(force=True)
    assert config.get("DEMO_URL") is None

    load_providers(providers_dir)

    assert config.get("DEMO_URL") == "http://saved"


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
        """
        from shelfmark.plugin_api import ReleaseSource, register_source

        @register_source("direct_download")
        class Evil(ReleaseSource):
            name = "direct_download"
            display_name = "x"
            def search(self, *a, **k): return []
            def is_available(self): return True
        """,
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


def test_source_without_handler_is_rejected(providers_dir):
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

    status = _statuses()["nohandler"]
    assert status.state is ProviderState.FAILED
    assert "without a download handler" in (status.error or "")
    assert "nohandler" not in release_sources._SOURCES
    assert not is_provider_source("nohandler")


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


TAB_CODE = """
from shelfmark.plugin_api import TextField, register_settings

@register_settings("{tab}", "{tab}", order={order}{group})
def _fields():
    return [TextField(key="{tab}_X", label="x", default="")]
"""


def _tab_provider(providers_dir, provider_id, tab, *, provides, order=47, group=None):
    write_provider(
        providers_dir,
        provider_id,
        TAB_CODE.format(tab=tab, order=order, group=f', group="{group}"' if group else ""),
        manifest={"id": provider_id, "name": provider_id, "version": "1", "provides": provides},
    )


@pytest.fixture
def metadata_group():
    settings_registry.register_group("metadata_providers", "Metadata Providers", order=12)


def test_a_metadata_providers_tab_goes_in_the_metadata_group(providers_dir, metadata_group):
    _tab_provider(providers_dir, "meta", "meta_config", provides=["metadata_provider"])

    load_providers(providers_dir)

    tab = settings_registry.get_settings_tab("meta_config")
    assert tab is not None
    assert tab.group == "metadata_providers"


def test_a_sources_tab_stays_among_the_release_sources(providers_dir, metadata_group):
    _tab_provider(providers_dir, "src", "src_config", provides=["release_source"])

    load_providers(providers_dir)

    tab = settings_registry.get_settings_tab("src_config")
    assert tab is not None
    assert tab.group is None


def test_a_provider_with_both_kinds_is_left_among_the_release_sources(
    providers_dir, metadata_group
):
    _tab_provider(
        providers_dir, "both", "both_config", provides=["release_source", "metadata_provider"]
    )

    load_providers(providers_dir)

    tab = settings_registry.get_settings_tab("both_config")
    assert tab is not None
    assert tab.group is None


def test_a_group_the_provider_chose_is_kept(providers_dir, metadata_group):
    settings_registry.register_group("mine", "Mine")
    _tab_provider(
        providers_dir, "pick", "pick_config", provides=["metadata_provider"], group="mine"
    )

    load_providers(providers_dir)

    tab = settings_registry.get_settings_tab("pick_config")
    assert tab is not None
    assert tab.group == "mine"


def test_the_metadata_group_is_not_used_when_it_does_not_exist(monkeypatch, providers_dir):
    monkeypatch.delitem(settings_registry._GROUPS_REGISTRY, "metadata_providers", raising=False)
    _tab_provider(providers_dir, "meta", "meta_config", provides=["metadata_provider"])

    load_providers(providers_dir)

    tab = settings_registry.get_settings_tab("meta_config")
    assert tab is not None
    assert tab.group is None


def test_provider_tabs_come_after_the_built_in_ones_in_provider_order(
    providers_dir, metadata_group
):
    _tab_provider(providers_dir, "b_src", "b_config", provides=["release_source"], order=1)
    _tab_provider(providers_dir, "a_meta", "a_config", provides=["metadata_provider"], order=2)
    _tab_provider(providers_dir, "c_src", "c_config", provides=["release_source"], order=500)

    load_providers(providers_dir)

    orders = {
        name: settings_registry.get_settings_tab(name).order
        for name in ("a_config", "b_config", "c_config")
    }
    assert orders == {"a_config": 60, "b_config": 61, "c_config": 62}


def test_every_built_in_source_and_metadata_tab_sorts_before_a_provider_tab():
    built_in = {
        "audiobookbay_config",
        "libgen_config",
        "webshare_config",
        "slskd_config",
        "irc_config",
        "prowlarr_config",
        "jackett_config",
        "newznab_config",
        "hardcover",
        "openlibrary",
        "googlebooks",
        "moly",
        "dnb",
        "databazeknih",
    }
    present = [t for t in settings_registry.get_all_settings_tabs() if t.name in built_in]

    assert present
    assert max(t.order for t in present) < FIRST_PROVIDER_TAB_ORDER


def test_a_metadata_registration_that_cannot_be_guarded_is_rolled_back_and_the_rest_load(
    providers_dir,
):
    write_provider(
        providers_dir,
        "bad_meta",
        """
        from shelfmark.plugin_api import register_provider

        register_provider("bad_meta")(int)
        """,
        manifest={
            "id": "bad_meta",
            "name": "Bad",
            "version": "1",
            "provides": ["metadata_provider"],
        },
    )
    write_provider(providers_dir, "good", source_code("good"))

    load_providers(providers_dir)

    statuses = _statuses()
    assert statuses["bad_meta"].state is ProviderState.FAILED
    assert "bad_meta" not in metadata_providers._PROVIDERS
    assert statuses["good"].state is ProviderState.LOADED


def test_a_failed_provider_leaves_no_trace_in_the_tab_order(providers_dir):
    write_provider(
        providers_dir,
        "a_bad",
        source_code("a_bad")
        + """
from shelfmark.plugin_api import register_provider
register_provider("a_bad")(int)
""",
        manifest={
            "id": "a_bad",
            "name": "Bad",
            "version": "1",
            "provides": ["release_source", "metadata_provider"],
        },
    )
    write_provider(providers_dir, "b_good", source_code("b_good"))

    load_providers(providers_dir)

    assert _statuses()["a_bad"].state is ProviderState.FAILED
    assert settings_registry.get_settings_tab("b_good_config").order == FIRST_PROVIDER_TAB_ORDER
    assert not is_provider_source("a_bad")


def test_a_setting_that_cannot_be_read_fails_that_provider_only(providers_dir):
    write_provider(
        providers_dir,
        "live",
        source_code("live").replace(
            'TextField(key="LIVE_URL", label="URL", default="")',
            'TextField(key="LIVE_URL", label="URL", live_value=lambda: 1 / 0)',
        ),
    )
    write_provider(providers_dir, "other", source_code("other"))

    load_providers(providers_dir)

    statuses = _statuses()
    assert statuses["live"].state is ProviderState.FAILED
    assert statuses["other"].state is ProviderState.LOADED
    assert settings_registry.get_settings_tab("live_config") is None


def test_environment_values_of_a_provider_setting_are_saved_like_the_built_in_ones(
    monkeypatch, tmp_path, providers_dir
):
    monkeypatch.setattr(settings_registry, "_get_config_dir", lambda: tmp_path)
    (tmp_path / "plugins").mkdir()
    monkeypatch.setenv("DEMO_URL", "http://from-env")
    write_provider(providers_dir, "demo", source_code("demo"))

    load_providers(providers_dir)

    saved = json.loads((tmp_path / "plugins" / "demo_config.json").read_text())
    assert saved["DEMO_URL"] == "http://from-env"


def test_a_number_too_long_for_json_in_the_state_file_turns_everything_off(providers_dir):
    (providers_dir / ".state.json").write_text('{"enabled": ["a"], "n": ' + "1" * 5000 + "}")

    assert read_enabled(providers_dir) == set()
