"""Config save locking, serialization-before-open writes, and cache rebuild ordering."""

import contextvars
import json
import sys
import threading
from collections.abc import Callable
from importlib import import_module
from pathlib import Path

import pytest

from shelfmark.core import settings_registry
from shelfmark.core.config import config
from shelfmark.core.settings_registry import update_settings

for _module_name in ("shelfmark.config.settings", "shelfmark.release_sources"):
    import_module(_module_name)

STORED_URL = "http://prowlarr.local:9696"
STORED_KEY = "stored-api-key"
NEW_URL = "http://other-prowlarr.example:9696"

_ENV_KEYS = (
    "PROWLARR_URL",
    "PROWLARR_API_KEY",
    "QBITTORRENT_URL",
    "QBITTORRENT_PASSWORD",
    "TRANSMISSION_URL",
    "TRANSMISSION_PASSWORD",
    "BOOKS_OUTPUT_MODE",
    "EMAIL_SMTP_HOST",
    "EMAIL_SMTP_PORT",
    "EMAIL_SMTP_SECURITY",
    "EMAIL_SMTP_USERNAME",
    "EMAIL_SMTP_PASSWORD",
    "EMAIL_FROM",
    "EMAIL_ALLOW_UNVERIFIED_TLS",
    "HARDCOVER_API_KEY",
    "GOOGLEBOOKS_API_KEY",
    "PROWLARR_ENABLED",
)


def _replace_file(tab_name: str, values: dict[str, object]) -> None:
    """Write a tab's settings file outright, as another process or an editor would."""
    path = settings_registry._get_config_file_path(tab_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values))


def _saved_file(tab_name: str) -> dict[str, object]:
    return settings_registry.load_config_file(tab_name)


def _store(tab_name: str, values: dict[str, object]) -> None:
    """Make ``values`` the saved settings of a tab and reload the settings cache."""
    _replace_file(tab_name, values)
    config.refresh(force=True)


@pytest.fixture
def settings_dir(monkeypatch, tmp_path):
    """Keep the settings files in a temporary directory, with Prowlarr set up."""
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings_registry, "_get_config_dir", lambda: tmp_path)
    # Copying environment values into the files happens once per process; keep it
    # out of the temporary directory so the files hold only what a test wrote.
    monkeypatch.setattr(config, "_env_synced", True, raising=False)
    monkeypatch.setattr(
        "shelfmark.download.network.apply_proxy_environment", lambda *_args, **_kwargs: None
    )
    _store("prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": STORED_KEY})
    yield tmp_path
    monkeypatch.undo()
    config.refresh(force=True)


def _prowlarr_recorder(monkeypatch):
    built: list[tuple[str, str]] = []

    class _RecordingClient:
        def __init__(self, url: str, api_key: str) -> None:
            built.append((url, api_key))

        def test_connection(self) -> tuple[bool, str]:
            return True, "Connected"

    monkeypatch.setattr("shelfmark.release_sources.prowlarr.api.ProwlarrClient", _RecordingClient)
    return built


def _record_reads_until_refresh(monkeypatch) -> list[str]:
    """Return the config files read, in order, until the first cache refresh."""
    reads: list[str] = []
    refreshed = False
    read_file = settings_registry._read_config_file
    refresh = config.refresh

    def recording_read(tab_name: str) -> dict[str, object]:
        if not refreshed:
            reads.append(settings_registry._get_config_file_path(tab_name).name)
        return read_file(tab_name)

    def recording_refresh(*, force: bool = False) -> None:
        nonlocal refreshed
        refreshed = True
        refresh(force=force)

    monkeypatch.setattr(settings_registry, "_read_config_file", recording_read)
    monkeypatch.setattr(config, "refresh", recording_refresh)
    return reads


def _onboarding_values(**overrides):
    import shelfmark.core.onboarding as onboarding

    return {
        "SEARCH_MODE": "universal",
        "METADATA_PROVIDER": "hardcover",
        onboarding.ONBOARDING_RELEASE_SOURCES_KEY: ["prowlarr"],
        **overrides,
    }


def test_settings_save_checks_and_writes_one_reading_of_the_file(monkeypatch, settings_dir):
    """The table restore, save handler, and merge share one read of the file."""
    _replace_file(
        "newznab_config",
        {
            "NEWZNAB_INDEXERS": [
                {
                    "name": "Primary",
                    "url": "https://indexer.example",
                    "api_key": "row-secret",
                    "enabled": True,
                }
            ]
        },
    )
    config.refresh(force=True)
    reads = _record_reads_until_refresh(monkeypatch)

    result = update_settings(
        "newznab_config",
        {
            "NEWZNAB_INDEXERS": [
                {
                    "name": "Primary",
                    "url": "https://indexer.example",
                    "api_key": "",
                    "enabled": True,
                }
            ]
        },
    )

    assert result["success"] is True, result["message"]
    assert reads.count("newznab_config.json") == 1


