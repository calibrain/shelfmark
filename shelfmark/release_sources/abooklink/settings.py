"""abook.link settings registration and connection test."""

from __future__ import annotations

from typing import Any

from shelfmark.core.settings_registry import (
    ActionButton,
    CheckboxField,
    HeadingField,
    NumberField,
    PasswordField,
    SettingsField,
    TextField,
    register_settings,
)


def _norm(value: Any) -> str:
    """Stripped string value."""
    return str(value or "").strip()


def _test_abooklink_connection(
    current_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate the API key and report scopes/limits from /capabilities."""
    from shelfmark.core.config import config
    from shelfmark.release_sources.abooklink.api import (
        AbookLinkApiError,
        AbookLinkClient,
    )

    values = current_values or {}
    api_key = _norm(values.get("ABOOKLINK_API_KEY")) or _norm(config.get("ABOOKLINK_API_KEY", ""))
    if not api_key:
        return {"success": False, "message": "API key is required"}

    try:
        caps = AbookLinkClient(api_key).capabilities()
    except AbookLinkApiError as exc:
        if exc.status in (401, 403):
            return {"success": False, "message": f"abook.link rejected the key: {exc}"}
        return {"success": False, "message": f"Could not reach abook.link: {exc}"}

    details: list[str] = []
    scopes = caps.get("scopes") or caps.get("capabilities") or []
    scope_names: list[str] = []
    if isinstance(scopes, dict):
        scope_names = [str(k) for k, v in scopes.items() if v]
    elif isinstance(scopes, list):
        scope_names = [str(s) for s in scopes]
    details.append(f"Scopes: {', '.join(scope_names) if scope_names else 'not reported'}")

    for key in (
        "dailyUnlockLimit",
        "unlockLimit",
        "dailyUnlockRemaining",
        "unlocksRemaining",
        "rateLimitPerMinute",
        "boards",
    ):
        if key in caps and caps[key] not in (None, "", []):
            value = caps[key]
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value[:12])
            details.append(f"{key}: {value}")

    if not scope_names:
        return {
            "success": True,
            "message": "Connected to abook.link (scopes not reported - cannot confirm unlock permission)",
            "details": details,
        }
    can_unlock = "releases:unlock" in scope_names
    if can_unlock:
        message = "Connected to abook.link"
    else:
        message = (
            "Connected, but this key cannot unlock releases. Create a "
            "'Look up and unlock' key under abook.link Settings -> Security -> API keys."
        )
    return {"success": can_unlock, "message": message, "details": details}


@register_settings(
    name="abooklink_config",
    display_name="abook.link",
    icon="download",
    order=46,
)
def abooklink_config_settings() -> list[SettingsField]:
    """abook.link release source settings."""
    return [
        HeadingField(
            key="abooklink_heading",
            title="abook.link",
            description=(
                "Search the abook.link audiobook catalogue. Searching is free; a release "
                "is unlocked (a 'thank') only when you download it. The key needs the "
                "'Look up and unlock' permission."
            ),
        ),
        CheckboxField(
            key="ABOOKLINK_ENABLED",
            label="Enable abook.link",
            description="Include abook.link in audiobook release searches.",
            default=False,
        ),
        PasswordField(
            key="ABOOKLINK_API_KEY",
            bound_to=(),
            label="API Key",
            description=(
                "abook.link Settings -> Security -> API keys. Keys start with abook_ "
                "and expire after 30 days, 90 days, 180 days or 1 year (your choice "
                "when creating the key)."
            ),
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        ActionButton(
            key="test_abooklink",
            sends=("ABOOKLINK_API_KEY",),
            label="Test Connection",
            description="Check the API key, its scopes and your unlock allowance",
            style="primary",
            callback=_test_abooklink_connection,
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        NumberField(
            key="ABOOKLINK_SEARCH_LIMIT",
            label="Results per Search",
            description="How many abook.link releases to request per search (1-100).",
            default=20,
            min_value=1,
            max_value=100,
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        HeadingField(
            key="abooklink_nntp_heading",
            title="Usenet header search",
            description=(
                "After unlocking, the NZB is built from Usenet article headers. Use the "
                "same provider you download from (a good retention is recommended)."
            ),
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        TextField(
            key="ABOOKLINK_NNTP_HOST",
            label="NNTP Server",
            description="Usenet provider hostname for header lookups.",
            placeholder="news.example.net",
            required=True,
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        NumberField(
            key="ABOOKLINK_NNTP_PORT",
            label="NNTP Port",
            description="563 for SSL (recommended), 119 for plaintext.",
            default=563,
            min_value=1,
            max_value=65535,
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        CheckboxField(
            key="ABOOKLINK_NNTP_SSL",
            label="Use SSL/TLS",
            description=(
                "Encrypt the NNTP connection (port 563). Disabling SSL/TLS sends your "
                "NNTP username and password over the network in cleartext."
            ),
            default=True,
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        TextField(
            key="ABOOKLINK_NNTP_USER",
            label="NNTP Username",
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        PasswordField(
            key="ABOOKLINK_NNTP_PASS",
            bound_to=("ABOOKLINK_NNTP_HOST", "ABOOKLINK_NNTP_USER"),
            label="NNTP Password",
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
        TextField(
            key="ABOOKLINK_NEWSGROUP",
            label="Newsgroup",
            description=(
                "Group the releases are posted to (abook.link default is alt.binaries.mp3.abooks)."
            ),
            placeholder="alt.binaries.mp3.abooks",
            show_when={"field": "ABOOKLINK_ENABLED", "value": True},
        ),
    ]
