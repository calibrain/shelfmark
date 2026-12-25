"""Table cells that hold a secret: hidden on read and restored on save.

A TableField travels to the browser as a whole list of rows, so a password-type
column or a notification URL that carries its credential inside the URL itself
would hand the stored secret back from the settings API. ``serialize_field``
blanks such a cell and masks such a URL through :func:`mask_table_value`. A save
or a Test then fills a blank, or unchanged masked, cell back from the stored row
through :func:`restore_table_value`. A row is matched on its address (or mask),
and its other cells decide between stored rows that share one, so a stored secret
stays with the row it was saved for even when rows sharing an address are
reordered; position decides only when the whole sequence of row identities is
unchanged. An action result is scrubbed with
:func:`stored_table_secrets`, because a client or Apprise error can quote the
URL it used, credential included.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, quote, quote_plus, unquote, unquote_plus, urlsplit, urlunsplit

from requests.models import PreparedRequest

from shelfmark.core.action_secrets import normalize_address
from shelfmark.core.utils import normalize_http_url

if TYPE_CHECKING:
    from collections.abc import Callable

# The token ``shelfmark.core.redaction`` already uses for removed credentials.
MASK = "(removed)"

# Set on a row read by the browser whose secret cell is saved, so it can offer to
# remove it. Never stored.
SAVED_FLAG = "_hasSavedSecret"

# Query parameter name prefixes Apprise gives a special meaning: ``+Name=value``
# is a request header, ``-name=value`` a GET argument and ``:name=value`` a
# payload field. Its privacy URL prints all three verbatim, so their values are
# secrets even though the two privacy URLs agree on them.
_CUSTOM_PARAM_PREFIXES = ("+", "-", ":")


@dataclass(frozen=True)
class SecretColumn:
    """A password column, matched to its stored value by the row's address column.

    On read the column is blanked. On save and on a Test a blank cell is filled
    from the stored row with the same address and the same other cells, never
    from a row at another address. A null cell removes the secret. ``endpoint`` is how the table's client reads
    an address, for clients that treat two spellings as one.
    """

    column: str
    address: str
    endpoint: Callable[[str], str] | None = None


@dataclass(frozen=True)
class CredentialUrlColumn:
    """A column holding a URL that may carry its credential itself, such as an
    Apprise route.

    On read the credential part is masked; on save and on a Test an unchanged
    masked cell is filled from the stored URL with the same mask and the same
    other cells.
    """

    column: str


_SCHEME_PREFIX = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def _apprise_module() -> Any | None:
    """Import apprise on first use, so a missing library cannot fail a read."""
    try:
        import apprise
    except ImportError:
        return None
    return apprise


def _url_parts(url: str) -> dict[str, str]:
    """Split a URL into the parts whose content identifies its credential.

    Path segments and query values are keyed by position so the same URL in both
    of Apprise's privacy modes lines up part by part. The host is taken from the
    netloc text, not from ``urlsplit().hostname``: the latter lowercases it, and
    some services (Slack, Pushover) keep a token in the host.
    """
    split = urlsplit(url)
    userinfo, at, host = split.netloc.rpartition("@")
    if not at:
        userinfo, host = "", split.netloc
    username, colon, password = userinfo.partition(":")
    if not colon:
        password = ""

    segments = split.path.split("/")[1:]
    while segments and segments[-1] == "":
        segments.pop()

    parts = {"user": username, "password": password, "host": host}
    for index, segment in enumerate(segments):
        parts[f"path:{index}"] = segment
    for index, (name, value) in enumerate(parse_qsl(split.query, keep_blank_values=True)):
        parts[f"query:{index}:{name}"] = value
    return parts


def _custom_param_secrets(query: str) -> list[str]:
    """Return the values of Apprise's custom header, query and payload parameters.

    The name is checked after percent-decoding, because Apprise rewrites a
    leading ``+`` or ``:`` as ``%2B``/``%3A``. A value is decoded both with and
    without treating ``+`` as a space, so a value typed either way is found.
    """
    secrets: list[str] = []
    for field in query.split("&"):
        raw_name, _, raw_value = field.partition("=")
        if unquote(raw_name)[:1] not in _CUSTOM_PARAM_PREFIXES:
            continue
        for value in (unquote(raw_value).strip(), unquote_plus(raw_value).strip()):
            if value and value not in secrets:
                secrets.append(value)
    return secrets


def _secret_parts(url: str) -> list[str] | None:
    """Return the URL parts that hold a secret, or None when they are unknown.

    Apprise shows a masked URL in privacy mode, and its service plugin decides
    which parts that covers. A URL it cannot parse, cannot instantiate, or
    serializes with a different set of parts cannot be checked, so the caller
    masks the whole URL instead of guessing. Custom header, query and payload
    values are added from the original URL and from the open URL, because
    Apprise prints them verbatim in both privacy modes.
    """
    apprise = _apprise_module()
    if apprise is None:
        return None
    try:
        plugin = apprise.Apprise.instantiate(url)
    except Exception:  # noqa: BLE001 - a rejected URL must not fail the caller
        return None
    if plugin is None:
        return None
    try:
        open_url = plugin.url(privacy=False)
        private_url = plugin.url(privacy=True)
    except Exception:  # noqa: BLE001 - plugin without a usable URL
        return None
    if not isinstance(open_url, str) or not isinstance(private_url, str):
        return None
    try:
        open_parts = _url_parts(open_url)
        private_parts = _url_parts(private_url)
        original_query = urlsplit(url).query
        open_query = urlsplit(open_url).query
    except ValueError:
        return None
    if open_parts.keys() != private_parts.keys():
        return None

    secrets: list[str] = []
    for name, value in open_parts.items():
        if private_parts[name] == value:
            continue
        secret = unquote(value).strip()
        if secret:
            secrets.append(secret)

    for query in (original_query, open_query):
        for secret in _custom_param_secrets(query):
            if secret not in secrets:
                secrets.append(secret)
    return secrets


def _full_mask(url: str) -> str:
    """Mask the whole URL, keeping only a scheme the form can still validate."""
    match = _SCHEME_PREFIX.match(url)
    if match:
        return f"{match.group(0)}{MASK}"
    return MASK


def secret_forms(secret: str) -> list[str]:
    """Return the raw and encoded forms a secret can appear in, longest first."""
    forms = [secret, quote(secret, safe=""), quote(secret), quote_plus(secret)]
    return sorted(dict.fromkeys(form for form in forms if form), key=len, reverse=True)


def _apply_mask(url: str, secrets: list[str]) -> str:
    """Replace each secret in the original URL, longest form first.

    The mask is applied to the string the user saved, not to Apprise's rewritten
    URL, so placeholder paths such as ``{User}`` survive. A secret that still
    shows up afterwards (because it was percent-encoded differently, or nested in
    another part) means the partial mask is not trustworthy, so the whole URL is
    masked.
    """
    forms: list[str] = []
    for secret in secrets:
        for form in secret_forms(secret):
            if form not in forms:
                forms.append(form)

    masked = url
    for form in sorted(forms, key=len, reverse=True):
        masked = masked.replace(form, MASK)

    decoded = unquote(masked).lower()
    if any(secret.lower() in decoded for secret in secrets):
        return _full_mask(url)
    return masked


def mask_credential_url(url: str) -> str:
    """Return the URL with its credential parts replaced by MASK. Never raises."""
    if not isinstance(url, str) or not url:
        return url
    try:
        secrets = _secret_parts(url)
    except Exception:  # noqa: BLE001 - masking runs on a read and must never fail it
        return _full_mask(url)
    if secrets is None:
        return _full_mask(url)
    if not secrets:
        return url
    return _apply_mask(url, secrets)


def _cell(row: dict[str, Any], column: str) -> str:
    value = row.get(column)
    return "" if value is None else str(value)


def _rows(value: object) -> list[dict[str, Any]]:
    """Return the rows as dicts, with a non-dict entry kept as an empty row."""
    if not isinstance(value, list):
        return []
    return [row if isinstance(row, dict) else {} for row in value]


def _without_saved_flag(row: dict[str, Any]) -> dict[str, Any]:
    """Return a row without the browser-only saved-secret flag."""
    return {key: value for key, value in row.items() if key != SAVED_FLAG}


def _masked_secret_row(row: object, column: str) -> object:
    """Blank one row's secret cell, flagging that there was one."""
    if not isinstance(row, dict):
        return row
    masked = {**row, column: ""}
    masked.pop(SAVED_FLAG, None)
    if _cell(row, column):
        masked[SAVED_FLAG] = True
    return masked