def test_settings_save_checks_the_stored_secret_on_the_reading_it_writes(monkeypatch, settings_dir):
    """The stored-secret check reads the file inside the save, not before it."""
    reads = _record_reads_until_refresh(monkeypatch)

    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": ""}
    )

    assert result["success"] is True, result["message"]
    assert reads.count("prowlarr_config.json") == 1


def test_onboarding_checks_and_writes_one_reading_of_each_file(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    reads = _record_reads_until_refresh(monkeypatch)

    result = onboarding.save_onboarding_settings(
        _onboarding_values(PROWLARR_URL=STORED_URL, PROWLARR_API_KEY="")
    )

    assert result["success"] is True, result["message"]
    assert reads.count("prowlarr_config.json") == 1
    assert reads.count("settings.json") == 1


def test_onboarding_writes_to_a_shared_file_keep_each_other(settings_dir):
    """The release source defaults and the completion flag both live in settings.json."""
    import shelfmark.core.onboarding as onboarding

    result = onboarding.save_onboarding_settings(_onboarding_values())

    assert result["success"] is True, result["message"]
    saved = _saved_file("general")
    assert saved["DEFAULT_RELEASE_SOURCE"] == "prowlarr"
    assert saved[onboarding.ONBOARDING_STORAGE_KEY] is True


class _WatchedSaveLock:
    """The config save lock, noting whether one thread found it held when it first asked."""

    def __init__(self, lock) -> None:
        self._lock = lock
        self.watched: threading.Thread | None = None
        self.attempted = threading.Event()
        self.blocked_on_entry: bool | None = None

    def __enter__(self):
        if threading.current_thread() is self.watched and not self.attempted.is_set():
            got_it = self._lock.acquire(blocking=False)
            self.blocked_on_entry = not got_it
            self.attempted.set()
            if got_it:
                return self
        self._lock.acquire()
        return self

    def __exit__(self, *exc_info):
        self._lock.release()


def _start_another_save_during_the_check(monkeypatch, module, hook_name: str) -> threading.Thread:
    """Start a save of a new Prowlarr pair while ``module.<hook_name>`` runs inside the snapshot.

    The hook returns once the other save has asked for the save lock, and fails
    unless that save found the lock held by this save, so it cannot reach
    its write before this save ends.
    """
    lock = _WatchedSaveLock(settings_registry._CONFIG_SAVE_LOCK)
    monkeypatch.setattr(settings_registry, "_CONFIG_SAVE_LOCK", lock)
    other_save = threading.Thread(
        target=settings_registry.save_config_file,
        args=("prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"}),
        daemon=True,
    )
    lock.watched = other_save
    original = getattr(module, hook_name)

    def hooked(*args, **kwargs):
        result = original(*args, **kwargs)
        if other_save.ident is None:
            other_save.start()
            if not lock.attempted.wait(timeout=5):
                pytest.fail("the other save never asked for the save lock")
            if lock.blocked_on_entry is not True:
                pytest.fail("the other save got the save lock while this save was running")
        return result

    monkeypatch.setattr(module, hook_name, hooked)
    return other_save


def _finish(thread: threading.Thread) -> None:
    thread.join(timeout=5)
    assert not thread.is_alive(), f"{thread.name} did not finish"


def test_settings_save_keeps_a_save_during_its_check_whole(monkeypatch, settings_dir):
    """Merging into a pair saved after the check would give the old URL the new key."""
    other_save = _start_another_save_during_the_check(
        monkeypatch, settings_registry, "_restore_table_secrets"
    )

    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": ""}
    )
    _finish(other_save)

    assert result["success"] is True, result["message"]
    saved = _saved_file("prowlarr_config")
    assert (saved["PROWLARR_URL"], saved["PROWLARR_API_KEY"]) == (NEW_URL, "new-key")


def test_onboarding_keeps_a_save_during_its_check_whole(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    monkeypatch.setattr(onboarding, "mark_onboarding_complete", lambda: True)
    other_save = _start_another_save_during_the_check(
        monkeypatch, onboarding, "_write_onboarding_settings"
    )

    result = onboarding.save_onboarding_settings(
        _onboarding_values(PROWLARR_URL=STORED_URL, PROWLARR_API_KEY="")
    )
    _finish(other_save)

    assert result["success"] is True, result["message"]
    saved = _saved_file("prowlarr_config")
    assert (saved["PROWLARR_URL"], saved["PROWLARR_API_KEY"]) == (NEW_URL, "new-key")


def test_a_save_handler_changing_what_it_reads_does_not_change_the_write(monkeypatch, settings_dir):
    """The security handler merges the payload into the file values it loads, for example."""
    _store(
        "prowlarr_config",
        {**_saved_file("prowlarr_config"), "LOADED_TABLE": [{"name": "saved"}]},
    )

    def merging_handler(values: dict[str, object]) -> dict[str, object]:
        loaded = settings_registry.load_config_file("prowlarr_config")
        loaded["LOADED_ONLY"] = True
        loaded["LOADED_TABLE"][0]["name"] = "changed"
        return {"error": False, "values": values}

    monkeypatch.setitem(settings_registry._ON_SAVE_HANDLERS, "prowlarr_config", merging_handler)

    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": ""}
    )

    assert result["success"] is True, result["message"]
    saved = _saved_file("prowlarr_config")
    assert "LOADED_ONLY" not in saved
    assert saved["LOADED_TABLE"] == [{"name": "saved"}]


