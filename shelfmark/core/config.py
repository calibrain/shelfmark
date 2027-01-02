"""Configuration singleton with ENV > config file > default resolution."""

import os
import sqlite3
import time
from importlib import import_module
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, Self

if TYPE_CHECKING:
    from collections.abc import Iterable
    from types import ModuleType

    from shelfmark.core.user_db import UserDB

# Import lazily to avoid circular imports
_registry_module = None
_env_module = None
_user_db_module = None

_SETTINGS_REFRESH_COOLDOWN_SECONDS = 0.05
# Times a cache rebuild reads the settings while config file writes land during
# its reads.
_REBUILD_ATTEMPTS = 3


def _get_registry() -> ModuleType:
    """Lazy import of settings registry to avoid circular imports."""
    global _registry_module
    if _registry_module is None:
        from shelfmark.core import settings_registry

        _registry_module = settings_registry
    return _registry_module


def _get_env() -> ModuleType:
    """Lazy import of env module for fallback values."""
    global _env_module
    if _env_module is None:
        from shelfmark.config import env

        _env_module = env
    return _env_module


def _get_user_db_module() -> type[UserDB]:
    """Lazy import of user DB module to avoid optional dependency loops."""
    global _user_db_module
    if _user_db_module is None:
        from shelfmark.core.user_db import UserDB

        _user_db_module = UserDB
    return _user_db_module


