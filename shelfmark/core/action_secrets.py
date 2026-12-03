"""Which settings secrets a Test action may send, and to which address fields.

A Test action receives the form's current, unsaved values and falls back to the
stored value for any key the form did not send. A password field arrives empty
because the API never returns it, so a request that changes the destination and
leaves the secret blank would hand the stored secret to the new address. The
pairing below lets ``execute_action`` refuse that request in one place, before
any callback runs, instead of repeating a guard in every action.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from shelfmark.core.settings_registry import FieldBase

# (tab_name, action_key) -> (secret keys, destination keys).
#
# A destination counts as changed when the request carries it and its normalized
# value differs from the stored one; a checkbox destination is compared as a
# boolean instead, because the callback reads it with bool(). Download clients
# share one tab, so the pairing is per action: editing the Transmission URL must
# not block the qBittorrent test.
ACTION_SECRET_DESTINATIONS: dict[tuple[str, str], tuple[tuple[str, ...], tuple[str, ...]]] = {
    ("general", "test_audiobookshelf_library"): (
        ("AUDIOBOOKSHELF_TOKEN",),
        ("AUDIOBOOKSHELF_URL",),
    ),
    ("general", "preview_cross_format_tags"): (
        ("AUDIOBOOKSHELF_TOKEN",),
        ("AUDIOBOOKSHELF_URL",),
    ),
    ("downloads", "test_booklore"): (
        ("BOOKLORE_PASSWORD",),
        ("BOOKLORE_HOST",),
    ),
    ("downloads", "test_email"): (
        ("EMAIL_SMTP_PASSWORD",),
        (
            "EMAIL_SMTP_HOST",
            "EMAIL_SMTP_PORT",
            "EMAIL_SMTP_SECURITY",
            "EMAIL_ALLOW_UNVERIFIED_TLS",
        ),
    ),
    ("prowlarr_clients", "test_qbittorrent"): (
        ("QBITTORRENT_PASSWORD", "QBITTORRENT_API_KEY"),
        ("QBITTORRENT_URL",),
    ),
    ("prowlarr_clients", "test_transmission"): (
        ("TRANSMISSION_PASSWORD",),
        ("TRANSMISSION_URL",),
    ),
    ("prowlarr_clients", "test_deluge"): (
        ("DELUGE_PASSWORD",),
        ("DELUGE_HOST", "DELUGE_PORT"),
    ),
    ("prowlarr_clients", "test_rtorrent"): (
        ("RTORRENT_PASSWORD",),
        ("RTORRENT_URL",),
    ),
    ("prowlarr_clients", "test_nzbget"): (
        ("NZBGET_PASSWORD",),
        ("NZBGET_URL",),
    ),
    ("prowlarr_clients", "test_sabnzbd"): (
        ("SABNZBD_API_KEY",),
        ("SABNZBD_URL",),
    ),
    ("prowlarr_config", "test_prowlarr"): (
        ("PROWLARR_API_KEY",),
        ("PROWLARR_URL",),
    ),
    ("jackett_config", "test_jackett"): (
        ("JACKETT_API_KEY",),
        ("JACKETT_URL",),
    ),
    ("newznab_config", "test_newznab"): (
        ("NEWZNAB_API_KEY",),
        ("NEWZNAB_URL",),
    ),
    ("slskd_config", "test_slskd"): (
        ("SLSKD_API_KEY",),
        ("SLSKD_URL",),
    ),
}

# Password fields whose Test action sends them only to a host fixed in code, so
# no form value can point them at another address.
FIXED_DESTINATION_SECRETS: frozenset[str] = frozenset(
    {
        "ALLDEBRID_API_KEY",
        "DEBRIDLINK_API_KEY",
        "REALDEBRID_API_KEY",
        "TORBOX_API_KEY",
        "GOOGLEBOOKS_API_KEY",
        "HARDCOVER_API_KEY",
        "PROWLARR_MAM_ID",
        "WEBSHARE_PASSWORD",
    }
)

# Password fields on a tab whose action never sends them anywhere: the action
# reads only saved settings, or does not use the secret at all.
NOT_SENT_BY_ACTIONS: frozenset[str] = frozenset(
    {
        # Test Connection fetches the discovery document and JWKS, not the client secret.
        "OIDC_CLIENT_SECRET",
        # Sync now runs from saved settings; the token never travels with the request.
        "HARDCOVER_SYNC_TOKEN",
        # The download sources tab has no action that tests the donator key.
        "AA_DONATOR_KEY",
    }
)

_ADDRESS_CHANGED_MESSAGE = (
    "The address changed, so the saved {labels} is not sent there. "
    "Enter it again to test the new address."
)


def normalize_address(value: object) -> str:
    """Trim whitespace and trailing slashes; any other difference is a change."""
    if value is None:
        return ""
    return str(value).strip().rstrip("/")


def stored_secret_block_message(
    tab_name: str,
    action_key: str,
    values: Mapping[str, object],
    field_map: Mapping[str, FieldBase],
) -> str | None:
    """Return why a Test action must not run, or None when it may.

    Args:
        tab_name: The settings tab the action belongs to.
        action_key: The action key being executed.
        values: The values about to be passed to the callback, with empty
            password values of this tab already dropped.
        field_map: Key -> field map of the tab, used for the field labels.

    Returns:
        A message for the UI when a mapped destination changed while its stored
        secret would be reused, otherwise None.

    """
    destinations = ACTION_SECRET_DESTINATIONS.get((tab_name, action_key))
    if destinations is None:
        return None

    secret_keys, destination_keys = destinations

    from shelfmark.core.config import config
    from shelfmark.core.settings_registry import CheckboxField

    def _changed(key: str) -> bool:
        if key not in values:
            return False
        stored = config.get(key)
        field = field_map.get(key)
        if isinstance(field, CheckboxField):
            # A checkbox callback reads its value with bool(), so the strings
            # "False" and "false" both mean true there. Only a real boolean that
            # equals the saved value is the same address, and an unset setting is
            # the field's default, which is what the API shows the form.
            if not isinstance(values[key], bool):
                return True
            saved = stored if stored is not None else field.default
            return values[key] != bool(saved)
        return normalize_address(values[key]) != normalize_address(stored)

    if not any(_changed(key) for key in destination_keys):
        return None

    def _supplied(key: str) -> bool:
        # Some callbacks (the Prowlarr, Jackett and download client tests) replace
        # a blank or non-text value with the stored secret, so only non-blank text
        # counts as supplied. This is stricter than other callbacks need, on purpose.
        value = values.get(key)
        return isinstance(value, str) and bool(value.strip())

    missing = [
        key for key in secret_keys if not _supplied(key) and config.get(key) not in (None, "")
    ]
    if not missing:
        return None

    labels = " and ".join(field_map[key].label if key in field_map else key for key in missing)
    return _ADDRESS_CHANGED_MESSAGE.format(labels=labels)