def test_changing_saved_values_afterwards_does_not_change_the_snapshot(settings_dir):
    table = [{"name": "saved"}]

    with settings_registry.config_save_snapshot():
        settings_registry.save_config_file("prowlarr_config", {"LOADED_TABLE": table})
        table[0]["name"] = "changed"
        reread = settings_registry.load_config_file("prowlarr_config")

    assert reread["LOADED_TABLE"] == [{"name": "saved"}]
    assert _saved_file("prowlarr_config")["LOADED_TABLE"] == [{"name": "saved"}]


def test_a_save_snapshot_reads_the_files_after_taking_the_lock(settings_dir):
    """Reads made before the snapshot, as in a cache rebuild, are not what it saves into."""
    _replace_file("general", {"SEARCH_PAGE_TITLE": "Old title"})

    with settings_registry.config_files_read_once():
        assert settings_registry.load_config_file("general")["SEARCH_PAGE_TITLE"] == "Old title"
        other_save = threading.Thread(
            target=settings_registry.save_config_file,
            args=("general", {"SEARCH_PAGE_TITLE": "New title"}),
            daemon=True,
        )
        other_save.start()
        _finish(other_save)
        with settings_registry.config_save_snapshot():
            settings_registry.save_config_file(
                "search_mode", {"DEFAULT_RELEASE_SOURCE": "prowlarr"}
            )

    saved = _saved_file("general")
    assert saved["SEARCH_PAGE_TITLE"] == "New title"
    assert saved["DEFAULT_RELEASE_SOURCE"] == "prowlarr"


def _read_prowlarr_url_from_another_request(urls: list[object]) -> threading.Thread:
    """Start a cache refresh in another thread, which adds the URL it read to ``urls``."""

    def read() -> None:
        config.refresh(force=True)
        urls.append(config.get("PROWLARR_URL"))

    # An empty context, as a new request has: an inherited save snapshot would answer
    # the lookup without reading the Prowlarr file.
    reader = threading.Thread(target=read, daemon=True, context=contextvars.Context())
    reader.start()
    return reader


def test_a_refresh_while_a_save_serializes_sees_the_previous_settings(monkeypatch, settings_dir):
    """The file is not opened, and so not truncated, until the JSON is ready."""
    seen: list[object] = []
    dump, dumps = json.dump, json.dumps

    def read_now() -> None:
        reader = _read_prowlarr_url_from_another_request(seen)
        reader.join(timeout=5)
        if reader.is_alive():
            pytest.fail("the refresh waited for the save that was serializing its values")

    def probing_dump(obj, *args, **kwargs):
        if isinstance(obj, dict) and obj.get("PROWLARR_URL") == NEW_URL:
            read_now()
        return dump(obj, *args, **kwargs)

    def probing_dumps(obj, *args, **kwargs):
        if isinstance(obj, dict) and obj.get("PROWLARR_URL") == NEW_URL:
            read_now()
        return dumps(obj, *args, **kwargs)

    monkeypatch.setattr(json, "dump", probing_dump)
    monkeypatch.setattr(json, "dumps", probing_dumps)

    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"}
    )

    assert result["success"] is True, result["message"]
    assert seen == [STORED_URL]
    assert _saved_file("prowlarr_config")["PROWLARR_URL"] == NEW_URL


class _ReadPausesAtTheIoLock:
    """The config I/O lock, where one thread's first ``read_config_json`` waits to be let in.

    That read waits for ``go`` before asking for the lock, then notes whether it found
    the lock held. Other calls, such as ``config_write_count()``, take the lock as usual.
    """

    def __init__(self, lock) -> None:
        self._lock = lock
        self.reader: threading.Thread | None = None
        self.arrived = threading.Event()
        self.go = threading.Event()
        self.attempted = threading.Event()
        self.blocked_on_entry: bool | None = None

    def __enter__(self):
        if (
            threading.current_thread() is self.reader
            and not self.arrived.is_set()
            and sys._getframe(1).f_code.co_name == "read_config_json"
        ):
            self.arrived.set()
            self.go.wait(timeout=5)
            got_it = self._lock.acquire(blocking=False)
            self.blocked_on_entry = not got_it
            self.attempted.set()
            if got_it:
                return self
        self._lock.acquire()
        return self

    def __exit__(self, *exc_info):
        self._lock.release()