def mask_table_value(cells: SecretColumn | CredentialUrlColumn | None, rows: object) -> object:
    """Return new rows with the secret cells of a mapped table hidden."""
    if not isinstance(rows, list):
        return rows

    if isinstance(cells, SecretColumn):
        return [_masked_secret_row(row, cells.column) for row in rows]

    if cells is None:
        return rows
    url_column = cells.column

    masked: list[object] = []
    for row in rows:
        if not isinstance(row, dict):
            masked.append(row)
            continue
        masked.append({**row, url_column: mask_credential_url(_cell(row, url_column))})
    return masked


def _canonical_cell(value: object) -> str | tuple[str, ...]:
    """Put one cell in a comparable form.

    Text is stripped, and a list becomes a sorted tuple of its stripped entries
    with the empty ones dropped, so the order the frontend sent an event list in
    does not matter. A missing or null cell is empty text.
    """
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        entries = [str(entry).strip() for entry in value]
        return tuple(sorted(entry for entry in entries if entry))
    return str(value).strip()


def _other_columns(excluded: frozenset[str], *row_lists: list[dict[str, Any]]) -> tuple[str, ...]:
    """Return the cells that identify a row besides its address and its secret."""
    columns: set[str] = set()
    for rows in row_lists:
        for row in rows:
            columns.update(row)
    return tuple(sorted(columns - excluded))


