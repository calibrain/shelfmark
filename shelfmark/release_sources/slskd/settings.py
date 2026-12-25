"""slskd settings registration."""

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
from shelfmark.core.utils import normalize_http_url


def _test_slskd_connection(current_values: dict[str, Any] | None = None) -> dict[str, Any]:
    """Test the slskd connection using unsaved form values when available."""
    from shelfmark.core.config import config
    from shelfmark.release_sources.slskd.api import SlskdClient

    current_values = current_values or {}

    def _value(key: str) -> str:
        # A key the form sent, even empty, is what the user typed; only a key the form did not
        # send falls back to the saved setting. `or` would turn a cleared field back into the
        # saved value and make Test Connection validate something the user just removed.
        if key in current_values:
            return str(current_values.get(key) or "")
        return str(config.get(key, "") or "")

    raw_url = _value("SLSKD_URL")
    api_key = _value("SLSKD_API_KEY")

    if not raw_url.strip():
        return {"success": False, "message": "slskd URL is required"}

    url = normalize_http_url(raw_url)
    if not url:
        return {"success": False, "message": "slskd URL is invalid"}

    if not api_key.strip():
        return {"success": False, "message": "slskd API key is required"}

    try:
        success, message = SlskdClient(url, api_key.strip()).test_connection()
    except Exception as e:  # noqa: BLE001 — surface any unexpected error to the UI
        return {"success": False, "message": f"Connection failed: {e!s}"}
    else:
        return {"success": success, "message": message}


