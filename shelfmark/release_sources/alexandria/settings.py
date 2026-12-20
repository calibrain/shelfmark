"""Alexandria settings registration."""

from typing import Any

from shelfmark.core.settings_registry import (
    ActionButton,
    CheckboxField,
    NumberField,
    SettingsField,
    TextField,
    register_settings,
)


def _test_alexandria_connection(current_values: dict[str, Any] | None = None) -> dict[str, Any]:
    """Query Alexandria's health endpoint with the current form URL and report its index."""
    from shelfmark.core.config import config
    from shelfmark.core.utils import normalize_http_url
    from shelfmark.release_sources.alexandria.source import check_health

    current_values = current_values or {}
    raw_url = current_values.get("ALEXANDRIA_URL")
    if not isinstance(raw_url, str):
        raw_url = config.get("ALEXANDRIA_URL", "")
    url = normalize_http_url(raw_url if isinstance(raw_url, str) else "")
    if not url:
        return {"success": False, "message": "Alexandria URL is required"}
    if not url.startswith(("http://", "https://")):
        return {"success": False, "message": "Alexandria URL must start with http:// or https://"}

    health = check_health(url)
    if health is None:
        return {"success": False, "message": f"Could not reach Alexandria at {url}"}
    records = health.get("records")
    if isinstance(records, int) and not isinstance(records, bool):
        return {"success": True, "message": f"Connected to Alexandria ({records:,} records)"}
    return {"success": True, "message": "Connected to Alexandria"}


@register_settings("alexandria_config", "Alexandria", icon="book", order=48)
def alexandria_config_settings() -> list[SettingsField]:
    """Alexandria index configuration settings."""
    enabled = {"field": "ALEXANDRIA_ENABLED", "value": True}
    return [
        CheckboxField(
            key="ALEXANDRIA_ENABLED",
            label="Enable Alexandria",
            description=(
                "Search a self-hosted Alexandria index of Anna's Archive metadata and "
                "download individual books through it. Requires a running Alexandria "
                "server."
            ),
            default=False,
        ),
        TextField(
            key="ALEXANDRIA_URL",
            label="Alexandria URL",
            description="Base URL of the Alexandria server, for example http://localhost:8473.",
            default="http://localhost:8473",
            placeholder="http://localhost:8473",
            required=True,
            show_when=enabled,
        ),
        NumberField(
            key="ALEXANDRIA_MAX_RESULTS",
            label="Max Results",
            description="Maximum number of records to request per search (1-100).",
            default=25,
            min_value=1,
            max_value=100,
            show_when=enabled,
        ),
        ActionButton(
            key="test_alexandria",
            label="Test Connection",
            description="Query Alexandria's health endpoint and show how many records it indexes.",
            style="primary",
            callback=_test_alexandria_connection,
            show_when=enabled,
        ),
    ]