class _ReaderGoesMidWrite:
    """A file opened for writing that lets the paused reader in after truncation and waits for it."""

    def __init__(self, file, io_lock: _ReadPausesAtTheIoLock, waited: list[bool]):
        self._file = file
        self._io_lock = io_lock
        self._waited = waited

    def __enter__(self):
        self._file.__enter__()
        return self

    def __exit__(self, *exc_info):
        return self._file.__exit__(*exc_info)

    def write(self, text: str) -> int:
        self._io_lock.go.set()
        if not self._io_lock.attempted.wait(timeout=5):
            pytest.fail("the reader never asked for the config I/O lock")
        self._waited.append(self._io_lock.blocked_on_entry is True)
        return self._file.write(text)


def _read_during_the_next_write(
    monkeypatch, file_name: str, read: Callable[[], object]
) -> tuple[list[bool], list[object], threading.Thread]:
    """Run ``read`` in another thread, letting its first disk read in mid-write of ``file_name``.

    The reader starts now and waits at the I/O lock in its first ``read_config_json()``
    call, past anything else that takes the lock, until ``file_name`` is truncated but
    not yet written. Returns whether that read found ``_CONFIG_IO_LOCK`` held, what the
    reader returned, and its thread.
    """
    io_lock = _ReadPausesAtTheIoLock(settings_registry._CONFIG_IO_LOCK)
    monkeypatch.setattr(settings_registry, "_CONFIG_IO_LOCK", io_lock)
    waited: list[bool] = []
    results: list[object] = []
    open_path = Path.open

    def opening(self: Path, mode: str = "r", *args, **kwargs):
        opened = open_path(self, mode, *args, **kwargs)
        if self.name == file_name and "w" in mode and not io_lock.go.is_set():
            return _ReaderGoesMidWrite(opened, io_lock, waited)
        return opened

    monkeypatch.setattr(Path, "open", opening)
    reader = threading.Thread(target=lambda: results.append(read()), daemon=True)
    io_lock.reader = reader
    reader.start()
    if not io_lock.arrived.wait(timeout=5):
        pytest.fail("the reader never reached the config I/O lock in read_config_json")
    return waited, results, reader


def test_a_refresh_during_the_write_waits_for_the_whole_file(monkeypatch, settings_dir):
    """A refresh never reads the truncated file, which would give defaults."""

    def refreshed_url() -> object:
        config.refresh(force=True)
        return config.get("PROWLARR_URL")

    waited, urls, reader = _read_during_the_next_write(
        monkeypatch, "prowlarr_config.json", refreshed_url
    )

    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"}
    )
    _finish(reader)

    assert result["success"] is True, result["message"]
    assert waited == [True]
    assert urls == [NEW_URL]


def test_onboarding_stays_complete_while_settings_json_is_rewritten(monkeypatch, settings_dir):
    """Read mid-write, the completion flag would look unset and reopen the wizard."""
    import shelfmark.core.onboarding as onboarding

    monkeypatch.setattr("shelfmark.config.env.ONBOARDING", True)
    monkeypatch.setattr(onboarding, "_get_config_dir", lambda: settings_dir)
    _replace_file("general", {onboarding.ONBOARDING_STORAGE_KEY: True})
    waited, answers, reader = _read_during_the_next_write(
        monkeypatch, "settings.json", onboarding.is_onboarding_complete
    )

    assert settings_registry.save_config_file("general", {"SEARCH_PAGE_TITLE": "New title"})
    _finish(reader)

    assert waited == [True]
    assert answers == [True]


def test_onboarding_status_without_a_readable_file(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    monkeypatch.setattr(onboarding, "_get_config_dir", lambda: settings_dir)
    monkeypatch.setattr("shelfmark.config.env.ONBOARDING", True)
    assert onboarding.is_onboarding_complete() is False  # no settings.json yet
    (settings_dir / "settings.json").write_text("{not json")
    assert onboarding.is_onboarding_complete() is False

    monkeypatch.setattr("shelfmark.config.env.ONBOARDING", False)
    assert onboarding.is_onboarding_complete() is True


def test_first_load_and_a_save_handler_refreshing_take_the_locks_in_one_order(
    monkeypatch, settings_dir
):
    """A first load copying ENV values and a save handler that refreshes must not deadlock.

    The first load writes files, so it needs the save lock; a save handler holds the save
    lock and a refresh needs the cache lock. Taken in opposite orders, two threads would
    each wait for the other's lock, so the ENV copy below waits only two seconds for it.
    """
    sync = settings_registry.sync_env_to_config
    sync_started = threading.Event()
    handler_holds_save_lock = threading.Event()
    save_lock_unavailable: list[bool] = []

    def watched_sync() -> None:
        sync_started.set()
        handler_holds_save_lock.wait(timeout=2)
        if not settings_registry._CONFIG_SAVE_LOCK.acquire(timeout=2):
            save_lock_unavailable.append(True)  # it would wait forever without the timeout
            return
        try:
            sync()
        finally:
            settings_registry._CONFIG_SAVE_LOCK.release()

    def refreshing_handler(values: dict[str, object]) -> dict[str, object]:
        sync_started.wait(timeout=1)
        handler_holds_save_lock.set()
        config.refresh(force=True)
        return {"error": False, "values": values}

    monkeypatch.setattr(settings_registry, "sync_env_to_config", watched_sync)
    monkeypatch.setitem(settings_registry._ON_SAVE_HANDLERS, "prowlarr_config", refreshing_handler)
    monkeypatch.delattr(config, "_env_synced")  # as before the first load
    results: list[dict[str, object]] = []

    first_load = threading.Thread(target=config.refresh, kwargs={"force": True}, daemon=True)
    save = threading.Thread(
        target=lambda: results.append(
            update_settings("prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": ""})
        ),
        daemon=True,
    )
    save.start()
    first_load.start()
    save.join(timeout=10)
    first_load.join(timeout=10)

    assert not save.is_alive()
    assert not first_load.is_alive()
    assert save_lock_unavailable == []
    assert [result["success"] for result in results] == [True]