@register_settings(
    name="slskd_config",
    display_name="Soulseek (slskd)",
    icon="download",
    order=43,
)
def slskd_config_settings() -> list[SettingsField]:
    """slskd connection and download settings."""
    return [
        HeadingField(
            key="slskd_heading",
            title="Soulseek via slskd",
            description=(
                "Search the Soulseek network and download files through a "
                "[slskd](https://github.com/slskd/slskd) instance. slskd must be logged in "
                "to Soulseek, and its downloads folder must be visible to Shelfmark."
            ),
        ),
        CheckboxField(
            key="SLSKD_ENABLED",
            label="Enable Soulseek source",
            default=False,
            description="Enable searching and downloading books through slskd",
        ),
        TextField(
            key="SLSKD_URL",
            label="slskd URL",
            description="Base URL of the slskd web interface",
            placeholder="http://slskd:5030",
            required=False,
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        PasswordField(
            key="SLSKD_API_KEY",
            bound_to=("SLSKD_URL",),
            label="API Key",
            description=(
                "An API key from slskd's configuration (web.authentication.api_keys) with "
                "the readwrite role"
            ),
            required=False,
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        ActionButton(
            key="test_slskd",
            sends=("SLSKD_API_KEY",),
            label="Test Connection",
            description="Verify the URL and API key, and that slskd is logged in to Soulseek",
            style="primary",
            callback=_test_slskd_connection,
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        TextField(
            key="SLSKD_DOWNLOAD_PATH",
            label="Downloads Path",
            description=(
                "Where slskd's completed downloads folder is mounted inside Shelfmark. "
                "Leave empty when both containers see it at the same path, or use "
                "Settings > Advanced > Remote Path Mappings with client 'slskd'."
            ),
            placeholder="/downloads/slskd/complete",
            required=False,
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        CheckboxField(
            key="SLSKD_ISOLATE_DOWNLOADS",
            label="Give each download its own folder",
            default=True,
            description=(
                "Download into a folder of its own inside slskd's downloads folder (needs "
                "slskd 0.26 or newer). Other apps using the same slskd cannot mix files with "
                "it or lose track of it when they clear slskd's list of finished transfers, "
                "and Shelfmark confirms a download by the files on disk."
            ),
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        TextField(
            key="SLSKD_DESTINATION_PREFIX",
            label="Download Folder",
            description=(
                "The folder, inside slskd's downloads folder, that holds one folder per "
                "download. It must not climb out of slskd's downloads folder."
            ),
            placeholder="shelfmark",
            default="shelfmark",
            required=False,
            show_when={"field": "SLSKD_ISOLATE_DOWNLOADS", "value": True},
        ),
        CheckboxField(
            key="SLSKD_KEEP_COMPLETED",
            label="Keep finished files in slskd",
            default=True,
            description=(
                "Leave the finished files (and their transfer records) in slskd after "
                "Shelfmark copies them to your library, so they stay shared with other "
                "Soulseek users. Turn off to delete them once imported."
            ),
            show_when={"field": "SLSKD_ISOLATE_DOWNLOADS", "value": True},
        ),
        CheckboxField(
            key="SLSKD_FINISH_LEFTOVERS",
            label="Import finished folders an interruption left behind",
            default=True,
            description=(
                "A restart can land after the last file arrives and before it is copied to "
                "your library. Checked every 15 minutes, independent of the Hardcover sync, "
                "a download folder that holds every file asked for, whose download never "
                "completed and is still wanted, is imported once without downloading anything "
                "again (never one someone cancelled). If that import fails, the folder stays "
                "until you retry the download, or, with clean-up on, until it is a day old and "
                "its request has the book or was given up on. A transfer Shelfmark queued that "
                "no download is "
                "watching any more is picked up again if its request still needs it, a few per "
                "check, and cancelled otherwise, or when it cannot be picked up. Transfers "
                "queued by other apps or by hand in slskd are never touched, including the same "
                "file queued again after Shelfmark's download of it ended."
            ),
            show_when={"field": "SLSKD_ISOLATE_DOWNLOADS", "value": True},
        ),
        NumberField(
            key="SLSKD_CLEAN_LEFTOVERS_DAYS",
            label="Remove leftover download folders after (days)",
            default=0,
            min_value=0,
            max_value=365,
            description=(
                "Remove the folder of a failed or cancelled download, or one nothing records, "
                "once the download is this old, or one day old when its request already has "
                "the book or was given up on. A folder that holds every file asked for is "
                "never removed while the download is still wanted (you started it yourself, "
                "or its request is still open): it is imported once, and after that it waits "
                "for you to retry the download. The folder of a running download is never "
                "removed. 0 keeps every leftover folder. Folders already imported follow "
                "Keep finished files in slskd, not this setting."
            ),
            show_when={"field": "SLSKD_ISOLATE_DOWNLOADS", "value": True},
        ),
        NumberField(
            key="SLSKD_SEARCH_TIMEOUT",
            label="Search Wait (seconds)",
            description=(
                "How long a Soulseek search collects peer responses. Longer waits find "
                "more peers but make every search slower."
            ),
            default=15,
            min_value=3,
            max_value=120,
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        NumberField(
            key="SLSKD_RESPONSE_LIMIT",
            label="Max Peer Responses",
            description="Stop a search early once this many peers have answered",
            default=100,
            min_value=10,
            max_value=1000,
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        NumberField(
            key="SLSKD_QUEUE_TIMEOUT_MINUTES",
            label="Queue Timeout (minutes)",
            description=(
                "Give up when the peer has not started sending within this long. "
                "Set to 0 to wait indefinitely."
            ),
            default=60,
            min_value=0,
            max_value=1440,
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        CheckboxField(
            key="SLSKD_CHAT_AUTOPROVE",
            label="Answer anti-leech chat challenges",
            default=False,
            description=(
                "Some uploaders block downloads until you type a word in a private message "
                "(\"please type 'download' in this chat\"). Shelfmark replies with the word "
                "the message asks for, at most once per user every 12 hours, and logs each "
                "reply. It reads every unread private message in slskd, not only those from "
                "the peer of a running download, and marks a conversation it answered as read "
                "in slskd. Checked while a download is running."
            ),
            show_when={"field": "SLSKD_ENABLED", "value": True},
        ),
        CheckboxField(
            key="SLSKD_REMOVE_COMPLETED",
            label="Remove completed transfers from slskd",
            default=True,
            description=(
                "Clear the transfer from slskd's download list after Shelfmark imports it. "
                "Applies when each download does not get its own folder."
            ),
            show_when={"field": "SLSKD_ISOLATE_DOWNLOADS", "value": False},
        ),
    ]
