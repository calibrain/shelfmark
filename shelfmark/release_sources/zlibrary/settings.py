"""Z-Library search settings registration."""

from typing import Any

from shelfmark.core.settings_registry import (
    ActionButton,
    CheckboxField,
    HeadingField,
    NumberField,
    PasswordField,
    SettingsField,
    TagListField,
    TextField,
    register_settings,
)


def _saved_text(key: str) -> str:
    from shelfmark.core.config import config

    value = config.get(key, "")
    return value if isinstance(value, str) else ""


def _resolve_setting_text(current_values: dict[str, Any], key: str) -> str:
    """A text field's submitted value, even an empty one, else the saved value, trimmed.

    Clearing Email in the form has to reach the test as empty, so it uses the saved
    session as the source would after saving.
    """
    value = current_values.get(key)
    if isinstance(value, str):
        return value.strip()
    return _saved_text(key).strip()


def _resolve_secret(current_values: dict[str, Any], key: str, *, strip: bool) -> str:
    """A password field's entered value, else the saved one.

    The form sends a password field empty when it is left unchanged, so an empty value
    means "use the saved one". ``strip`` matches how ``build_client`` reads the setting:
    the password is sent as entered, the session key trimmed.
    """
    value = current_values.get(key)
    secret = value if isinstance(value, str) and value else _saved_text(key)
    return secret.strip() if strip else secret


def _resolve_domains(current_values: dict[str, Any]) -> list[str]:
    """Prefer the domains in the form, then the saved ones, normalized like the source."""
    from shelfmark.release_sources.zlibrary.source import get_domains, normalize_domains

    value = current_values.get("ZLIB_SEARCH_DOMAINS")
    if not isinstance(value, str | list):
        return get_domains()
    return normalize_domains(value)


def _test_zlibrary_connection(current_values: dict[str, Any] | None = None) -> dict[str, Any]:
    """Log in with the current form values and report the daily download allowance."""
    from shelfmark.release_sources.zlibrary.api import ZLibraryClient, ZLibraryError

    current_values = current_values or {}
    domains = _resolve_domains(current_values)
    if not domains:
        return {"success": False, "message": "Add at least one Z-Library domain"}

    client = ZLibraryClient(
        domains,
        email=_resolve_setting_text(current_values, "ZLIB_EMAIL"),
        password=_resolve_secret(current_values, "ZLIB_PASSWORD", strip=False),
        session_user_id=_resolve_setting_text(current_values, "ZLIB_SESSION_USER_ID"),
        session_key=_resolve_secret(current_values, "ZLIB_SESSION_KEY", strip=True),
    )
    if not client.has_account:
        return {
            "success": False,
            "message": "Enter an email and password, or a saved session",
        }

    try:
        if client.email and client.password:
            client.login()
        profile = client.profile()
        # Login and profile can succeed on a domain whose search is still walled off.
        client.search("test", limit=1)
    except ZLibraryError as exc:
        return {"success": False, "message": str(exc)}

    who = f" as {profile.name}" if profile.name else ""
    if profile.downloads_limit is None:
        return {"success": True, "message": f"Logged in{who}"}
    used = profile.downloads_today or 0
    return {
        "success": True,
        "message": (
            f"Logged in{who}. Downloads today: {used} of {profile.downloads_limit}"
            + (" - the daily limit is reached" if profile.limit_reached else "")
        ),
    }


@register_settings("zlibrary_config", "Z-Library Search", icon="download", order=48)
def zlibrary_config_settings() -> list[SettingsField]:
    """Z-Library search configuration settings."""
    enabled = {"field": "ZLIB_SEARCH_ENABLED", "value": True}
    return [
        CheckboxField(
            key="ZLIB_SEARCH_ENABLED",
            label="Enable Z-Library Search",
            description=(
                "Search the Z-Library catalogue directly, including new books Anna's "
                "Archive has not indexed yet, and download them with your Z-Library "
                "account. Free accounts have a daily download limit."
            ),
            default=False,
        ),
        TagListField(
            key="ZLIB_SEARCH_DOMAINS",
            label="Domains",
            description=(
                "Z-Library domains to use, tried in the order listed until one answers. "
                "Later requests start with the domain that last answered and fall back to "
                "the others in this order. Not every domain serves the app API that search "
                "and download use, and some refuse requests from VPN or datacenter addresses."
            ),
            placeholder="https://your-zlibrary-domain.example",
            show_when=enabled,
        ),
        TextField(
            key="ZLIB_EMAIL",
            label="Email",
            description="The email address of your Z-Library account.",
            show_when=enabled,
        ),
        PasswordField(
            key="ZLIB_PASSWORD",
            bound_to=("ZLIB_SEARCH_DOMAINS",),
            label="Password",
            description="Your Z-Library password.",
            show_when=enabled,
        ),
        HeadingField(
            key="zlibrary_session_heading",
            title="Saved Session",
            description=(
                "Z-Library refuses app logins for some accounts. Leave Email or Password "
                "empty and enter the remix_userid and remix_userkey cookies of a browser "
                "signed in to Z-Library instead."
            ),
            show_when=enabled,
        ),
        TextField(
            key="ZLIB_SESSION_USER_ID",
            label="User ID",
            description=(
                "The remix_userid cookie of a browser signed in to Z-Library. Used when "
                "Email or Password is empty."
            ),
            show_when=enabled,
        ),
        PasswordField(
            key="ZLIB_SESSION_KEY",
            bound_to=("ZLIB_SEARCH_DOMAINS",),
            label="User Key",
            description="The remix_userkey cookie from the same browser session.",
            show_when=enabled,
        ),
        ActionButton(
            key="test_zlibrary",
            sends=("ZLIB_PASSWORD", "ZLIB_SESSION_KEY"),
            label="Test Login",
            description="Log in to Z-Library and show today's download count.",
            style="primary",
            callback=_test_zlibrary_connection,
            show_when=enabled,
        ),
        NumberField(
            key="ZLIB_SEARCH_MAX_RESULTS",
            label="Max Results",
            description="Maximum number of results to request per search (1-100).",
            default=25,
            min_value=1,
            max_value=100,
            show_when=enabled,
        ),
    ]