def _identity(
    row: dict[str, Any], anchor: str, other_columns: tuple[str, ...]
) -> tuple[object, ...]:
    """A row's address or mask plus its canonical other cells."""
    return (anchor, *(_canonical_cell(row.get(column)) for column in other_columns))


def _prepared_endpoint(url: str) -> str:
    """Return the URL requests prepares for the client, with a default port dropped.

    ``requests`` removes dot segments, decodes a percent-escaped host, converts
    an international host to its encoded form and normalizes path escapes, so
    spellings ``requests`` prepares to the same URL come out the same here.
    """
    request = PreparedRequest()
    request.prepare_url(url, None)
    prepared = request.url
    if not prepared:
        return url
    split = urlsplit(prepared)
    default_port = {"http": 80, "https": 443}.get(split.scheme)
    if split.port != default_port:
        return prepared
    host = split.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    userinfo = split.netloc.rpartition("@")[0]
    netloc = f"{userinfo}@{host}" if userinfo else host
    return urlunsplit((split.scheme, netloc, split.path, split.query, split.fragment))


def _table_address(value: object, endpoint: Callable[[str], str] | None = None) -> str:
    """Return the address one table row is compared by.

    The cell is read as an HTTP URL the way the client reads it, the table's
    endpoint rule is applied when it has one, and the result is the URL
    ``requests`` prepares with a default port dropped, so spellings ``requests``
    prepares to the same URL are one address. A cell that is not a URL, or that
    the parser rejects, is compared as its trimmed text, without the endpoint
    rule.
    """
    text = value if isinstance(value, str) else None
    try:
        url = normalize_http_url(text)
        if not url:
            return normalize_address(value)
        if endpoint is not None:
            url = endpoint(url)
        return _prepared_endpoint(url)
    except ValueError:
        return normalize_address(value)