class _DefaultSerializedOutsideTheIoLock(list):
    """A list default that records whether the file I/O lock is held while JSON reads it."""

    io_lock_held: list[bool] = []

    def __iter__(self):
        self.io_lock_held.append(settings_registry._CONFIG_IO_LOCK.locked())
        return super().__iter__()


def test_default_configs_are_serialized_before_the_file_is_opened(monkeypatch, settings_dir):
    """A field default's own code runs while the JSON is built, never under the I/O lock."""
    default = _DefaultSerializedOutsideTheIoLock(["book"])
    default.io_lock_held.clear()
    tab = settings_registry.SettingsTab(
        name="defaults_probe",
        display_name="Defaults probe",
        fields=[
            settings_registry.TagListField(key="DEFAULTS_PROBE_TAGS", label="Tags", default=default)
        ],
    )
    monkeypatch.setitem(settings_registry._SETTINGS_REGISTRY, "defaults_probe", tab)

    assert settings_registry.initialize_default_configs() is True

    assert default.io_lock_held
    assert not any(default.io_lock_held)
    assert _saved_file("defaults_probe") == {"DEFAULTS_PROBE_TAGS": ["book"]}


def _fail_serializing(monkeypatch, key: str) -> None:
    """Make saving a dict that holds ``key`` fail while it is turned into JSON."""
    dumps = json.dumps

    def failing_dumps(obj, *args, **kwargs):
        if isinstance(obj, dict) and key in obj:
            msg = "Object of type Unwritable is not JSON serializable"
            raise TypeError(msg)
        return dumps(obj, *args, **kwargs)

    monkeypatch.setattr(json, "dumps", failing_dumps)


def test_a_value_json_cannot_hold_fails_the_save_and_keeps_the_file(settings_dir):
    before = settings_registry._get_config_file_path("prowlarr_config").read_text()

    saved = settings_registry.save_config_file("prowlarr_config", {"PROWLARR_URL": object()})

    assert saved is False
    assert settings_registry._get_config_file_path("prowlarr_config").read_text() == before


def test_a_save_rewrites_the_same_file(settings_dir):
    """Owner, group, mode, ACLs and bind mounts belong to the file, so it is not replaced."""
    path = settings_registry._get_config_file_path("prowlarr_config")
    before = path.stat()

    assert settings_registry.save_config_file("prowlarr_config", {"PROWLARR_URL": NEW_URL})

    after = path.stat()
    assert (after.st_ino, after.st_dev, after.st_mode) == (
        before.st_ino,
        before.st_dev,
        before.st_mode,
    )


def test_a_symlinked_settings_file_keeps_its_link(settings_dir, tmp_path_factory):
    target = tmp_path_factory.mktemp("elsewhere") / "settings.json"
    target.write_text(json.dumps({"SEARCH_PAGE_TITLE": "Old title"}))
    path = settings_registry._get_config_file_path("general")
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("this system does not let the test user create symlinks")

    assert settings_registry.save_config_file("general", {"SEARCH_PAGE_TITLE": "New title"})

    assert path.is_symlink()
    assert json.loads(target.read_text())["SEARCH_PAGE_TITLE"] == "New title"


