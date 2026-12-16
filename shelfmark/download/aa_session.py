"""In-memory Anna's Archive session authentication using the account secret key.

Unauthenticated requests to Anna's Archive `/search` and `/md5/` pages are often
gated behind a DDoS-Guard JavaScript challenge. Signing in with a form-encoded
``POST /account/`` (field ``key``) returns an ``aa_*`` session cookie (such as
``aa_account_id2``) that skips the challenge on subsequent requests to the same
origin.

Security invariants:
- Only activated on HTTPS origins belonging to configured Anna's Archive mirrors.
- The account key is read from ``AA_DONATOR_KEY`` and never logged or stored in
  the cache key (which uses SHA-256 of the key).
- Session cookies live only in process memory and are never persisted to disk.
- Login uses ``allow_redirects=False`` and checks ``ensure_public_destination``.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import requests
from requests.cookies import RequestsCookieJar

from shelfmark.bypass import cookie_store
from shelfmark.bypass.challenge import challenge_marker
from shelfmark.core import search_deadline
from shelfmark.core.config import config as app_config
from shelfmark.core.logger import setup_logger
from shelfmark.core.request_helpers import coerce_bool, normalize_optional_text
from shelfmark.download import network

if TYPE_CHECKING:
    from threading import Event

logger = setup_logger(__name__)

_SESSION_TTL_SECONDS = 6 * 60 * 60.0
_FAILED_LOGIN_TTL_SECONDS = 60.0
_MAX_SESSIONS = 32
_LOGIN_TIMEOUT = (5, 20)
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
)
_CHALLENGE_STATUSES = (
    HTTPStatus.FORBIDDEN,
    HTTPStatus.SERVICE_UNAVAILABLE,
    513,
)
_LOGIN_ERRORS = (OSError, requests.exceptions.RequestException, ValueError)


@dataclass(frozen=True)
class _SessionEntry:
    cookies: dict[str, str]
    expires_at: float


_cache_lock = threading.Lock()
_sessions: dict[tuple[str, str], _SessionEntry] = {}
_inflight: dict[tuple[str, str], threading.Event] = {}


def _https_origin(url: str) -> str | None:
    """Return normalized ``https://host[:port]`` origin, or None if not HTTPS."""
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = parsed.port
    if port is not None and port != 443:
        return f"https://{host}:{port}"
    return f"https://{host}"


def _configured_aa_origins() -> set[str]:
    """Normalized HTTPS origins of all configured Anna's Archive mirrors."""
    origins: set[str] = set()
    candidates: list[str] = []
    base = network.get_aa_base_url()
    if base:
        candidates.append(base)
    candidates.extend(network.get_available_aa_urls())
    for candidate in candidates:
        origin = _https_origin(candidate)
        if origin is not None:
            origins.add(origin)
    return origins


def is_configured_aa_url(url: str) -> bool:
    """Return True when AA session auth is enabled and ``url`` is a configured AA HTTPS origin."""
    if not normalize_optional_text(app_config.get("AA_DONATOR_KEY")):
        return False
    origin = _https_origin(url)
    if origin is None:
        return False
    return origin in _configured_aa_origins()


def _cache_key(origin: str, account_key: str) -> tuple[str, str]:
    digest = hashlib.sha256(account_key.encode("utf-8")).hexdigest()
    return origin, digest


def _is_login_challenge(response: requests.Response) -> bool:
    """Detect DDoS-Guard/Cloudflare challenges on the login POST response."""
    if response.status_code == HTTPStatus.FORBIDDEN:
        server = (response.headers.get("Server") or "").lower()
        if "ddos-guard" in server or "cloudflare" in server:
            return True
    if response.is_redirect:
        location = response.headers.get("Location") or ""
        if "check=1" in location:
            return True
    if response.status_code in _CHALLENGE_STATUSES:
        content_type = (response.headers.get("Content-Type") or "").lower()
        if not content_type or "html" in content_type:
            try:
                if challenge_marker(response.text):
                    return True
            except UnicodeDecodeError, ValueError:
                return False
    return False


def _extract_aa_cookies(response: requests.Response) -> dict[str, str]:
    """Extract ``aa_*`` session cookies from a login response."""
    found: dict[str, str] = {}
    jar = getattr(response, "cookies", None)
    if jar:
        for name, value in jar.items():
            if isinstance(name, str) and name.startswith("aa_") and value:
                found[name] = str(value)
    if found:
        return found

    raw_headers: list[str] = []
    raw = getattr(response, "raw", None)
    raw_hdrs = getattr(raw, "headers", None)
    getlist = getattr(raw_hdrs, "getlist", None)
    if callable(getlist):
        items = getlist("Set-Cookie")
        if isinstance(items, Iterable) and not isinstance(items, (str, bytes)):
            raw_headers.extend(str(item) for item in items)
    else:
        header_val = response.headers.get("Set-Cookie")
        if header_val:
            raw_headers.append(header_val)

    for header_line in raw_headers:
        parsed_cookie: SimpleCookie = SimpleCookie()
        try:
            parsed_cookie.load(header_line)
        except CookieError:
            continue
        for name, morsel in parsed_cookie.items():
            if name.startswith("aa_") and morsel.value:
                found[name] = morsel.value
    return found