def _secret_refusal_message(row: dict[str, Any], address_column: str) -> str:
    """Return why a blank key cannot be matched to one saved indexer."""
    name = _cell(row, "name").strip() or normalize_address(_cell(row, address_column))
    return (
        f"Enter the API key for {name or 'this indexer'} again: "
        "more than one saved indexer uses that address."
    )


def _route_refusal_message(index: int) -> str:
    """Return why a masked route URL cannot be matched to one saved route."""
    return (
        f"Route {index + 1}: enter the full notification URL again; "
        "its hidden credential does not match one saved route."
    )


def _restore_secret_cells(
    secret_column: str,
    address_column: str,
    incoming: list[object],
    stored: object,
    endpoint: Callable[[str], str] | None = None,
) -> tuple[object, str | None]:
    """Fill blank secret cells from the stored row with the same content.

    A null cell is a removal: it is stored blank and takes nothing from a saved row.

    The row identity is the endpoint the client requests plus the canonical other
    cells, so a renamed or reordered row is matched on what identifies it rather
    than on where it sits. Position decides only when the whole identity sequence
    is unchanged, which is what an untouched save sends.
    """
    incoming = [_without_saved_flag(row) if isinstance(row, dict) else row for row in incoming]
    incoming_rows = _rows(incoming)
    stored_rows = [_without_saved_flag(row) for row in _rows(stored)]
    other_columns = _other_columns(
        frozenset({secret_column, address_column}), incoming_rows, stored_rows
    )

    def _row_identity(row: dict[str, Any]) -> tuple[object, ...]:
        return _identity(row, _table_address(_cell(row, address_column), endpoint), other_columns)

    identities = [_row_identity(row) for row in incoming_rows]
    stored_identities = [_row_identity(row) for row in stored_rows]
    same_rows = identities == stored_identities

    restored: list[object] = list(incoming)
    claims: dict[tuple[object, ...], int] = {}
    for index, row in enumerate(incoming_rows):
        if not isinstance(incoming[index], dict):
            continue
        if secret_column in row and row[secret_column] is None:
            restored[index] = {**row, secret_column: ""}
            continue
        if _cell(row, secret_column).strip():
            continue  # a typed secret wins over the stored one

        if same_rows:
            restored[index] = {**row, secret_column: _cell(stored_rows[index], secret_column)}
            continue

        address = _table_address(_cell(row, address_column), endpoint)
        candidates = [
            stored_row
            for stored_row in stored_rows
            if _table_address(_cell(stored_row, address_column), endpoint) == address
        ]
        if not candidates:
            # No saved row at this address: a key is not carried to a new one.
            restored[index] = {**row, secret_column: ""}
            continue

        keys = {_cell(candidate, secret_column) for candidate in candidates}
        if len(keys) > 1:
            # The address alone is ambiguous: the other cells say which row it
            # is, and one saved row answers for one incoming row only.
            identity = identities[index]
            candidates = [
                candidate for candidate in candidates if _row_identity(candidate) == identity
            ]
            keys = {_cell(candidate, secret_column) for candidate in candidates}
            if len(keys) == 1:
                claims[identity] = claims.get(identity, 0) + 1
                if claims[identity] > len(candidates):
                    return incoming, _secret_refusal_message(row, address_column)
        if len(keys) == 1:
            restored[index] = {**row, secret_column: next(iter(keys))}
            continue
        return incoming, _secret_refusal_message(row, address_column)

    return restored, None


