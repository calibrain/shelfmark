"""Which settings secrets a Test action may send, and to which address fields.

A Test action receives the form's current, unsaved values and falls back to the
stored value for any key the form did not send. A password field arrives empty
because the API never returns it, so a request that changes the destination and
leaves the secret blank would hand the stored secret to the new address. The
pairing below lets ``execute_action`` refuse that request in one place, before
any callback runs, instead of repeating a guard in every action. Saving a tab
uses the same pairing, so a new address is not saved with a stored secret the
request left blank.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from shelfmark.core.settings_registry import FieldBase

# (tab_name, action_key) -> (secret keys, destination keys).
#
# A destination counts as changed when the request carries it and its normalized
# value differs from the stored one. A checkbox destination is compared as a
# boolean instead, because the callback reads it with bool(); a number field (the
# SMTP port) is compared as the whole number int() reads from it, and a choice
# field without regard to case. Download clients share one tab, so the pairing is
# per action: editing the Transmission URL must not block the qBittorrent test.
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
    ("zlibrary_config", "test_zlibrary"): (
        ("ZLIB_PASSWORD", "ZLIB_SESSION_KEY"),
        ("ZLIB_SEARCH_DOMAINS",),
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

_SAVE_ADDRESS_CHANGED_MESSAGE = (
    "The address changed, so the saved {labels} is not kept for it. "
    "Enter it again to save the new address."
)


def normalize_address(value: object) -> str:
    """Trim whitespace and trailing slashes; any other difference is a change."""
    if value is None:
        return ""
    return str(value).strip().rstrip("/")


def _as_whole_number(value: object) -> int | None:
    """Return what int() reads from a JSON number or text, or None when it fails.

    The save handler and the SMTP settings read the port with int(), so 587.5
    and "0587" are port 587 there, while "587.5" is not a number. A boolean is
    not a port number, though int(True) is 1.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except ValueError, OverflowError:
        return None


def _address_list(value: object) -> list[str]:
    """The addresses of a list field, in order, whether saved as a list or as text.

    Only text entries are addresses, as for the callbacks that read the list: a null
    or a number in it is dropped, never compared as the text ``"None"``.
    """
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list):
        return []
    return [
        address
        for address in (normalize_address(item) for item in items if isinstance(item, str))
        if address
    ]


def _same_destination(field: FieldBase | None, posted: object, stored: object) -> bool:
    """Return whether a posted destination value names the stored destination."""
    from shelfmark.core.settings_registry import (
        CheckboxField,
        NumberField,
        SelectField,
        TagListField,
    )

    if isinstance(field, CheckboxField):
        # A checkbox callback reads its value with bool(), so the strings
        # "False" and "false" both mean true there. Only a real boolean that
        # equals the saved value is the same address, and an unset setting is
        # the field's default, which is what the API shows the form.
        if not isinstance(posted, bool):
            return False
        saved = stored if stored is not None else field.default
        return posted == bool(saved)
    if isinstance(field, NumberField):
        # The value is read with int(), so "0587", 587.5 and 587 are one port.
        posted_number, stored_number = _as_whole_number(posted), _as_whole_number(stored)
        if posted_number is not None and stored_number is not None:
            return posted_number == stored_number
    elif isinstance(field, SelectField):
        # A choice is one of fixed options; "STARTTLS" is the "starttls" option.
        return normalize_address(posted).casefold() == normalize_address(stored).casefold()
    elif isinstance(field, TagListField):
        # Every listed address may receive the secret, so any change to the list,
        # an added address included, is a new destination.
        return _address_list(posted) == _address_list(stored)
    return normalize_address(posted) == normalize_address(stored)


def _stored_secrets_left_behind(
    secret_keys: tuple[str, ...],
    destination_keys: tuple[str, ...],
    values: Mapping[str, object],
    field_map: Mapping[str, FieldBase],
    stored_value: Callable[[str], object],
) -> list[str]:
    """Return the stored secrets that would follow a changed destination.

    A destination counts as changed as the comment above the map describes,
    against ``stored_value(key)``. A secret is left behind when it is stored and
    ``values`` does not supply it again.
    """

    def _changed(key: str) -> bool:
        return key in values and not _same_destination(
            field_map.get(key), values[key], stored_value(key)
        )

    if not any(_changed(key) for key in destination_keys):
        return []

    def _supplied(key: str) -> bool:
        # Some callbacks (the Prowlarr, Jackett and download client tests) replace
        # a blank or non-text value with the stored secret, so only non-blank text
        # counts as supplied. This is stricter than other callbacks need, on purpose.
        value = values.get(key)
        return isinstance(value, str) and bool(value.strip())

    return [
        key for key in secret_keys if not _supplied(key) and stored_value(key) not in (None, "")
    ]


def _labels(keys: list[str], field_map: Mapping[str, FieldBase]) -> str:
    return " and ".join(field_map[key].label if key in field_map else key for key in keys)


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

    from shelfmark.core.config import config

    # The callback falls back to the settings cache, so that is what it would send.
    missing = _stored_secrets_left_behind(*destinations, values, field_map, config.get)
    if not missing:
        return None

    return _ADDRESS_CHANGED_MESSAGE.format(labels=_labels(missing, field_map))


def stored_secret_save_block_message(tab_name: str, values: Mapping[str, object]) -> str | None:
    """Return why saving ``values`` must be refused, or None when it may go ahead.

    Saving a new address with the secret box left blank would keep the stored
    secret and send it to the new address on the next use. Every pairing of the
    tab is checked, so a new Transmission URL asks for the Transmission password
    only. The values are compared with the saved settings files, not with the
    settings cache, which can lag behind them. Fields set through an environment
    variable are left out: callers do not write them, and the form cannot take
    such a secret again.

    Args:
        tab_name: The settings tab being saved.
        values: The values about to be written, with empty password values
            already dropped.

    Returns:
        A message for the UI when a mapped destination changed while its stored
        secret would be kept, otherwise None.

    """
    from shelfmark.core.settings_registry import (
        config_files_read_once,
        get_setting_value,
        get_settings_field_map,
        is_value_from_env,
    )

    field_map = {
        key: field for key, (field, _) in get_settings_field_map(tab_name=tab_name).items()
    }

    def _from_env(key: str) -> bool:
        return key in field_map and is_value_from_env(field_map[key])

    def _saved(key: str) -> object:
        return get_setting_value(field_map[key], tab_name) if key in field_map else None

    saved_values = {key: value for key, value in values.items() if not _from_env(key)}

    missing: list[str] = []
    with config_files_read_once():
        for (entry_tab, _action), destinations in ACTION_SECRET_DESTINATIONS.items():
            if entry_tab != tab_name:
                continue
            for key in _stored_secrets_left_behind(*destinations, saved_values, field_map, _saved):
                if not _from_env(key) and key not in missing:
                    missing.append(key)

    if not missing:
        return None

    return _SAVE_ADDRESS_CHANGED_MESSAGE.format(labels=_labels(missing, field_map))