def test_onboarding_stops_at_a_failed_write_and_can_be_retried(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    completed: list[bool] = []

    def mark_complete() -> bool:
        completed.append(True)
        return True

    monkeypatch.setattr(onboarding, "mark_onboarding_complete", mark_complete)
    values = _onboarding_values(PROWLARR_URL=NEW_URL, PROWLARR_API_KEY="new-key")
    before = _saved_file("prowlarr_config")
    with monkeypatch.context() as failing:
        _fail_serializing(failing, "PROWLARR_URL")
        failed = onboarding.save_onboarding_settings(values)

    assert failed["success"] is False
    assert "prowlarr_config" in failed["message"]
    assert completed == []
    assert _saved_file("prowlarr_config") == before

    retried = onboarding.save_onboarding_settings(values)

    assert retried["success"] is True, retried["message"]
    assert completed == [True]
    assert _saved_file("prowlarr_config")["PROWLARR_URL"] == NEW_URL


def test_onboarding_reports_a_failed_completion_flag(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    with monkeypatch.context() as failing:
        _fail_serializing(failing, onboarding.ONBOARDING_STORAGE_KEY)
        failed = onboarding.save_onboarding_settings(_onboarding_values())

    assert failed["success"] is False
    assert "marked complete" in failed["message"]
    settings = json.loads((settings_dir / "settings.json").read_text())
    assert onboarding.ONBOARDING_STORAGE_KEY not in settings
    assert settings["DEFAULT_RELEASE_SOURCE"] == "prowlarr"

    retried = onboarding.save_onboarding_settings(_onboarding_values())

    assert retried["success"] is True, retried["message"]
    assert _saved_file("general")[onboarding.ONBOARDING_STORAGE_KEY] is True


def test_settings_save_without_a_readable_saved_file_writes_nothing(monkeypatch, settings_dir):
    """Unreadable is not empty: the check cannot tell which stored key a write would keep."""
    path = settings_registry._get_config_file_path("prowlarr_config")
    before = path.read_text()
    read = settings_registry.read_config_json
    writes: list[object] = []

    def unreadable(config_path: Path) -> dict[str, object]:
        if config_path == path:
            raise PermissionError(13, "Permission denied", str(config_path))
        return read(config_path)

    monkeypatch.setattr(settings_registry, "read_config_json", unreadable)
    monkeypatch.setattr(settings_registry, "_write_json_file", lambda *args: writes.append(args))

    result = update_settings(
        "prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"}
    )

    assert result["success"] is False
    assert result["message"] == "Failed to save settings"
    assert writes == []
    assert path.read_text() == before


def test_a_stat_error_is_not_taken_for_a_missing_file(monkeypatch, settings_dir):
    """Path.exists() returns False for any stat error; a save must not then replace the file."""
    path = settings_registry._get_config_file_path("prowlarr_config")
    before = path.read_text()
    open_path, exists = Path.open, Path.exists

    def failing_open(self: Path, mode: str = "r", *args, **kwargs):
        if self == path and "r" in mode:
            raise OSError(5, "Input/output error", str(self))
        return open_path(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)
    monkeypatch.setattr(Path, "exists", lambda self, **kw: self != path and exists(self, **kw))

    with pytest.raises(OSError, match="Input/output error"):
        settings_registry.read_config_json(path)
    assert settings_registry.save_config_file("prowlarr_config", {"PROWLARR_URL": NEW_URL}) is False

    monkeypatch.setattr(Path, "open", open_path)
    monkeypatch.setattr(Path, "exists", exists)
    assert path.read_text() == before


def test_a_plugins_path_that_is_a_file_reads_as_no_saved_settings(
    monkeypatch, settings_dir, tmp_path_factory
):
    """POSIX opens raise ENOTDIR under a regular file: no file there, and a save still fails."""
    config_dir = tmp_path_factory.mktemp("plugins_is_a_file")
    plugins = config_dir / "plugins"
    plugins.write_text("not a directory")
    monkeypatch.setattr(settings_registry, "_get_config_dir", lambda: config_dir)
    path = settings_registry._get_config_file_path("prowlarr_config")

    assert settings_registry.read_config_json(path) == {}
    assert settings_registry.load_config_file("prowlarr_config") == {}
    assert settings_registry.save_config_file("prowlarr_config", {"PROWLARR_URL": NEW_URL}) is False
    assert plugins.read_text() == "not a directory"


def _fail_refreshing(monkeypatch) -> None:
    def failing_refresh(*, force: bool = False) -> None:
        raise OSError("another settings file cannot be read")

    monkeypatch.setattr(config, "refresh", failing_refresh)


def test_onboarding_saved_in_full_stays_complete_when_the_reload_fails(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    _fail_refreshing(monkeypatch)

    result = onboarding.save_onboarding_settings(
        _onboarding_values(PROWLARR_URL=NEW_URL, PROWLARR_API_KEY="new-key")
    )

    assert result == {"success": True, "message": "Onboarding complete!"}
    assert _saved_file("general")[onboarding.ONBOARDING_STORAGE_KEY] is True
    assert _saved_file("prowlarr_config")["PROWLARR_URL"] == NEW_URL


def test_onboarding_reports_the_failed_tab_when_the_reload_fails_too(monkeypatch, settings_dir):
    import shelfmark.core.onboarding as onboarding

    _fail_refreshing(monkeypatch)
    _fail_serializing(monkeypatch, "PROWLARR_URL")

    result = onboarding.save_onboarding_settings(
        _onboarding_values(PROWLARR_URL=NEW_URL, PROWLARR_API_KEY="new-key")
    )

    assert result["success"] is False
    assert result["message"] == (
        "Could not save the prowlarr_config settings. Nothing after them was saved."
    )
    assert onboarding.ONBOARDING_STORAGE_KEY not in _saved_file("general")


@pytest.mark.parametrize("b_ends_first", [False, True], ids=["B ends last", "B ends first"])
def test_a_rebuild_that_read_before_a_write_never_replaces_one_that_read_after_it(
    monkeypatch, settings_dir, b_ends_first
):
    """Rebuild A starts first but reads after the write; rebuild B starts later, reads before it."""
    read_settings = type(config)._read_settings
    a_started, a_go, b_read, b_go = (threading.Event() for _ in range(4))
    rebuild_a = threading.Thread(target=config._load_settings, name="rebuild A", daemon=True)
    rebuild_b = threading.Thread(target=config._load_settings, name="rebuild B", daemon=True)

    timed_out: list[str] = []

    def paced_read(self):
        if threading.current_thread() is rebuild_a:
            a_started.set()
            if not a_go.wait(timeout=5):
                timed_out.append("rebuild A")
            return read_settings(self)
        result = read_settings(self)
        if threading.current_thread() is rebuild_b:
            b_read.set()
            if not b_go.wait(timeout=5):
                timed_out.append("rebuild B")
        return result

    def end(go: threading.Event, rebuild: threading.Thread) -> None:
        go.set()
        _finish(rebuild)

    monkeypatch.setattr(type(config), "_read_settings", paced_read)

    try:
        rebuild_a.start()  # 1. A starts and pauses before reading
        assert a_started.wait(timeout=5)
        rebuild_b.start()  # 2. B starts and reads the URL from before the write
        assert b_read.wait(timeout=5)
        assert settings_registry.save_config_file(  # 3. the write lands
            "prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": "new-key"}
        )
        if b_ends_first:
            end(b_go, rebuild_b)
            end(a_go, rebuild_a)  # A reads the new URL and publishes it after B
        else:
            end(a_go, rebuild_a)  # 4. A reads the new URL and publishes it
            assert config._cache["PROWLARR_URL"] == NEW_URL
            end(b_go, rebuild_b)  # 5. B, which read before the write, ends last
    finally:
        a_go.set()
        b_go.set()

    assert timed_out == [], f"{timed_out} gave up waiting for the test"
    assert config._cache["PROWLARR_URL"] == NEW_URL


def _read_in_turn(monkeypatch, readings: list[tuple[object, tuple[int, int]]]) -> list[None]:
    """Make each cache rebuild read return the next URL and write-count pair given.

    The pairs count from the current write count, which earlier tests have raised.
    """
    calls: list[None] = []
    read_settings = type(config)._read_settings
    base = settings_registry.config_write_count()

    def scripted_read(self):
        field_map, cache, _ = read_settings(self)
        url, (first, last) = readings[min(len(calls), len(readings) - 1)]
        calls.append(None)
        return field_map, {**cache, "PROWLARR_URL": url}, (base + first, base + last)

    # The scripted pairs can run ahead of the real write count; restore the cache and
    # its watermark first, so the fixture's refresh can replace them.
    monkeypatch.setattr(config, "_cache", config._cache)
    monkeypatch.setattr(config, "_cache_reads", config._cache_reads)
    monkeypatch.setattr(type(config), "_read_settings", scripted_read)
    return calls


def test_a_rebuild_whose_reads_span_a_write_reads_again(monkeypatch, settings_dir):
    """Its values may come from both sides of the write, so it publishes a later reading."""
    calls = _read_in_turn(monkeypatch, [("http://old", (0, 1)), (NEW_URL, (1, 1))])

    config._load_settings()

    assert len(calls) == 2
    assert config._cache["PROWLARR_URL"] == NEW_URL


def test_a_rebuild_spanning_the_same_write_never_replaces_an_equal_one(monkeypatch, settings_dir):
    """Two rebuilds across one write share a pair; the one ending last may have read before it."""
    config.refresh(force=True)
    base = settings_registry.config_write_count()
    monkeypatch.setattr(config, "_cache_reads", (base, base + 1))
    monkeypatch.setitem(config._cache, "PROWLARR_URL", NEW_URL)
    calls = _read_in_turn(monkeypatch, [("http://old", (0, 1))])

    config._load_settings()

    assert len(calls) == 3
    assert config._cache["PROWLARR_URL"] == NEW_URL


def test_a_save_snapshot_sees_files_written_directly_inside_it(monkeypatch, settings_dir):
    """The first load's ENV copy can run inside a save handler and writes default files."""
    tab = settings_registry.SettingsTab(
        name="defaults_probe",
        display_name="Defaults probe",
        fields=[
            settings_registry.TagListField(
                key="DEFAULTS_PROBE_TAGS", label="Tags", default=["book"]
            )
        ],
    )
    monkeypatch.setitem(settings_registry._SETTINGS_REGISTRY, "defaults_probe", tab)

    with settings_registry.config_save_snapshot():
        assert settings_registry.load_config_file("defaults_probe") == {}
        settings_registry.initialize_default_configs()
        assert settings_registry.load_config_file("defaults_probe") == {
            "DEFAULTS_PROBE_TAGS": ["book"]
        }


def test_a_live_value_that_saves_and_a_save_handler_that_refreshes_both_finish(
    monkeypatch, settings_dir
):
    """Neither lock order can wait on the other: a refresh reads live values unlocked.

    A refresh reads a field whose live_value callback saves (cache rebuild, then the
    save lock) while a save handler holding the save lock refreshes (then the cache
    lock). The callback waits at most ten seconds for the save lock, so a cycle shows
    up as a timeout instead of a hang.
    """
    live_started = threading.Event()
    handler_holds_save_lock = threading.Event()
    save_lock_timed_out: list[bool] = []
    first_call = threading.Lock()

    def saving_live_value() -> bool:
        if not first_call.acquire(blocking=False):
            return True  # later rebuilds just read it
        live_started.set()
        handler_holds_save_lock.wait(timeout=2)
        if not settings_registry._CONFIG_SAVE_LOCK.acquire(timeout=10):
            save_lock_timed_out.append(True)
            return True
        try:
            settings_registry.save_config_file("live_probe", {"LIVE_PROBE_SEEN": True})
        finally:
            settings_registry._CONFIG_SAVE_LOCK.release()
        return True

    def refreshing_handler(values: dict[str, object]) -> dict[str, object]:
        live_started.wait(timeout=2)
        handler_holds_save_lock.set()
        config.refresh(force=True)
        return {"error": False, "values": values}

    tab = settings_registry.SettingsTab(
        name="live_probe",
        display_name="Live probe",
        fields=[
            settings_registry.CheckboxField(
                key="LIVE_PROBE", label="Live probe", live_value=saving_live_value
            )
        ],
    )
    monkeypatch.setitem(settings_registry._SETTINGS_REGISTRY, "live_probe", tab)
    monkeypatch.setitem(settings_registry._ON_SAVE_HANDLERS, "prowlarr_config", refreshing_handler)
    results: list[dict[str, object]] = []

    refresh = threading.Thread(target=config.refresh, kwargs={"force": True}, daemon=True)
    save = threading.Thread(
        target=lambda: results.append(
            update_settings("prowlarr_config", {"PROWLARR_URL": STORED_URL, "PROWLARR_API_KEY": ""})
        ),
        daemon=True,
    )
    refresh.start()
    live_started.wait(timeout=2)
    save.start()
    refresh.join(timeout=30)
    save.join(timeout=30)

    assert not refresh.is_alive()
    assert not save.is_alive()
    assert save_lock_timed_out == []
    assert [result["success"] for result in results] == [True]
    assert _saved_file("live_probe") == {"LIVE_PROBE_SEEN": True}
    assert config.get("LIVE_PROBE") is True


def test_a_live_value_saving_after_the_last_disk_read_makes_the_rebuild_read_again(
    monkeypatch, settings_dir
):
    """The last field of a rebuild saves a file an earlier field read; the cache must not keep the old one."""
    saved: list[None] = []

    def saving_live_value() -> bool:
        if not saved:  # only the first rebuild pass saves
            saved.append(None)
            settings_registry.save_config_file(
                "prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": STORED_KEY}
            )
        return True

    tab = settings_registry.SettingsTab(
        name="late_live_probe",
        display_name="Late live probe",
        order=10_000,
        fields=[
            settings_registry.CheckboxField(
                key="LATE_LIVE_PROBE", label="Late live probe", live_value=saving_live_value
            )
        ],
    )
    # Sorted last (order), so its callback runs after the Prowlarr file was read and
    # reads nothing from disk itself.
    monkeypatch.setitem(settings_registry._SETTINGS_REGISTRY, "late_live_probe", tab)

    config._load_settings()

    assert saved == [None]
    assert config._cache["PROWLARR_URL"] == NEW_URL


