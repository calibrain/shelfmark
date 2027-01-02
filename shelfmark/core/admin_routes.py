"""Admin user management API routes.

Registers /api/admin/users CRUD endpoints for managing users.
All endpoints require admin session.
"""

from __future__ import annotations

from functools import wraps
from typing import TYPE_CHECKING, Any, ParamSpec

from flask import Flask, Response, g, jsonify, request, session
from werkzeug.security import generate_password_hash

from shelfmark.config.booklore_settings import (
    get_booklore_library_options,
    get_booklore_path_options,
)
from shelfmark.config.env import CWA_DB_PATH, DISABLE_LOCAL_AUTH
from shelfmark.core.admin_settings_routes import (
    register_admin_settings_routes,
    validate_user_settings,
)
from shelfmark.core.auth_modes import (
    AUTH_SOURCE_BUILTIN,
    AUTH_SOURCE_CWA,
    AUTH_SOURCE_OIDC,
    AUTH_SOURCE_PROXY,
    is_user_active_for_auth_mode,
    load_active_auth_mode,
    normalize_auth_source,
)
from shelfmark.core.avatar_routes import avatar_path
from shelfmark.core.config import config as app_config
from shelfmark.core.cross_format_routes import register_cross_format_routes
from shelfmark.core.cwa_user_sync import (
    connect_cwa_db,
    cwa_download_role_required,
    disconnect_changed_users,
    sync_cwa_users_from_rows,
)
from shelfmark.core.logger import setup_logger
from shelfmark.core.request_helpers import get_session_db_user_id
from shelfmark.core.session_auth import SESSION_NONCE_KEY, stamp_session_nonce
from shelfmark.core.user_settings_overrides import mask_secret_settings

if TYPE_CHECKING:
    from collections.abc import Callable

    from flask.typing import ResponseReturnValue

    from shelfmark.api.websocket import WebSocketManager
    from shelfmark.core.user_db import UserDB

P = ParamSpec("P")

logger = setup_logger(__name__)
MIN_PASSWORD_LENGTH = 4
_CONFIG_REFRESH_ERRORS = (ImportError, OSError, RuntimeError, TypeError, ValueError)

__all__ = [
    "get_booklore_library_options",
    "get_booklore_path_options",
    "register_admin_routes",
    "validate_user_settings",
]


