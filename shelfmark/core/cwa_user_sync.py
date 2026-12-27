"""Helpers for provisioning and syncing Calibre-Web users into users.db."""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from shelfmark.core.auth_modes import AUTH_SOURCE_CWA, normalize_auth_source
from shelfmark.core.config import config as app_config
from shelfmark.core.external_user_linking import (
    find_existing_alias_user,
    find_unique_user_by_email,
    is_stored_for,
    resolve_update_username,
    upsert_external_user,
)
from shelfmark.core.logger import setup_logger

if TYPE_CHECKING:
    import os
    from collections.abc import Collection, Iterable, Iterator

    from shelfmark.api.websocket import WebSocketManager
    from shelfmark.core.user_db import UserDB

logger = setup_logger(__name__)

_CWA_ALIAS_SUFFIX = "__cwa"

# Bits of Calibre-Web's user.role (cps/constants.py).
_CWA_ROLE_ADMIN = 1 << 0
_CWA_ROLE_DOWNLOAD = 1 << 1

# Every request of a signed-in user asks whether the account may still sign in, so a yes
# is remembered for a few seconds. A no is not: it signs the session out, and the account
# may be given the role and sign in again right away.
_MAY_SIGN_IN_TTL_SECONDS = 5.0
_MAY_SIGN_IN_MAX_ENTRIES = 256
_may_sign_in_until: dict[tuple[str, str], float] = {}

# Logins and user syncs open app.db every time, so the warning about a stale
# read is logged once per process and at debug level after that.
_stale_read_warned = False


def _warn_stale_read(message: str, *args: object) -> None:
    global _stale_read_warned
    log = logger.debug if _stale_read_warned else logger.warning
    _stale_read_warned = True
    log(message, *args)


def _is_mounted_alone(db_path: Path) -> bool:
    """Return True when app.db is bind-mounted as a file without its WAL files.

    A file mount hides the app.db-wal and app.db-shm that CWA writes next to it.
    It shows up as the file sitting on another device than its directory. If
    app.db-wal and app.db-shm were mounted too, they sit on the same device as
    app.db and the WAL can still be read.
    """
    try:
        db_dev = db_path.stat().st_dev
        if db_dev == db_path.parent.stat().st_dev:
            return False
    except OSError:
        return False
    for suffix in ("-wal", "-shm"):
        try:
            if db_path.with_name(db_path.name + suffix).stat().st_dev != db_dev:
                return True
        except OSError:
            return True
    return False


def connect_cwa_db(
    db_path: str | os.PathLike[str] | Path, *, require_current: bool = False
) -> sqlite3.Connection:
    """Open Calibre-Web's app.db read-only, including writes still in its WAL.

    Calibre-Web Automated keeps app.db in WAL mode, so a password change or a
    renamed user can sit in app.db-wal until the next checkpoint. ``immutable=1``
    makes SQLite skip the WAL entirely, so it would read the old password hash.
    A plain ``mode=ro`` open reads the WAL when the folder that holds app.db is
    mounted, read-only or not.

    ``immutable=1`` is still used when the WAL cannot be reached:

    - app.db is mounted as a file without its WAL files. SQLite cannot see
      CWA's app.db-wal, and a plain open would create an empty one of its own
      and read the same stale data, so this logs a warning telling the user to
      mount the folder.
    - the plain open fails. On a read-only folder mount this happens when CWA
      is stopped and has removed app.db-wal and app.db-shm; nothing is waiting
      in the WAL then, so the snapshot is current.
    """
    path = Path(db_path)
    # Escape the path so characters such as "#" or "?" stay part of the filename.
    uri = f"file:{quote(str(path))}?mode=ro"

    if _is_mounted_alone(path):
        _warn_stale_read(
            "CWA database %s is mounted as a single file, so Shelfmark cannot see "
            "app.db-wal and misses account changes CWA has not checkpointed yet "
            "(a new password, a renamed user). Mount the folder that holds app.db "
            "to /auth instead.",
            path,
        )
        return sqlite3.connect(f"{uri}&immutable=1", uri=True)

    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True)
        conn.execute("PRAGMA schema_version").fetchone()
    except sqlite3.OperationalError as exc:
        if conn is not None:
            conn.close()
        if path.with_name(f"{path.name}-wal").exists():
            if require_current:
                raise
            _warn_stale_read(
                "CWA database %s cannot be read in place (%s); using an immutable "
                "snapshot, which misses account changes still in app.db-wal.",
                path,
                exc,
            )
        else:
            logger.debug("CWA database %s opened as an immutable snapshot (%s)", path, exc)
        conn = sqlite3.connect(f"{uri}&immutable=1", uri=True)
    return conn


