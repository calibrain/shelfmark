"""Authentication settings registration."""

from typing import TYPE_CHECKING, Any

from shelfmark.config.migrations import migrate_security_settings
from shelfmark.config.security_handlers import (
    check_oidc_connection,
    on_save_security,
)
from shelfmark.core.config import config as app_config
from shelfmark.core.logger import setup_logger
from shelfmark.core.settings_registry import (
    ActionButton,
    CheckboxField,
    CustomComponentField,
    PasswordField,
    SelectField,
    SettingsField,
    TagListField,
    TextField,
    load_config_file,
    register_on_save,
    register_settings,
)
from shelfmark.core.user_db import sync_builtin_admin_user

if TYPE_CHECKING:
    from collections.abc import Callable

logger = setup_logger(__name__)


def _auth_condition(auth_method: str) -> dict[str, str]:
    return {"field": "AUTH_METHOD", "value": auth_method}


def _auth_field(factory: Callable[..., Any], auth_method: str, **kwargs: Any) -> Any:
    return factory(show_when=_auth_condition(auth_method), **kwargs)


def _migrate_security_settings() -> None:
    from shelfmark.core.settings_registry import (
        _ensure_config_dir,
        _get_config_file_path,
        save_config_file,
    )

    def _save_users_config(values: dict[str, Any]) -> None:
        save_config_file("users", values)

    migrate_security_settings(
        load_security_config=lambda: load_config_file("security"),
        load_users_config=lambda: load_config_file("users"),
        save_users_config=_save_users_config,
        ensure_config_dir=lambda: _ensure_config_dir("security"),
        get_config_path=lambda: _get_config_file_path("security"),
        sync_builtin_admin_user=sync_builtin_admin_user,
        logger=logger,
    )


def _on_save_security(values: dict[str, Any]) -> dict[str, Any]:
    return on_save_security(values)


def _test_oidc_connection(current_values: dict[str, Any] | None = None) -> dict[str, Any]:
    return check_oidc_connection(
        load_security_config=lambda: {
            "OIDC_DISCOVERY_URL": app_config.get("OIDC_DISCOVERY_URL", ""),
        },
        current_values=current_values or {},
        logger=logger,
    )