def _store_entry(key: tuple[str, str], entry: _SessionEntry) -> None:
    _sessions.pop(key, None)
    _sessions[key] = entry
    while len(_sessions) > _MAX_SESSIONS:
        oldest = next(iter(_sessions))
        _sessions.pop(oldest, None)


def _perform_login(
    origin: str,
    account_key: str,
    *,
    user_agent: str | None,
    session: network.NetworkSession | None,
) -> tuple[dict[str, str], bool]:
    """Execute ``POST <origin>/account/`` and return ``(cookies, rejected)``."""
    login_url = f"{origin}/account/"
    try:
        network.ensure_public_destination(login_url)
    except network.UnsafeDestinationError as exc:
        logger.warning("Blocked AA session login to non-public destination: %s", exc)
        return {}, False

    hostname = urlparse(origin).hostname or ""
    effective_ua = user_agent or _DEFAULT_USER_AGENT
    cf_cookies: dict[str, str] = {}
    if coerce_bool(app_config.get("USE_CF_BYPASS", True)) and hostname:
        cf_cookies = cookie_store.get_cf_cookies_for_domain(hostname)
        stored_ua = cookie_store.get_cf_user_agent_for_domain(hostname)
        if stored_ua:
            effective_ua = stored_ua

    headers = {
        "User-Agent": effective_ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    request_client = session or network.get_session()
    try:
        response = request_client.post(
            login_url,
            data={"key": account_key},
            headers=headers,
            cookies=cf_cookies or None,
            timeout=_LOGIN_TIMEOUT,
            allow_redirects=False,
            hooks=network.REDIRECT_GUARD_HOOKS,
        )
    except _LOGIN_ERRORS as exc:
        logger.debug("AA session login request failed for %s: %s", origin, type(exc).__name__)
        return {}, False

    if _is_login_challenge(response):
        logger.debug(
            "AA session login hit a bot challenge on %s (HTTP %s)", origin, response.status_code
        )
        return {}, False

    aa_cookies = _extract_aa_cookies(response)
    if aa_cookies:
        logger.info("Authenticated AA session for %s (%s cookie(s))", origin, len(aa_cookies))
        return aa_cookies, False

    if response.status_code < HTTPStatus.INTERNAL_SERVER_ERROR:
        logger.warning(
            "Anna's Archive did not issue a session cookie for %s (HTTP %s); check AA_DONATOR_KEY",
            origin,
            response.status_code,
        )
        return {}, True

    logger.debug("AA session login returned HTTP %s on %s", response.status_code, origin)
    return {}, False


def get_aa_session_cookies(
    url: str,
    *,
    user_agent: str | None = None,
    session: network.NetworkSession | None = None,
    cancel_flag: Event | None = None,
    force_refresh: bool = False,
) -> dict[str, str]:
    """Return in-memory ``aa_*`` session cookies for ``url``, logging in on demand."""
    account_key = normalize_optional_text(app_config.get("AA_DONATOR_KEY"))
    if not account_key:
        return {}

    origin = _https_origin(url)
    if origin is None or origin not in _configured_aa_origins():
        return {}

    if (cancel_flag and cancel_flag.is_set()) or search_deadline.expired():
        return {}

    key = _cache_key(origin, account_key)
    waited = False

    while True:
        with _cache_lock:
            now = time.monotonic()
            if force_refresh:
                _sessions.pop(key, None)
                force_refresh = False
            else:
                entry = _sessions.get(key)
                if entry is not None and now < entry.expires_at:
                    return dict(entry.cookies)
                if entry is not None:
                    _sessions.pop(key, None)
                if waited:
                    return {}

            waiter = _inflight.get(key)
            if waiter is None:
                my_event = threading.Event()
                _inflight[key] = my_event
                break

        # Another thread is already logging in for this (origin, key); wait for it.
        waiter.wait(timeout=_LOGIN_TIMEOUT[0] + _LOGIN_TIMEOUT[1] + 5)
        waited = True
        if (cancel_flag and cancel_flag.is_set()) or search_deadline.expired():
            return {}

    try:
        aa_cookies, rejected = _perform_login(
            origin,
            account_key,
            user_agent=user_agent,
            session=session,
        )
        now = time.monotonic()
        with _cache_lock:
            if aa_cookies:
                _store_entry(
                    key,
                    _SessionEntry(
                        cookies=dict(aa_cookies),
                        expires_at=now + _SESSION_TTL_SECONDS,
                    ),
                )
            elif rejected:
                _store_entry(
                    key,
                    _SessionEntry(
                        cookies={},
                        expires_at=now + _FAILED_LOGIN_TTL_SECONDS,
                    ),
                )
        return dict(aa_cookies)
    finally:
        with _cache_lock:
            if _inflight.get(key) is my_event:
                _inflight.pop(key, None)
            my_event.set()


def build_domain_scoped_cookies(url: str, cookies: Mapping[str, str]) -> RequestsCookieJar:
    """Scope ``aa_*`` cookies to ``url``'s exact HTTPS host so redirects cannot leak them."""
    jar = RequestsCookieJar()
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    is_https = parsed.scheme.lower() == "https"
    for name, value in cookies.items():
        if name.startswith("aa_"):
            if hostname and is_https:
                jar.set(name, value, domain=hostname, secure=True)
        else:
            jar.set(name, value)
    return jar
