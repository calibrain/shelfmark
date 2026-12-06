"""Keeping a stored secret from following a changed address.

A Test action receives the form's current, unsaved values and falls back to the
stored value for any key the form did not send. A password field arrives empty
because the API never returns it, so a request that changes the destination and
leaves the secret blank would hand the stored secret to the new address. Each
secret names its address fields (``PasswordField.bound_to``) and each action the
secrets it sends (``ActionButton.sends``), which lets ``execute_action`` refuse that request in one place, before
any callback runs, instead of repeating a guard in every action. Saving a tab
uses the same declaration, so a new address is not saved with a stored secret the
request left blank.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from shelfmark.core.settings_registry import ActionButton, FieldBase

_ADDRESS_CHANGED_MESSAGE = (
    "The address changed, so the saved {labels} is not sent there. "
    "Enter it again to test the new address."
)

_PENDING_REMOVAL_MESSAGE = "The saved {labels} is marked for removal. Save before testing."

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


def _bound_secrets_left_behind(
    secret_keys: tuple[str, ...],
    values: Mapping[str, object],
    field_map: Mapping[str, FieldBase],
    stored_value: Callable[[str], object],
) -> list[str]:
    """Return the stored secrets whose bound address ``values`` changes."""
    from shelfmark.core.settings_registry import PasswordField

    left_behind: list[str] = []
    for key in secret_keys:
        field = field_map.get(key)
        if isinstance(field, PasswordField) and field.bound_to:
            left_behind += _stored_secrets_left_behind(
                (key,), field.bound_to, values, field_map, stored_value
            )
    return left_behind


def removed_secret_block_message(
    action: ActionButton,
    values: Mapping[str, object],
    field_map: Mapping[str, FieldBase],
) -> str | None:
    """Return why a Test must wait for a save, or None when it may run.

    A callback reads a blank secret as "use the saved one", so a Test run while a
    removal is pending would still send the value being removed.

    Args:
        action: The action being executed.
        values: The form values as sent, where null marks a removal.
        field_map: Key -> field map of the tab.

    Returns:
        A message for the UI when a secret this action sends is marked for
        removal, otherwise None.

    """
    from shelfmark.core.settings_registry import is_value_from_env

    pending = [
        key
        for key in action.sends or ()
        if key in values
        and values[key] is None
        and not (key in field_map and is_value_from_env(field_map[key]))
    ]
    if not pending:
        return None

    return _PENDING_REMOVAL_MESSAGE.format(labels=_labels(pending, field_map))


def stored_secret_block_message(
    action: ActionButton,
    values: Mapping[str, object],
    field_map: Mapping[str, FieldBase],
) -> str | None:
    """Return why a Test action must not run, or None when it may.

    Only the secrets this action sends are checked: download clients share one
    tab, and editing the Transmission URL must not block the qBittorrent test.

    Args:
        action: The action being executed.
        values: The values about to be passed to the callback, with empty
            password values of this tab already dropped.
        field_map: Key -> field map of the tab.

    Returns:
        A message for the UI when a bound address changed while its stored
        secret would be reused, otherwise None.

    """
    if not action.sends:
        return None

    from shelfmark.core.config import config

    # The callback falls back to the settings cache, so that is what it would send.
    missing = _bound_secrets_left_behind(action.sends, values, field_map, config.get)
    if not missing:
        return None

    return _ADDRESS_CHANGED_MESSAGE.format(labels=_labels(missing, field_map))


def stored_secret_save_block_message(tab_name: str, values: Mapping[str, object]) -> str | None:
    """Return why saving ``values`` must be refused, or None when it may go ahead.

    Saving a new address with the secret box left blank would keep the stored
    secret and send it to the new address on the next use. Every bound secret of the
    tab is checked, so a new Transmission URL asks for the Transmission password
    only. The values are compared with the saved settings files, not with the
    settings cache, which can lag behind them. Fields set through an environment
    variable are left out: callers do not write them, and the form cannot take
    such a secret again.

    Args:
        tab_name: The settings tab being saved.
        values: The values about to be written, with empty password values
            already dropped. An empty password here is one being removed.

    Returns:
        A message for the UI when a bound address changed while its stored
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

    with config_files_read_once():
        left_behind = _bound_secrets_left_behind(tuple(field_map), saved_values, field_map, _saved)
    # A secret the save removes (an empty string by now) is not kept for anything.
    missing = [key for key in left_behind if not _from_env(key) and values.get(key) != ""]

    if not missing:
        return None

    return _SAVE_ADDRESS_CHANGED_MESSAGE.format(labels=_labels(missing, field_map))