@register_settings("security", "Security", icon="shield", order=5)
def security_settings() -> list[SettingsField]:
    """Security and authentication settings."""
    from shelfmark.config.env import CWA_DB_PATH, DISABLE_LOCAL_AUTH

    cwa_db_available = CWA_DB_PATH is not None and CWA_DB_PATH.exists()

    auth_method_options = [
        {"label": "No Authentication", "value": "none"},
        {"label": "Local", "value": "builtin"},
        {"label": "Proxy Authentication", "value": "proxy"},
        {"label": "OIDC (OpenID Connect)", "value": "oidc"},
        {"label": "Calibre-Web Database", "value": "cwa"},
    ]

    fields = [
        SelectField(
            key="AUTH_METHOD",
            label="Authentication Method",
            description=(
                "Select the authentication method for accessing Shelfmark. "
                "Restart container after changing Calibre-Web passwords."
            ),
            options=auth_method_options,
            default="none",
        ),
        CustomComponentField(
            key="builtin_admin_requirement",
            component="oidc_admin_hint",
            label="A local admin account is required before Local authentication can be enabled.",
            show_when=_auth_condition("builtin"),
        ),
        *(
            []
            if DISABLE_LOCAL_AUTH
            else [
                CustomComponentField(
                    key="oidc_admin_requirement",
                    component="oidc_admin_hint",
                    label="A local admin account is required before OIDC can be enabled.",
                    show_when=_auth_condition("oidc"),
                ),
            ]
        ),
        *(
            []
            if cwa_db_available
            else [
                CustomComponentField(
                    key="cwa_db_missing",
                    component="oidc_admin_hint",
                    label=(
                        "Calibre-Web database not detected. Mount your app.db to "
                        "/auth/app.db to enable this method. Sign-in fails until the "
                        "database is available."
                    ),
                    show_when=_auth_condition("cwa"),
                ),
            ]
        ),
        ActionButton(
            key="open_users_tab",
            label="Go to Users",
            description="Configure local users and admin access in the Users tab.",
            style="primary",
            show_when={"field": "AUTH_METHOD", "value": ["builtin", "oidc"]},
        ),
        _auth_field(
            CheckboxField,
            "cwa",
            key="CWA_REQUIRE_DOWNLOAD_ROLE",
            label="Require the Download Role",
            description=(
                "Only let Calibre-Web accounts with the Download role sign in. Calibre-Web "
                "admins can always sign in. Accounts without the role are signed out, and "
                "syncing users no longer adds them."
            ),
            default=False,
        ),
        _auth_field(
            TextField,
            "proxy",
            key="PROXY_AUTH_USER_HEADER",
            label="Proxy Auth User Header",
            description="The HTTP header your proxy uses to pass the authenticated username.",
            placeholder="e.g. X-Auth-User",
            default="X-Auth-User",
        ),
        _auth_field(
            TextField,
            "proxy",
            key="PROXY_AUTH_LOGOUT_URL",
            label="Proxy Auth Logout URL",
            description="The URL to redirect users to for logging out. Leave empty to disable logout functionality.",
            placeholder="https://myauth.example.com/logout",
            default="",
        ),
        _auth_field(
            TextField,
            "proxy",
            key="PROXY_AUTH_ADMIN_GROUP_HEADER",
            label="Proxy Auth Admin Group Header",
            description="Optional: header your proxy uses to pass user groups/roles.",
            placeholder="e.g. X-Auth-Groups",
            default="X-Auth-Groups",
        ),
        _auth_field(
            TextField,
            "proxy",
            key="PROXY_AUTH_ADMIN_GROUP_NAME",
            label="Proxy Auth Admin Group",
            description="Optional: users in this group are treated as admins. Leave blank to skip group-based admin detection.",
            placeholder="e.g. admins",
            default="",
        ),
        _auth_field(
            SelectField,
            "proxy",
            key="PROXY_AUTH_DEFAULT_ROLE",
            label="Proxy Auth Default Role",
            description="Role for users the proxy authenticates for the first time when no admin group is configured. The first account is always an admin so the instance is never left without one.",
            options=[
                {"value": "user", "label": "User"},
                {"value": "admin", "label": "Admin"},
            ],
            default="user",
        ),
    ]

    fields.append(
        CustomComponentField(
            key="oidc_callback_url",
            component="settings_label",
            label="Callback URL",
            description="{origin}/api/auth/oidc/callback",
            show_when=_auth_condition("oidc"),
        )
    )

    oidc_specs = [
        (
            TextField,
            {
                "key": "OIDC_DISCOVERY_URL",
                "label": "Discovery URL",
                "description": "OpenID Connect discovery endpoint URL. Usually ends with /.well-known/openid-configuration.",
                "placeholder": "https://auth.example.com/.well-known/openid-configuration",
                "required": True,
            },
        ),
        (
            TextField,
            {
                "key": "OIDC_CLIENT_ID",
                "label": "Client ID",
                "description": "OAuth2 client ID from your identity provider.",
                "placeholder": "shelfmark",
                "required": True,
            },
        ),
        (
            PasswordField,
            {
                "key": "OIDC_CLIENT_SECRET",
                "label": "Client Secret",
                "description": "OAuth2 client secret from your identity provider.",
                "required": True,
                # Sign-in sends it to the token endpoint the discovery document names.
                "bound_to": ("OIDC_DISCOVERY_URL",),
            },
        ),
        (
            TagListField,
            {
                "key": "OIDC_SCOPES",
                "label": "Scopes",
                "description": (
                    "OAuth2 scopes to request from the identity provider. Essential scopes are "
                    "always included, and the group claim is added automatically when admin group "
                    "authorization and Request Group Claim as Scope are enabled."
                ),
                "default": ["openid", "email", "profile"],
            },
        ),
        (
            TextField,
            {
                "key": "OIDC_GROUP_CLAIM",
                "label": "Group Claim Name",
                "description": "The name of the claim in the ID token that contains user groups.",
                "placeholder": "groups",
                "default": "groups",
            },
        ),
        (
            TextField,
            {
                "key": "OIDC_DISPLAY_NAME_CLAIM",
                "label": "Display Name Claim",
                "description": (
                    "The name of the claim in the ID token or userinfo response to use for the "
                    "user's display name. Falls back to the standard 'name' claim if missing."
                ),
                "placeholder": "name",
                "default": "name",
            },
        ),
        (
            TextField,
            {
                "key": "OIDC_AVATAR_CLAIM",
                "label": "Avatar Claim",
                "description": (
                    "The name of the claim that holds the URL of the user's avatar image. Only "
                    "http and https URLs are used. A custom claim missing from the ID token is "
                    "looked up in the userinfo response; the default, 'picture', is not."
                ),
                "placeholder": "picture",
                "default": "picture",
            },
        ),
        (
            TextField,
            {
                "key": "OIDC_ADMIN_GROUP",
                "label": "Admin Group Name",
                "description": "Users in this group will be given admin access (if enabled below). Leave empty to use database roles only.",
                "placeholder": "shelfmark-admins",
                "default": "",
            },
        ),
        (
            CheckboxField,
            {
                "key": "OIDC_USE_ADMIN_GROUP",
                "label": "Use Admin Group for Authorization",
                "description": "When enabled, users in the Admin Group are granted admin access. When disabled, admin access is determined solely by database roles.",
                "default": True,
            },
        ),
        (
            CheckboxField,
            {
                "key": "OIDC_REQUEST_GROUP_SCOPE",
                "label": "Request Group Claim as Scope",
                "description": (
                    "Automatically request the Group Claim Name as an OAuth2 scope when admin "
                    "group authorization is enabled. Disable if your provider returns the group "
                    "claim without accepting it as a scope (e.g. Tailscale tsidp). If the claim is "
                    "already listed in Scopes, remove it there too."
                ),
                "default": True,
            },
        ),
        (
            CheckboxField,
            {
                "key": "OIDC_AUTO_PROVISION",
                "label": "Auto-Provision Users",
                "description": "Automatically create a user account on first OIDC login. When disabled, users must be pre-created by an admin.",
                "default": True,
            },
        ),
        (
            TextField,
            {
                "key": "OIDC_BUTTON_LABEL",
                "label": "Login Button Label",
                "description": "Custom label for the OIDC sign-in button on the login page.",
                "placeholder": "Sign in with OIDC",
                "default": "",
            },
        ),
    ]
    fields.extend(_auth_field(factory, "oidc", **spec) for factory, spec in oidc_specs)
    fields.append(
        ActionButton(
            key="test_oidc",
            # Fetches the discovery document and JWKS, not the client secret.
            sends=(),
            label="Test Connection",
            description="Fetch the OIDC discovery document and validate configuration.",
            style="primary",
            callback=_test_oidc_connection,
            show_when=_auth_condition("oidc"),
        )
    )
    fields.append(
        CustomComponentField(
            key="oidc_env_info",
            component="oidc_env_info",
            label="Environment-Only Options",
            description="These options can only be set via environment variables because changing them through the UI could lock you out of the application.",
            wrap_in_field_wrapper=True,
            show_when=_auth_condition("oidc"),
        )
    )
    return fields


register_on_save("security", _on_save_security)