def _restore_url_cells(
    column: str,
    incoming: list[object],
    stored: object,
) -> tuple[object, str | None]:
    """Fill unchanged masked URL cells from the stored route with the same content.

    The row identity is the masked URL plus the canonical other cells (the event
    list for a route), so two routes that mask the same stay apart. Position
    decides only when the whole identity sequence is unchanged, which is what an
    untouched save sends.
    """
    incoming_rows = _rows(incoming)
    stored_rows = _rows(stored)
    stored_urls = [_cell(row, column) for row in stored_rows]
    stored_masks = [mask_credential_url(url) for url in stored_urls]
    other_columns = _other_columns(frozenset({column}), incoming_rows, stored_rows)

    stored_identities = [
        _identity(stored_rows[index], stored_masks[index], other_columns)
        for index in range(len(stored_rows))
    ]
    identities = [_identity(row, _cell(row, column), other_columns) for row in incoming_rows]
    same_rows = identities == stored_identities

    restored: list[object] = list(incoming)
    claims: dict[tuple[object, ...], int] = {}
    for index, row in enumerate(incoming_rows):
        if not isinstance(incoming[index], dict):
            continue
        url = _cell(row, column)
        if MASK not in url:
            continue  # a typed URL is used as typed

        if same_rows:
            restored[index] = {**row, column: stored_urls[index]}
            continue

        matching = [position for position, mask in enumerate(stored_masks) if mask == url]
        urls = {stored_urls[position] for position in matching}
        if len(urls) > 1:
            # The mask alone is ambiguous: the other cells say which route it
            # is, and one saved route answers for one incoming row only.
            identity = identities[index]
            matching = [
                position for position in matching if stored_identities[position] == identity
            ]
            urls = {stored_urls[position] for position in matching}
            if len(urls) == 1:
                claims[identity] = claims.get(identity, 0) + 1
                if claims[identity] > len(matching):
                    return incoming, _route_refusal_message(index)
        if len(urls) == 1:
            restored[index] = {**row, column: next(iter(urls))}
            continue
        return incoming, _route_refusal_message(index)

    return restored, None


def restore_table_value(
    cells: SecretColumn | CredentialUrlColumn | None, incoming: object, stored: object
) -> tuple[object, str | None]:
    """Return the value a save or a Test should use, and why it cannot be one.

    A blank or masked cell is replaced by the stored cell of the row with the
    same address (or mask); its other cells decide between stored rows that share
    it. A blank key with no stored row at its address stays blank; an unmatched
    masked URL and any ambiguous cell are refused instead of guessed. Position
    alone is used only when every row identity in the sequence is unchanged. A
    route table sent as a single row object is restored as a one-row list, the
    shape the notifications save handler stores anyway.
    """
    if isinstance(cells, SecretColumn):
        if not isinstance(incoming, list):
            return incoming, None
        return _restore_secret_cells(cells.column, cells.address, incoming, stored, cells.endpoint)

    if cells is None:
        return incoming, None
    url_column = cells.column
    if isinstance(incoming, dict):
        restored, error = _restore_url_cells(url_column, [incoming], stored)
        if error is not None:
            return incoming, error
        return restored, None
    if not isinstance(incoming, list):
        return incoming, None
    return _restore_url_cells(url_column, incoming, stored)


def _url_secrets_or_url(url: str) -> list[str]:
    """Return what must be scrubbed from a result for one stored URL."""
    if not url:
        return []
    parts = _secret_parts(url)
    if parts is None:
        return [url]
    if parts and _apply_mask(url, parts) == _full_mask(url):
        return [url]
    return parts


def stored_table_secrets(
    cells: SecretColumn | CredentialUrlColumn | None, stored: object
) -> list[str]:
    """Return every stored secret of a mapped table, for scrubbing a Test result."""
    rows = _rows(stored)
    secrets: list[str] = []

    if isinstance(cells, SecretColumn):
        # The table's consumer trims the cell before it uses it, so the result
        # has to quote the trimmed value to match what was sent.
        secrets.extend(_cell(row, cells.column).strip() for row in rows)

    elif cells is not None:
        for row in rows:
            secrets.extend(_url_secrets_or_url(_cell(row, cells.column)))

    return list(dict.fromkeys(secret for secret in secrets if secret))
