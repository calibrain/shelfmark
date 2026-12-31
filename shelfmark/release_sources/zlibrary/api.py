"""Z-Library eAPI client: login, search, account quota and download-link resolution.

The eAPI is the JSON API Z-Library's mobile apps use (``/eapi/...`` on any Z-Library
domain). Every answer is an envelope ``{"success": 1, ...}`` or
``{"success": 0, "error": "..."}``, often with a 4xx status. An account is identified by
the ``remix_userid`` / ``remix_userkey`` pair that ``/eapi/user/login`` returns, or that a
browser session already holds; it is sent as cookies and works on every domain.

Domains come and go, and several answer non-browser clients with a DiamWall page (HTTP
307 back to themselves, 513 or 517) instead of JSON. Each request therefore walks the
configured domains in order, starting with the last one that answered. A domain that does
not reply with an eAPI envelope is asked once more as Chrome (chrome_client.py), then
skipped. Redirects are never followed: the session cookies must not travel to wherever a
redirect points.

All shelfmark-stateful behaviour (config, task naming) lives in source.py/handler.py.
"""

from __future__ import annotations

import hmac
import re
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import requests

from shelfmark.core.languages import normalize_language
from shelfmark.core.logger import setup_logger
from shelfmark.download import http as downloader
from shelfmark.download import network
from shelfmark.release_sources.zlibrary.chrome_client import (
    ResponseTooLargeError,
    send_as_chrome,
)

logger = setup_logger(__name__)

DEFAULT_TIMEOUT = (5, 15)

# Largest answer kept in memory, counted after decompression.
_MAX_ANSWER_BYTES = 10 * 1024 * 1024

# The search endpoint answers 400 "Access denied" to a request without a client
# ``source`` header, with or without an account; the mobile apps send one.
_EAPI_HEADERS = {
    "User-Agent": downloader.DOWNLOAD_HEADERS["User-Agent"],
    "Accept": "application/json",
    "source": "android",
}

# Z-Library's own names for languages that Shelfmark knows under another one.
_LANGUAGE_NAMES = {"brazilian": "pt", "simplified chinese": "zh"}

# Errors the eAPI answers when it does not accept the session sent with a request.
_SESSION_REJECTED_ERRORS = frozenset({"invalid credentials", "please login"})

# Book ids are numeric and hashes short hex strings; anything else is refused before it
# is put into a request path.
_BOOK_ID_RE = re.compile(r"^\d{1,20}$")
_BOOK_HASH_RE = re.compile(r"^[0-9A-Za-z]{1,64}$")


class ZLibraryError(Exception):
    """A Z-Library request failed: no domain answered, or the eAPI refused it."""


class ZLibraryAuthError(ZLibraryError):
    """Z-Library did not accept the configured account."""


class ZLibraryLimitError(ZLibraryError):
    """The account has used its daily download allowance."""


class _UnusableDomainError(Exception):
    """The domain answered with something other than an eAPI envelope."""


@dataclass(frozen=True)
class ZLibraryBook:
    """One book from a Z-Library search."""

    id: str
    hash: str
    title: str
    author: str | None
    year: str | None
    language: str | None
    extension: str | None
    size_bytes: int | None
    size: str | None
    info_url: str | None
    rating: float | None = None  # readers' rating, out of 5


@dataclass(frozen=True)
class ZLibraryProfile:
    """The logged-in account and its daily download allowance."""

    name: str | None
    downloads_today: int | None
    downloads_limit: int | None

    @property
    def limit_reached(self) -> bool:
        """True when the account has no downloads left today."""
        return (
            self.downloads_today is not None
            and self.downloads_limit is not None
            and self.downloads_today >= self.downloads_limit
        )


@dataclass(frozen=True)
class _Session:
    user_id: str
    user_key: str

    def cookie_header(self) -> str:
        return f"remix_userid={self.user_id}; remix_userkey={self.user_key}"


def is_valid_book_ref(book_id: str, book_hash: str) -> bool:
    """Whether ``book_id`` / ``book_hash`` look like a Z-Library book reference."""
    return bool(_BOOK_ID_RE.fullmatch(book_id) and _BOOK_HASH_RE.fullmatch(book_hash))


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        try:
            return int(value.strip())
        except ValueError:  # isdigit() accepts digits int() rejects, such as "²"
            return None
    return None