def _get_user_edit_capabilities(
    user: dict[str, Any],
    security_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return backend-authored capability flags for the user edit form."""
    auth_source = normalize_auth_source(
        user.get("auth_source"),
        user.get("oidc_subject"),
    )
    oidc_use_admin_group = bool(
        (security_config or {}).get(
            "OIDC_USE_ADMIN_GROUP",
            app_config.get("OIDC_USE_ADMIN_GROUP", True),
        )
    )
    role_managed_by_oidc_group = auth_source == AUTH_SOURCE_OIDC and oidc_use_admin_group
    can_edit_role = auth_source == AUTH_SOURCE_BUILTIN or (
        auth_source == AUTH_SOURCE_OIDC and not role_managed_by_oidc_group
    )

    return {
        "authSource": auth_source,
        "canSetPassword": auth_source == AUTH_SOURCE_BUILTIN,
        "canEditRole": can_edit_role,
        "canEditEmail": auth_source in {AUTH_SOURCE_BUILTIN, AUTH_SOURCE_PROXY},
        "canEditDisplayName": auth_source != AUTH_SOURCE_OIDC,
    }


def _sanitize_user(user: dict) -> dict:
    """Remove sensitive fields from user dict before returning to client."""
    sanitized = dict(user)
    sanitized.pop("password_hash", None)
    sanitized.pop(SESSION_NONCE_KEY, None)
    sanitized["avatar_path"] = avatar_path(sanitized)
    sanitized.pop("avatar_url", None)
    return sanitized


def _oidc_role_management_message(security_config: dict[str, Any] | None = None) -> str:
    admin_group = (security_config or {}).get(
        "OIDC_ADMIN_GROUP",
        app_config.get("OIDC_ADMIN_GROUP", ""),
    )
    if admin_group:
        return (
            "Admin roles for OIDC users are managed by the "
            f"'{admin_group}' group in your identity provider"
        )
    return (
        "Disable 'Use Admin Group for Authorization' in security settings to manage roles manually"
    )


def _serialize_user(
    user: dict[str, Any],
    auth_method: str,
    security_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sanitize and enrich a user payload for API responses."""
    payload = _sanitize_user(user)
    payload["auth_source"] = normalize_auth_source(
        payload.get("auth_source"),
        payload.get("oidc_subject"),
    )
    payload["is_active"] = is_user_active_for_auth_mode(payload, auth_method)
    payload["edit_capabilities"] = _get_user_edit_capabilities(
        payload,
        security_config=security_config,
    )
    return payload


_LAST_LOCAL_ADMIN_MESSAGE = (
    "Local and OIDC authentication need a local admin account with a password. "
    "Create another local admin first, or change the authentication method."
)


def _is_last_local_password_admin(user_db: UserDB, user: dict[str, Any]) -> bool:
    """Return True when *user* is the only admin who can sign in with a password."""
    if user.get("role") != "admin" or not user.get("password_hash"):
        return False
    return not any(
        other["id"] != user["id"] and other.get("role") == "admin" and other.get("password_hash")
        for other in user_db.list_users()
    )


def _auth_mode_requires_local_admin(auth_mode: str) -> bool:
    """Return whether the active auth mode relies on a local password admin."""
    return auth_mode in {AUTH_SOURCE_BUILTIN, AUTH_SOURCE_OIDC} and not DISABLE_LOCAL_AUTH


def _sync_all_cwa_users(user_db: UserDB) -> dict[str, int]:
    """Sync all users from the Calibre-Web database into users.db."""
    if not CWA_DB_PATH or not CWA_DB_PATH.exists():
        msg = "Calibre-Web database is not available"
        raise FileNotFoundError(msg)

    conn = connect_cwa_db(CWA_DB_PATH, require_current=cwa_download_role_required())
    try:
        cur = conn.cursor()
        cur.execute("SELECT name, role, email FROM user")
        rows = cur.fetchall()
    finally:
        conn.close()

    return sync_cwa_users_from_rows(user_db, rows)


def register_admin_routes(
    app: Flask,
    user_db: UserDB,
    *,
    ws_manager: WebSocketManager | None = None,
) -> None:
    """Register admin user management routes on the Flask app."""

    def _disconnect_live_sockets(user_id: int) -> None:
        """Drop the user's open Socket.IO connections so they reconnect under the new rules.

        A socket joined its room with the session it connected with; reconnecting checks
        that session again (see socket_handlers).
        """
        if ws_manager is not None:
            ws_manager.disconnect_user(user_id)

    def _require_admin(
        f: Callable[P, ResponseReturnValue],
    ) -> Callable[P, ResponseReturnValue]:
        """Require an admin session for admin routes.

        In no-auth mode, everyone has access (is_admin defaults True).
        In auth-required modes, requires an authenticated session with admin role.
        Caches the resolved auth_mode in ``g.auth_mode`` for the request.
        """

        @wraps(f)
        def decorated(*args: P.args, **kwargs: P.kwargs) -> ResponseReturnValue:
            auth_mode = load_active_auth_mode()
            g.auth_mode = auth_mode
            if auth_mode != "none":
                if "user_id" not in session:
                    return jsonify({"error": "Authentication required"}), 401
                if not session.get("is_admin", False):
                    return jsonify({"error": "Admin access required"}), 403
            return f(*args, **kwargs)

        return decorated

    @app.route("/api/admin/users", methods=["GET"])
    @_require_admin
    def admin_list_users() -> Response | tuple[Response, int]:
        """List all users."""
        users = user_db.list_users()
        auth_mode = g.auth_mode
        return jsonify([_serialize_user(u, auth_mode) for u in users])

    @app.route("/api/admin/users", methods=["POST"])
    @_require_admin
    def admin_create_user() -> Response | tuple[Response, int]:
        """Create a new user with password authentication."""
        data = request.get_json() or {}
        auth_mode = g.auth_mode

        username = (data.get("username") or "").strip()
        password = data.get("password", "")
        email = (data.get("email") or "").strip() or None
        display_name = (data.get("display_name") or "").strip() or None
        role = data.get("role", "user")

        if auth_mode in {AUTH_SOURCE_PROXY, AUTH_SOURCE_CWA}:
            return jsonify(
                {
                    "error": "Local user creation is disabled in this authentication mode",
                    "message": (
                        "Users are provisioned by your external authentication source. "
                        "Switch to builtin or OIDC mode to create local users."
                    ),
                }
            ), 400

        if not username:
            return jsonify({"error": "Username is required"}), 400
        if not password or len(password) < MIN_PASSWORD_LENGTH:
            return jsonify(
                {"error": f"Password must be at least {MIN_PASSWORD_LENGTH} characters"}
            ), 400
        if role not in ("admin", "user"):
            return jsonify({"error": "Role must be 'admin' or 'user'"}), 400

        # First user is always admin
        existing_users = user_db.list_users()
        if not existing_users:
            role = "admin"

        # Check if username already exists
        if user_db.get_user(username=username):
            return jsonify({"error": "Username already exists"}), 409

        password_hash = generate_password_hash(password)
        try:
            user = user_db.create_user(
                username=username,
                password_hash=password_hash,
                email=email,
                display_name=display_name,
                auth_source=AUTH_SOURCE_BUILTIN,
                role=role,
            )
        except ValueError:
            return jsonify({"error": "Username already exists"}), 409
        logger.info(
            "Shelfmark user created (source=manual_admin_create, created_by=%s, username=%s, role=%s, auth_source=%s)",
            session.get("user_id", "unknown"),
            username,
            role,
            AUTH_SOURCE_BUILTIN,
        )
        return jsonify(
            _serialize_user(
                user,
                g.auth_mode,
            )
        ), 201

    @app.route("/api/admin/users/<int:user_id>", methods=["GET"])
    @_require_admin
    def admin_get_user(user_id: int) -> Response | tuple[Response, int]:
        """Get a user by ID with their settings."""
        user = user_db.get_user(user_id=user_id)
        if not user:
            return jsonify({"error": "User not found"}), 404

        result = _serialize_user(
            user,
            g.auth_mode,
        )
        result["settings"] = mask_secret_settings(user_db.get_user_settings(user_id))
        return jsonify(result)

    @app.route("/api/admin/users/<int:user_id>", methods=["PUT"])
    @_require_admin
    def admin_update_user(user_id: int) -> Response | tuple[Response, int]:
        """Update user fields and/or settings."""
        user = user_db.get_user(user_id=user_id)
        if not user:
            return jsonify({"error": "User not found"}), 404

        data = request.get_json() or {}
        auth_source = normalize_auth_source(
            user.get("auth_source"),
            user.get("oidc_subject"),
        )
        capabilities = _get_user_edit_capabilities(user)

        # Handle optional password update
        password = data.get("password", "")
        password_hash: str | None = None
        if password:
            if not capabilities["canSetPassword"]:
                return jsonify(
                    {
                        "error": f"Cannot set password for {auth_source.upper()} users",
                        "message": "Password authentication is only available for local users.",
                    }
                ), 400
            if len(password) < MIN_PASSWORD_LENGTH:
                return jsonify(
                    {"error": f"Password must be at least {MIN_PASSWORD_LENGTH} characters"}
                ), 400
            password_hash = generate_password_hash(password)

        # Update user fields
        user_fields = {}
        for field in ("role", "email", "display_name"):
            if field in data:
                user_fields[field] = data[field]

        if "role" in user_fields and user_fields["role"] not in ("admin", "user"):
            return jsonify({"error": "Role must be 'admin' or 'user'"}), 400

        role_changed = "role" in user_fields and user_fields["role"] != user.get("role")
        email_changed = "email" in user_fields and user_fields["email"] != user.get("email")
        display_name_changed = "display_name" in user_fields and user_fields[
            "display_name"
        ] != user.get("display_name")

        if role_changed and not capabilities["canEditRole"]:
            if auth_source == AUTH_SOURCE_OIDC:
                return jsonify(
                    {
                        "error": "Cannot change role for OIDC user when group-based authorization is enabled",
                        "message": _oidc_role_management_message(),
                    }
                ), 400

            return jsonify(
                {
                    "error": f"Cannot change role for {auth_source.upper()} users",
                    "message": "Role is managed by the external authentication source.",
                }
            ), 400

        if email_changed and not capabilities["canEditEmail"]:
            if auth_source == AUTH_SOURCE_CWA:
                return jsonify(
                    {
                        "error": "Cannot change email for CWA users",
                        "message": "Email is synced from Calibre-Web.",
                    }
                ), 400

            return jsonify(
                {
                    "error": "Cannot change email for OIDC users",
                    "message": "Email is managed by your identity provider.",
                }
            ), 400

        if display_name_changed and not capabilities["canEditDisplayName"]:
            return jsonify(
                {
                    "error": "Cannot change display name for OIDC users",
                    "message": "Display name is managed by your identity provider.",
                }
            ), 400

        if (
            role_changed
            and user_fields["role"] != "admin"
            and _auth_mode_requires_local_admin(g.auth_mode)
            and _is_last_local_password_admin(user_db, user)
        ):
            return jsonify(
                {
                    "error": "Cannot remove admin role from the last local admin account",
                    "message": _LAST_LOCAL_ADMIN_MESSAGE,
                }
            ), 400

        # Avoid unnecessary writes for no-op field updates.
        for field in ("role", "email", "display_name"):
            if field in user_fields and user_fields[field] == user.get(field):
                user_fields.pop(field)

        # Validate per-user settings
        validated_settings: dict[str, Any] | None = None
        if "settings" in data:
            if not isinstance(data["settings"], dict):
                return jsonify({"error": "Settings must be an object"}), 400

            validated_settings, validation_errors = validate_user_settings(data["settings"])
            if validation_errors:
                return jsonify(
                    {
                        "error": "Invalid settings payload",
                        "details": validation_errors,
                    }
                ), 400

        # Apply the writes only once the whole payload has been accepted.
        if password_hash is not None:
            user_fields["password_hash"] = password_hash

        if user_fields:
            user_db.update_user(user_id, **user_fields)

        # A new password revokes the user's sessions (update_user rotates the nonce). An admin
        # setting their own password keeps the session they did it from.
        is_self = get_session_db_user_id(session) == user_id
        if role_changed or (password_hash is not None and not is_self):
            _disconnect_live_sockets(user_id)

        if validated_settings is not None:
            user_db.set_user_settings(user_id, validated_settings)
            # Ensure runtime reads see updated per-user overrides immediately.
            try:
                app_config.refresh(force=True)
            except _CONFIG_REFRESH_ERRORS as exc:
                logger.warning(
                    "Updated settings for user %s but failed to refresh runtime config: %s",
                    user_id,
                    exc,
                )

        updated = user_db.get_user(user_id=user_id)
        if not isinstance(updated, dict):
            return jsonify({"error": "User not found"}), 404
        if password_hash is not None and is_self:
            stamp_session_nonce(session, updated)
        result = _serialize_user(
            updated,
            g.auth_mode,
        )
        result["settings"] = mask_secret_settings(user_db.get_user_settings(user_id))
        logger.info("Admin updated user %s", user_id)
        return jsonify(result)

    @app.route("/api/admin/users/sync-cwa", methods=["POST"])
    @_require_admin
    def admin_sync_cwa_users() -> Response | tuple[Response, int]:
        """Manually sync users from Calibre-Web into users.db."""
        if g.auth_mode != AUTH_SOURCE_CWA:
            return jsonify(
                {
                    "error": "CWA sync is only available when CWA authentication is enabled",
                }
            ), 400

        try:
            with disconnect_changed_users(user_db, ws_manager):
                summary = _sync_all_cwa_users(user_db)
        except FileNotFoundError:
            return jsonify(
                {
                    "error": "Calibre-Web database is not available",
                    "message": "Verify app.db is mounted and readable at /auth/app.db.",
                }
            ), 503
        except Exception:
            logger.exception("Failed to sync CWA users")
            return jsonify(
                {
                    "error": "Failed to sync users from Calibre-Web",
                }
            ), 500

        message = (
            f"Synced {summary['total']} CWA users "
            f"({summary['created']} created, {summary['updated']} updated, "
            f"{summary.get('deleted', 0)} deleted)."
        )
        if summary["skipped"]:
            message += f" Skipped {summary['skipped']} without the Download role."
        logger.info(message)
        return jsonify(
            {
                "success": True,
                "message": message,
                **summary,
            }
        )

    register_admin_settings_routes(app, user_db, _require_admin)
    register_cross_format_routes(app, _require_admin)

    @app.route("/api/admin/users/<int:user_id>", methods=["DELETE"])
    @_require_admin
    def admin_delete_user(user_id: int) -> Response | tuple[Response, int]:
        """Delete a user."""
        # Prevent self-deletion
        if session.get("db_user_id") == user_id:
            return jsonify({"error": "Cannot delete your own account"}), 400

        user = user_db.get_user(user_id=user_id)
        if not user:
            return jsonify({"error": "User not found"}), 404

        auth_source = normalize_auth_source(
            user.get("auth_source"),
            user.get("oidc_subject"),
        )
        if auth_source == AUTH_SOURCE_CWA and auth_source == g.auth_mode:
            return jsonify(
                {
                    "error": f"Cannot delete active {auth_source.upper()} users",
                    "message": f"{auth_source.upper()} users are automatically re-provisioned on login.",
                }
            ), 400

        if _auth_mode_requires_local_admin(g.auth_mode) and _is_last_local_password_admin(
            user_db, user
        ):
            return jsonify(
                {
                    "error": "Cannot delete the last local admin account",
                    "message": _LAST_LOCAL_ADMIN_MESSAGE,
                }
            ), 400

        user_db.delete_user(user_id)
        _disconnect_live_sockets(user_id)
        logger.info("Admin deleted user %s: %s", user_id, user["username"])
        return jsonify({"success": True})