class Config:
    """Dynamic configuration singleton that provides live settings access.

    Settings are resolved with priority: ENV var > config file > default.
    Values are cached for performance and can be refreshed when settings change.
    """

    _instance: Self | None = None
    _lock = Lock()

    def __new__(cls) -> Self:
        """Return the shared configuration singleton instance."""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        instance = cls._instance
        if instance is None:
            msg = "Config singleton failed to initialize"
            raise RuntimeError(msg)
        return instance

    def __init__(self) -> None:
        """Initialize caches and backing stores for the singleton."""
        if self._initialized:
            return
        self._cache: dict[str, Any] = {}
        self._field_map: dict[str, tuple] = {}  # key -> (field, tab_name)
        self._cache_lock = Lock()
        self._user_settings_cache: dict[int, dict[str, Any]] = {}
        self._user_settings_cache_lock = Lock()
        self._user_db = None
        self._user_db_load_attempted = False
        self._initialized = True
        self._loaded = False
        # Config file write counts of the rebuild pass last swapped in: at its first disk
        # read (or its start when it read nothing from disk, as inside a save snapshot)
        # and at its end.
        self._cache_reads: tuple[int, int] = (-1, -1)
        self._last_refresh_time: float = 0.0

    def _ensure_loaded(self) -> None:
        """Ensure settings are loaded from the registry."""
        if self._loaded:
            return
        self._load_settings()

    @staticmethod
    def _import_settings_modules() -> None:
        """Import every settings module, so all tabs are registered."""
        try:
            import_module("shelfmark.config.notifications_settings")
            import_module("shelfmark.config.security")
            import_module("shelfmark.config.settings")
            import_module("shelfmark.config.users_settings")
            import_module("shelfmark.metadata_providers")
            import_module("shelfmark.release_sources")
        except ImportError:
            pass

    def _sync_env_once(self) -> None:
        """On the first load, copy environment values into the config files.

        This keeps ENV values even if the ENV vars are later removed. It writes files,
        so it holds the config save lock; no cache lock is held at that point.
        """
        if getattr(self, "_env_synced", False):
            return
        self._import_settings_modules()
        registry = _get_registry()
        with registry.config_save_lock():
            if not getattr(self, "_env_synced", False):
                registry.sync_env_to_config()
                self._env_synced = True

    def _load_settings(self) -> None:
        """Rebuild the settings cache from the registry and the config files.

        The values are read before the cache lock is taken, because reading one can
        run a field's ``live_value`` callback, which may save settings and so take
        the save lock, while a save handler holding the save lock may refresh. The
        cache lock only guards swapping in the finished cache.

        Rebuilds are ordered by their reads, not by when they started: a rebuild notes
        the config file write count at its first disk read and when it ends, and a
        rebuild replaces the cache only when that pair is not lower
        than the cached rebuild's. A rebuild whose reads all came before a write
        therefore never replaces one whose reads all came after it. The settings and
        onboarding saves force a refresh after their writes (``save_config_file``
        itself does not refresh); when that refresh succeeds, the cache ends on a
        reading taken after the write.

        A rebuild whose reads span a write may hold values from both sides of it, and
        two such rebuilds can share a pair, so it reads again, up to
        ``_REBUILD_ATTEMPTS`` times. One that still spans a write replaces the cache
        only with a pair higher than the cached one, never an equal one.
        """
        self._sync_env_once()
        field_map, cache, reads = self._read_settings()
        for _ in range(_REBUILD_ATTEMPTS - 1):
            if reads[0] == reads[1]:
                break
            field_map, cache, reads = self._read_settings()
        with self._cache_lock:
            spans_a_write = reads[0] != reads[1]
            if reads > self._cache_reads or (reads == self._cache_reads and not spans_a_write):
                self._field_map, self._cache = field_map, cache
                self._cache_reads = reads
                self._loaded = True

    def _read_settings(self) -> tuple[dict[str, tuple], dict[str, Any], tuple[int, int]]:
        """Read every registered setting.

        Returns key -> (field, tab name), key -> value, and the config file write
        counts at the start and the end of the pass. A reentrant write during a
        ``live_value`` callback, including one after the last disk read, is therefore
        detected as spanning a write. A pass that read from disk starts at the count
        of its first disk read; one that read nothing from disk, as inside a save
        snapshot, starts at the count before the pass.
        """
        # Ensure all settings modules are imported before loading
        # This handles cases where config is accessed before settings are registered
        self._import_settings_modules()
        registry = _get_registry()
        before = registry.config_write_count()
        field_map: dict[str, tuple] = {}
        cache: dict[str, Any] = {}
        # A fresh memo: a live_value callback that saves and refreshes inside another
        # rebuild must not get that rebuild's earlier reads.
        with registry.config_files_read_once(fresh=True) as reads:
            for key, (field, tab_name) in registry.get_settings_field_map().items():
                field_map[key] = (field, tab_name)
                cache[key] = registry.get_setting_value(field, tab_name)
        first = before if reads.write_counts is None else reads.write_counts[0]
        return field_map, cache, (first, registry.config_write_count())

    def refresh(self, *, force: bool = False) -> None:
        """Refresh all cached settings from config files.

        Call this after settings are updated via the UI to ensure
        the config singleton reflects the new values.

        Multiple calls within a short window (50 ms) are coalesced to
        avoid redundant disk I/O when several helpers each call refresh()
        during the same request.  Pass ``force=True`` to bypass the guard
        (e.g. after a settings write).
        """
        now = time.monotonic()
        if not force and (now - self._last_refresh_time) < _SETTINGS_REFRESH_COOLDOWN_SECONDS:
            return

        self._load_settings()
        with self._user_settings_cache_lock:
            self._user_settings_cache.clear()
        self._user_db = None
        self._user_db_load_attempted = False
        self._last_refresh_time = time.monotonic()

    def _get_user_db(self) -> UserDB | None:
        """Get or initialize a UserDB handle if available."""
        if self._user_db is not None:
            return self._user_db
        if self._user_db_load_attempted:
            return None

        self._user_db_load_attempted = True
        try:
            user_db_cls = _get_user_db_module()
            db_path = str(Path(os.environ.get("CONFIG_DIR", "/config")) / "users.db")
            user_db = user_db_cls(db_path)
            user_db.initialize()
        except ImportError, OSError, sqlite3.Error:
            # Multi-user support is optional; fall back to global config when unavailable.
            return None
        else:
            self._user_db = user_db
            return self._user_db

    def _get_user_settings(self, user_id: int) -> dict[str, Any]:
        """Get cached per-user settings from user DB."""
        with self._user_settings_cache_lock:
            if user_id in self._user_settings_cache:
                return self._user_settings_cache[user_id]

        user_db = self._get_user_db()
        if user_db is None:
            return {}

        try:
            settings = user_db.get_user_settings(user_id)
        except sqlite3.OperationalError, OSError, ValueError, TypeError:
            return {}

        if not isinstance(settings, dict):
            settings = {}

        with self._user_settings_cache_lock:
            self._user_settings_cache[user_id] = settings
        return settings

    def _get_user_override(self, user_id: int, key: str) -> object:
        """Get a user override for a specific key."""
        user_settings = self._get_user_settings(user_id)
        return user_settings.get(key)

    def get_user_override(self, key: str, *, user_id: int) -> object:
        """Return the value this user set for a key, or None if they set none.

        Unlike :meth:`get` this never falls back to the global value, so a caller can
        tell "this user chose it" from "the instance is configured that way". Returns
        None for a field that is not user overridable or whose value comes from the
        environment, which is what :meth:`get` would honour anyway.
        """
        self._ensure_loaded()
        return self._get_user_override(user_id, key) if self._honours_override(key) else None

    def get_user_overrides(self, keys: Iterable[str], *, user_id: int) -> dict[str, object]:
        """Return the values this user set for several keys, leaving out those they did not.

        Like :meth:`get_user_override`, but all from a single read of the user's settings, so
        a save in between cannot mix old values with new ones.
        """
        self._ensure_loaded()
        settings = self._get_user_settings(user_id)
        return {
            key: settings[key]
            for key in keys
            if settings.get(key) is not None and self._honours_override(key)
        }

    def _honours_override(self, key: str) -> bool:
        """Whether a user's own value for this key counts: overridable, and not set by ENV."""
        if key not in self._field_map:
            return False
        field, _ = self._field_map[key]
        if not getattr(field, "user_overridable", False):
            return False
        return not (field.env_supported and _get_registry().is_value_from_env(field))

    def get(self, key: str, default: object = None, user_id: int | None = None) -> object:
        """Get a setting value by key.

        Args:
            key: The setting key (e.g., 'MAX_RETRY')
            default: Default value if setting not found
            user_id: Optional DB user ID for per-user setting overrides

        Returns:
            The setting value, or default if not found

        """
        return self.get_for_user(key, default, user_id=user_id)[0]

    def get_for_user(
        self, key: str, default: object = None, user_id: int | None = None
    ) -> tuple[object, bool]:
        """Like ``get``, plus whether the value is the user's own override.

        Both come from a single read, so a settings save in between cannot make them
        disagree. False means the deployment-wide value set by an admin or ENV.
        """
        self._ensure_loaded()

        if key in self._field_map:
            field, _ = self._field_map[key]
            registry = _get_registry()

            # Deployment-level ENV values always win.
            if field.env_supported and registry.is_value_from_env(field):
                return self._cache.get(key, default), False

            # User overrides are only available for explicitly overridable fields.
            if user_id is not None and getattr(field, "user_overridable", False):
                user_value = self._get_user_override(user_id, key)
                if user_value is not None:
                    return user_value, True

        return self._cache.get(key, default), False

    def __getattr__(self, name: str) -> object:
        """Allow attribute-style access to settings.

        Example: config.MAX_RETRY instead of config.get('MAX_RETRY')
        """
        # Avoid recursion for internal attributes
        if name.startswith("_"):
            msg = f"'{type(self).__name__}' object has no attribute '{name}'"
            raise AttributeError(msg)

        self._ensure_loaded()

        if name in self._cache:
            return self._cache[name]

        # Fallback to env module for settings not in registry
        # This ensures backward compatibility during migration
        env = _get_env()
        if hasattr(env, name):
            return getattr(env, name)

        msg = f"Setting '{name}' not found in config or env"
        raise AttributeError(msg)

    def is_from_env(self, key: str) -> bool:
        """Check if a setting's value comes from an environment variable.

        Args:
            key: The setting key

        Returns:
            True if the value is set via ENV var, False otherwise

        """
        self._ensure_loaded()

        if key not in self._field_map:
            return False

        field, _ = self._field_map[key]
        registry = _get_registry()
        return registry.is_value_from_env(field)

    def get_all(self) -> dict[str, Any]:
        """Get all cached settings as a dictionary.

        Returns:
            Dict of all setting keys to their current values

        """
        self._ensure_loaded()
        return dict(self._cache)


# Global singleton instance
config = Config()