def _rating_or_none(value: object) -> float | None:
    """Read a rating out of 5; Z-Library sends 0 for a book that nobody rated."""
    try:
        rating = float(str(value))
    except ValueError:
        return None
    return rating if 0 < rating <= 5 else None


def _language_or_none(value: object) -> str | None:
    """Return the language code, for the names of Z-Library too."""
    name = str(value or "").strip()
    return normalize_language(_LANGUAGE_NAMES.get(name.lower(), name))


def _text_or_none(value: object) -> str | None:
    if isinstance(value, str | int) and not isinstance(value, bool):
        text = str(value).strip()
        return text or None
    return None


def _http_url_or_none(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
    except ValueError:  # e.g. an unbalanced IPv6 bracket
        return None
    if parts.scheme not in ("http", "https") or not hostname:
        return None
    return value


def _error_text(payload: dict[str, Any], fallback: str) -> str:
    error = payload.get("error")
    return error.strip() if isinstance(error, str) and error.strip() else fallback


def _read_body(response: requests.Response) -> requests.Response:
    """Load the body of a ``stream=True`` response, refusing one that is too large."""
    body = bytearray()
    try:
        for chunk in response.iter_content(chunk_size=64 * 1024):
            body += chunk
            if len(body) > _MAX_ANSWER_BYTES:
                msg = f"answer larger than {_MAX_ANSWER_BYTES} bytes"
                raise ResponseTooLargeError(msg)
    finally:
        response.close()
    response._content = bytes(body)  # what .json() reads
    return response


def _envelope(response: requests.Response) -> dict[str, Any]:
    """Return the eAPI envelope of a response, or raise _UnusableDomainError."""
    if response.is_redirect or response.status_code in (513, 517):
        # DiamWall either redirects back to the same URL or refuses with 513/517.
        msg = f"blocked by the anti-bot wall (HTTP {response.status_code})"
        raise _UnusableDomainError(msg)
    try:
        payload = response.json()
    except ValueError:
        msg = f"did not answer as the Z-Library eAPI (HTTP {response.status_code})"
        raise _UnusableDomainError(msg) from None
    if not isinstance(payload, dict) or "success" not in payload:
        msg = f"did not answer as the Z-Library eAPI (HTTP {response.status_code})"
        raise _UnusableDomainError(msg)
    return payload


def _parse_book(item: object) -> ZLibraryBook | None:
    if not isinstance(item, dict):
        return None
    book_id = _text_or_none(item.get("id"))
    book_hash = _text_or_none(item.get("hash"))
    title = _text_or_none(item.get("title"))
    if not book_id or not book_hash or not title or not is_valid_book_ref(book_id, book_hash):
        return None
    year = _int_or_none(item.get("year"))
    extension = _text_or_none(item.get("extension"))
    return ZLibraryBook(
        id=book_id,
        hash=book_hash,
        title=title,
        author=_text_or_none(item.get("author")),
        year=str(year) if year else None,
        language=_language_or_none(item.get("language")),
        extension=extension.lower() if extension else None,
        size_bytes=_int_or_none(item.get("filesize")) or None,
        size=_text_or_none(item.get("filesizeString")),
        info_url=_http_url_or_none(item.get("href")),
        rating=_rating_or_none(item.get("interestScore")),
    )


class ZLibraryClient:
    """Z-Library eAPI client bound to a list of domains and one account.

    Searching needs no account. Everything else uses a session: the saved
    ``remix_userid`` / ``remix_userkey`` pair when no email and password are set,
    otherwise one obtained by logging in. A logged-in session is cached per email at
    module level and reused while the password is unchanged; a request the eAPI answers
    with "Please login" drops it and logs in once more.
    """

    _lock = threading.Lock()
    _sessions: dict[str, tuple[str, _Session]] = {}  # noqa: RUF012 - email -> (password, session)
    _last_good_domain: str | None = None
    _chrome_domains: set[str] = set()  # noqa: RUF012 - those that only answer Chrome

    def __init__(
        self,
        domains: list[str],
        *,
        email: str = "",
        password: str = "",
        session_user_id: str = "",
        session_key: str = "",
    ) -> None:
        """Bind the client to the domains to try, in order, and to one account."""
        self.domains = [domain.rstrip("/") for domain in domains if domain]
        self.email = email
        self.password = password
        self.session_user_id = session_user_id
        self.session_key = session_key

    @property
    def _uses_password(self) -> bool:
        return bool(self.email and self.password)

    @property
    def has_account(self) -> bool:
        """Whether an email and password or a saved session is configured."""
        return self._uses_password or bool(self.session_user_id and self.session_key)

    # --- transport ---

    def _ordered_domains(self) -> list[str]:
        last_good = ZLibraryClient._last_good_domain
        if last_good in self.domains:
            return [last_good, *(domain for domain in self.domains if domain != last_good)]
        return list(self.domains)

    def _ask(
        self,
        method: str,
        domain: str,
        path: str,
        *,
        data: list[tuple[str, str]] | None,
        headers: dict[str, str],
        timeout: tuple[int, int],
    ) -> dict[str, Any]:
        """Send one eAPI request to ``domain``, as Chrome when it refuses plain requests."""
        url = f"{domain}{path}"
        if domain not in self._chrome_domains:
            response = network.get_session().request(
                method,
                url,
                data=data,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
                stream=True,
            )
            try:
                return _envelope(_read_body(response))
            except _UnusableDomainError as exc:
                logger.debug("Z-Library domain %s asked again as Chrome: %s", domain, exc)

        # Forgotten until Chrome gets an answer, so a failure starts over with a plain request.
        self._chrome_domains.discard(domain)
        payload = _envelope(
            send_as_chrome(
                method,
                url,
                data=data,
                headers=headers,
                timeout=timeout,
                max_bytes=_MAX_ANSWER_BYTES,
            )
        )
        self._chrome_domains.add(domain)
        return payload

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: list[tuple[str, str]] | None = None,
        session: _Session | None = None,
        timeout: tuple[int, int] = DEFAULT_TIMEOUT,
    ) -> dict[str, Any]:
        """Send one eAPI request to the first domain that answers with an envelope."""
        if not self.domains:
            msg = "No Z-Library domains are configured"
            raise ZLibraryError(msg)

        headers = dict(_EAPI_HEADERS)
        if session is not None:
            headers["Cookie"] = session.cookie_header()
        problems: list[str] = []
        for domain in self._ordered_domains():
            host = urlsplit(domain).hostname or domain
            try:
                payload = self._ask(
                    method, domain, path, data=data, headers=headers, timeout=timeout
                )
            except requests.exceptions.RequestException as exc:
                # The type only: an invalid-header error quotes the Cookie header.
                logger.debug("Z-Library request to %s failed: %s", host, type(exc).__name__)
                problems.append(f"{host}: {type(exc).__name__}")
                continue
            except _UnusableDomainError as exc:
                logger.debug("Z-Library domain %s skipped: %s", host, exc)
                problems.append(f"{host}: {exc}")
                continue
            ZLibraryClient._last_good_domain = domain
            return payload

        msg = "No Z-Library domain answered (" + "; ".join(problems) + ")"
        raise ZLibraryError(msg)

    # --- account ---

    def login(self) -> _Session:
        """Log in with the email and password and return a fresh session."""
        if not self._uses_password:
            msg = "Z-Library email and password are required to log in"
            raise ZLibraryAuthError(msg)
        payload = self._request(
            "POST",
            "/eapi/user/login",
            data=[("email", self.email), ("password", self.password)],
        )
        if payload.get("success") != 1:
            error = _error_text(payload, "login was rejected")
            msg = f"Z-Library login failed: {error}"
            raise ZLibraryAuthError(msg)
        user = payload.get("user")
        user = user if isinstance(user, dict) else {}
        user_id = _text_or_none(user.get("id"))
        user_key = _text_or_none(user.get("remix_userkey") or user.get("remix_user_key"))
        if not user_id or not user_key:
            msg = "Z-Library login did not return a session"
            raise ZLibraryAuthError(msg)

        session = _Session(user_id, user_key)
        with self._lock:
            self._sessions[self.email] = (self.password, session)
        return session

    def _session(self) -> _Session:
        if not self._uses_password:
            if self.session_user_id and self.session_key:
                return _Session(self.session_user_id, self.session_key)
            msg = "Z-Library needs an email and password, or a saved session, to download"
            raise ZLibraryAuthError(msg)
        with self._lock:
            cached = self._sessions.get(self.email)
        if cached and hmac.compare_digest(cached[0].encode(), self.password.encode()):
            return cached[1]
        return self.login()

    def _authed_request(self, method: str, path: str) -> dict[str, Any]:
        payload = self._request(method, path, session=self._session())
        if payload.get("success") == 1:
            return payload
        rejected = _error_text(payload, "").lower() in _SESSION_REJECTED_ERRORS
        if not rejected:
            return payload
        if not self._uses_password:
            msg = "Z-Library did not accept the saved session; copy a fresh one from your browser"
            raise ZLibraryAuthError(msg)
        logger.debug("Z-Library session expired, logging in again")
        with self._lock:
            self._sessions.pop(self.email, None)
        return self._request(method, path, session=self.login())

    def profile(self) -> ZLibraryProfile:
        """Return the account name and its daily download allowance."""
        payload = self._authed_request("GET", "/eapi/user/profile")
        if payload.get("success") != 1:
            error = _error_text(payload, "profile request was rejected")
            msg = f"Z-Library profile failed: {error}"
            raise ZLibraryError(msg)
        user = payload.get("user")
        user = user if isinstance(user, dict) else {}
        today = user.get("downloads_today", user.get("dailyDownloadsCount"))
        limit = user.get("downloads_limit", user.get("dailyDownloadLimit"))
        return ZLibraryProfile(
            name=_text_or_none(user.get("name")) or _text_or_none(user.get("email")),
            downloads_today=_int_or_none(today),
            downloads_limit=_int_or_none(limit),
        )

    # --- catalogue ---

    def search(
        self,
        query: str,
        *,
        extensions: list[str] | None = None,
        limit: int = 25,
        timeout: tuple[int, int] = DEFAULT_TIMEOUT,
    ) -> list[ZLibraryBook]:
        """Search the catalogue; ``extensions`` limits the file formats returned."""
        data = [("message", query), ("limit", str(limit))]
        data.extend(("extensions[]", extension) for extension in extensions or [])
        payload = self._request("POST", "/eapi/book/search", data=data, timeout=timeout)
        if payload.get("success") != 1:
            error = _error_text(payload, "search was rejected")
            msg = f"Z-Library search failed: {error}"
            raise ZLibraryError(msg)
        books = payload.get("books")
        if not isinstance(books, list):
            return []
        return [book for book in map(_parse_book, books) if book is not None]

    def file_link(self, book_id: str, book_hash: str) -> str:
        """Resolve a book to its time-limited download URL.

        Raises ZLibraryLimitError when the refusal is the daily download limit, checked
        against the account profile since the eAPI's wording for it is not stable.
        """
        if not is_valid_book_ref(book_id, book_hash):
            msg = f"Invalid Z-Library book reference {book_id}:{book_hash}"
            raise ZLibraryError(msg)
        payload = self._authed_request("GET", f"/eapi/book/{book_id}/{book_hash}/file")
        if payload.get("success") == 1:
            file_info = payload.get("file")
            link = file_info.get("downloadLink") if isinstance(file_info, dict) else None
            link = _http_url_or_none(link or payload.get("downloadLink"))
            if link:
                return link
            msg = "Z-Library did not return a download link"
            raise ZLibraryError(msg)

        error = _error_text(payload, "the download was refused")
        self.raise_if_limit_reached()
        msg = f"Z-Library refused the download: {error}"
        raise ZLibraryError(msg)

    def raise_if_limit_reached(self) -> None:
        """Raise ZLibraryLimitError when today's downloads are used up.

        Any failure to read the profile is ignored: this only explains a failure the
        caller already has.
        """
        try:
            profile = self.profile()
        except ZLibraryError as exc:
            logger.debug("Could not read the Z-Library download allowance: %s", exc)
            return
        if profile.limit_reached:
            msg = (
                "Z-Library daily download limit reached "
                f"({profile.downloads_today} of {profile.downloads_limit} used today)"
            )
            raise ZLibraryLimitError(msg)