def cwa_role_is_admin(role_flags: int | None) -> bool:
    """Return True when Calibre-Web role flags include the admin role."""
    return bool(int(role_flags or 0) & _CWA_ROLE_ADMIN)


def cwa_download_role_required() -> bool:
    """Return True when only accounts with Calibre-Web's Download role may sign in."""
    return bool(app_config.get("CWA_REQUIRE_DOWNLOAD_ROLE", False))


def cwa_role_may_sign_in(role_flags: int | None) -> bool:
    """Return True when an account with these role flags may sign in to Shelfmark.

    Any account may, unless the Download role is required. Admins are let in either way,
    so turning the setting on cannot lock every admin out.
    """
    if not cwa_download_role_required():
        return True
    return cwa_role_is_admin(role_flags) or bool(int(role_flags or 0) & _CWA_ROLE_DOWNLOAD)


def cwa_session_may_continue(db_path: Path | None, cwa_username: str) -> bool:
    """Return True when a session signed in as this Calibre-Web account may go on.

    Reads app.db only while the Download role is required, so an account that lost the role
    (or was signed in before the setting was turned on) is refused without a user sync.
    Raises when app.db is missing or unreadable, since the role is then unknown.
    """
    if not cwa_download_role_required():
        return True
    if db_path is None:
        msg = "Calibre-Web database is not available"
        raise FileNotFoundError(msg)

    key = (str(db_path), cwa_username)
    now = time.monotonic()
    if _may_sign_in_until.get(key, 0.0) > now:
        return True

    conn = connect_cwa_db(db_path, require_current=True)
    try:
        row = conn.execute("SELECT role FROM user WHERE name = ?", (cwa_username,)).fetchone()
    finally:
        conn.close()

    if row is None or not cwa_role_may_sign_in(row[0]):
        _may_sign_in_until.pop(key, None)
        return False
    if len(_may_sign_in_until) >= _MAY_SIGN_IN_MAX_ENTRIES:
        _may_sign_in_until.clear()
    _may_sign_in_until[key] = now + _MAY_SIGN_IN_TTL_SECONDS
    return True


def _normalize_email(value: object) -> str | None:
    if value is None:
        return None
    email = str(value).strip()
    return email or None


@contextmanager
def disconnect_changed_users(
    user_db: UserDB, ws_manager: WebSocketManager | None
) -> Iterator[None]:
    """Close the live connections of users whose access changes inside the block.

    A Calibre-Web login or sync can take over a local account, change a user's role or
    delete a user. Requests check for that themselves, but an open connection keeps the
    rooms it joined when it connected.
    """
    if ws_manager is None:
        yield
        return

    def access() -> dict[int, tuple[Any, Any]]:
        return {int(u["id"]): (u["session_nonce"], u["role"]) for u in user_db.list_users()}

    before = access()
    try:
        yield
    finally:
        after = access()
        for user_id, old in before.items():
            if after.get(user_id) != old:
                ws_manager.disconnect_user(user_id)


def upsert_cwa_user(
    user_db: UserDB,
    cwa_username: str,
    cwa_email: str | None,
    role: str,
    context: str | None = None,
    other_names: Collection[str] = (),
) -> tuple[dict[str, Any], str]:
    """Create/update a CWA-backed user with collision-safe matching.

    ``other_names`` are the other Calibre-Web usernames; a shared or moved email does not
    take the user one of them already has.
    """
    normalized_email = _normalize_email(cwa_email)
    collision_strategy = "alias" if normalized_email else "takeover"
    user, action = upsert_external_user(
        user_db,
        auth_source="cwa",
        username=cwa_username,
        email=normalized_email,
        role=role,
        allow_email_link=True,
        sync_username=True,
        collision_strategy=collision_strategy,
        alias_suffix=_CWA_ALIAS_SUFFIX,
        context=context,
        other_names=other_names,
    )
    if user is None:
        msg = "Unexpected CWA user sync result: no user returned"
        raise RuntimeError(msg)
    return user, action