def test_a_refresh_inside_a_live_value_reads_the_files_again(monkeypatch, settings_dir):
    """A live_value callback saves, refreshes and reads; it gets what it saved, not the outer rebuild's read."""
    seen: list[object] = []

    def saving_live_value() -> bool:
        if not seen:  # only the first rebuild pass saves and refreshes
            outer = settings_registry._config_file_memo.get()
            assert outer is not None
            assert str(settings_registry._get_config_file_path("prowlarr_config")) in outer.files
            seen.append(None)
            settings_registry.save_config_file(
                "prowlarr_config", {"PROWLARR_URL": NEW_URL, "PROWLARR_API_KEY": STORED_KEY}
            )
            config.refresh(force=True)
            seen.append(config.get("PROWLARR_URL"))
        return True

    tab = settings_registry.SettingsTab(
        name="refreshing_live_probe",
        display_name="Refreshing live probe",
        order=10_000,
        fields=[
            settings_registry.CheckboxField(
                key="REFRESHING_LIVE_PROBE",
                label="Refreshing live probe",
                live_value=saving_live_value,
            )
        ],
    )
    # Sorted last (order), so the outer rebuild has read the Prowlarr file already.
    monkeypatch.setitem(settings_registry._SETTINGS_REGISTRY, "refreshing_live_probe", tab)

    config._load_settings()

    assert seen == [None, NEW_URL]
    assert config._cache["PROWLARR_URL"] == NEW_URL
    assert config._cache_reads[0] == config._cache_reads[1]
