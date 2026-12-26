"""Shared coercion helpers for download client config and option values."""

import re
from urllib.parse import urlparse

from shelfmark.core.utils import is_audiobook, normalize_http_url

_NON_PRINTABLE_LATIN1_RE = re.compile(r"[^\x20-\x7e\xa0-\xff]")
_UNSAFE_NZB_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def url_origin(value: str) -> tuple[str, str, int] | None:
    """Return the normalized ``(scheme, host, port)`` origin of an HTTP(S) URL."""
    if "\\" in value:
        # urllib.parse and Requests/urllib3 disagree on backslashes in authorities,
        # which can make a validated redirect resolve to a different host.
        return None
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        return None

    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or not hostname:
        return None

    if port is None:
        port = 443 if scheme == "https" else 80

    return scheme, hostname, port


def redirect_target_allowed(
    current_url: str,
    next_url: str,
    configured_origin: tuple[str, str, int] | None,
    *,
    allow_https_upgrade: bool = True,
) -> bool:
    """Allow same-origin redirects, plus an optional http→https upgrade on the same host.

    Downgrades from an HTTPS hop and cross-host redirects are always refused, so
    credentials are never forwarded to a less secure or unexpected target.
    """
    current_origin = url_origin(current_url)
    next_origin = url_origin(next_url)
    if configured_origin is None or current_origin is None or next_origin is None:
        return False
    if current_origin[0] == "https" and next_origin[0] != "https":
        return False
    if next_origin in (configured_origin, current_origin):
        return True
    if not allow_https_upgrade:
        return False
    if current_origin[0] != "http" or next_origin[0] != "https":
        return False
    if current_origin[1] != next_origin[1]:
        return False
    return current_origin[2] == next_origin[2] or (
        current_origin[2] == 80 and next_origin[2] == 443
    )


def nzb_filename_from_name(name: str) -> str:
    """Build a safe ``.nzb`` upload filename from a release name."""
    base = _UNSAFE_NZB_FILENAME_CHARS.sub(" ", name or "")
    base = re.sub(r"\s+", " ", base).strip(" .")
    if base.lower().endswith(".nzb"):
        base = base[:-4].rstrip(" .")
    return f"{base or 'download'}.nzb"


def config_text(value: object, default: str = "") -> str:
    """Coerce config values to strings without losing explicit empty defaults."""
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)


def normalize_http_header_value(value: object) -> str:
    """Strip non-printable/non-Latin-1 characters and surrounding whitespace from a header value."""
    return _NON_PRINTABLE_LATIN1_RE.sub("", config_text(value)).strip()


def resolve_download_dir(
    *,
    separate: bool,
    shared_dir: str,
    book_dir: str,
    audiobook_dir: str,
    content_type: object,
) -> str:
    """Pick the client save directory; empty means use the client's own default."""
    if not separate:
        return shared_dir
    if is_audiobook(content_type if isinstance(content_type, str) else None):
        return audiobook_dir
    return book_dir


def normalize_http_config_url(value: object, *, require_string: bool = False) -> str:
    """Normalize HTTP(S) config URLs with optional strict string-only input handling."""
    if require_string and not isinstance(value, str):
        return ""
    return normalize_http_url(config_text(value))


def coerce_optional_int(value: object) -> int | None:
    """Convert optional numeric inputs to ints."""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        return int(value)
    msg = f"Expected int-compatible value, got {type(value).__name__}"
    raise TypeError(msg)


def coerce_optional_float(value: object) -> float | None:
    """Convert optional numeric inputs to floats."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return float(value)
    msg = f"Expected float-compatible value, got {type(value).__name__}"
    raise TypeError(msg)