def _keep_refused_cwa_user(
    user_db: UserDB,
    username: str,
    email: str | None,
    *,
    cwa_names: set[str],
    claimed_ids: set[int],
) -> int | None:
    """Return the id of the Shelfmark user a refused CWA account already has, if any.

    The user keeps its settings and requests in case the account gets the role back, but not
    an admin role. Its username and email follow the account, as for any other. A user that
    another account owns is never linked: one already claimed in this sync, one named after
    another account, or one of another auth source.
    """
    taken = (cwa_names - {username}) | {
        str(user.get("username") or "")
        for user in user_db.list_users()
        if int(user.get("id") or 0) in claimed_ids
    }

    def is_free(candidate: dict[str, Any] | None) -> bool:
        """Return True when the user is a CWA user that no other account owns."""
        return (
            candidate is not None
            and str(candidate.get("username") or "") not in taken
            and normalize_auth_source(candidate.get("auth_source"), candidate.get("oidc_subject"))
            == AUTH_SOURCE_CWA
        )

    user = user_db.get_user(username=username)
    if not is_free(user):
        user = find_unique_user_by_email(user_db, email)
        if user is not None and is_stored_for(
            str(user.get("username") or ""), cwa_names - {username}, _CWA_ALIAS_SUFFIX
        ):
            user = None
    if not is_free(user):
        # A local user holds the name, so the account may be stored under an alias.
        user = find_existing_alias_user(
            user_db,
            auth_source=AUTH_SOURCE_CWA,
            alias_base=f"{username}{_CWA_ALIAS_SUFFIX}",
            real_names=taken,
        )
    if user is None:
        return None
    user_id = int(user["id"])
    user_db.update_user(
        user_id,
        username=resolve_update_username(
            user_db,
            current_user=user,
            requested_username=username,
            strategy="alias" if email else "takeover",
            alias_suffix=_CWA_ALIAS_SUFFIX,
        ),
        email=email,
        role="user",
    )
    return user_id


def sync_cwa_users_from_rows(
    user_db: UserDB,
    rows: Iterable[tuple[Any, Any, Any]],
) -> dict[str, int]:
    """Sync CWA users from raw `(name, role_flags, email)` rows.

    Accounts that may not sign in are counted as skipped: no user is created for them, and
    one they already have is kept. They are handled after all other accounts, so they cannot
    take a user one of those owns. Users whose CWA account is gone are deleted.
    """
    created = 0
    updated = 0
    skipped = 0
    active_cwa_user_ids: set[int] = set()
    rows = list(rows)
    cwa_names = {str(row[0] or "").strip() for row in rows}
    refused: list[tuple[str, str | None]] = []
    for username, role_flags, email in rows:
        normalized_username = str(username or "").strip()
        if not normalized_username:
            continue

        if not cwa_role_may_sign_in(role_flags):
            refused.append((normalized_username, _normalize_email(email)))
            continue

        role = "admin" if cwa_role_is_admin(role_flags) else "user"
        user, action = upsert_cwa_user(
            user_db,
            cwa_username=normalized_username,
            cwa_email=_normalize_email(email),
            role=role,
            context="cwa_manual_sync",
            other_names=cwa_names - {normalized_username},
        )
        active_cwa_user_ids.add(int(user["id"]))
        if action == "created":
            created += 1
        else:
            updated += 1

    for refused_username, refused_email in refused:
        skipped += 1
        kept_id = _keep_refused_cwa_user(
            user_db,
            refused_username,
            refused_email,
            cwa_names=cwa_names,
            claimed_ids=active_cwa_user_ids,
        )
        if kept_id is not None:
            active_cwa_user_ids.add(kept_id)

    deleted = 0
    for existing_user in user_db.list_users():
        if (
            normalize_auth_source(
                existing_user.get("auth_source"),
                existing_user.get("oidc_subject"),
            )
            != AUTH_SOURCE_CWA
        ):
            continue

        existing_id = int(existing_user.get("id") or 0)
        if existing_id in active_cwa_user_ids:
            continue

        user_db.delete_user(existing_id)
        deleted += 1

    return {
        "created": created,
        "updated": updated,
        "deleted": deleted,
        "skipped": skipped,
        "total": created + updated,
    }
