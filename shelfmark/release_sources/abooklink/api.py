"""abook.link API client - catalogue search and release unlocking (api/abook/v1)."""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any

import requests

from shelfmark.core.logger import setup_logger
from shelfmark.download.network import NetworkSession

if TYPE_CHECKING:
    from threading import Event

logger = setup_logger(__name__)

ABOOKLINK_BASE_URL = "https://abook.link"
ABOOKLINK_API_PREFIX = "/api/abook/v1"
REQUEST_TIMEOUT = 25
# The API allows 60 requests/min across all keys; wait out one short rate limit.
_MAX_RATE_LIMIT_RETRIES = 1
_MAX_RETRY_AFTER_SECONDS = 65


class AbookLinkApiError(Exception):
    """An abook.link API request failed. The message never contains the API key."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after


class AbookLinkUnlockLimitError(AbookLinkApiError):
    """Daily API unlock quota reached (429 unlock_limit)."""


def _parse_retry_after(raw: object) -> int | None:
    """Parse a Retry-After header value (delta-seconds or HTTP-date) to seconds."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    try:
        when = parsedate_to_datetime(text)
    except TypeError, ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    # Round up so a sub-second remainder never turns into an immediate retry.
    return max(0, math.ceil((when - datetime.now(UTC)).total_seconds()))


def _error_from_response(response: requests.Response) -> AbookLinkApiError:
    """Map an error response to an AbookLinkApiError (keeps the API's code/message)."""
    code: str | None = None
    message = f"abook.link returned HTTP {response.status_code}"
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        code = body["error"].get("code")
        message = str(body["error"].get("message") or message)
    retry_after = _parse_retry_after(
        response.headers.get("Retry-After") if response.headers else None
    )
    if response.status_code == 429 and code == "unlock_limit":
        return AbookLinkUnlockLimitError(message, status=429, code=code, retry_after=retry_after)
    return AbookLinkApiError(
        message, status=response.status_code, code=code, retry_after=retry_after
    )


class AbookLinkClient:
    """Client for the abook.link developer API (Bearer key, /api/abook/v1 routes)."""

    def __init__(
        self,
        api_key: str,
        *,
        timeout: int = REQUEST_TIMEOUT,
        cancel_flag: Event | None = None,
    ) -> None:
        """Initialize the client with a member's API key."""
        self.api_key = str(api_key or "").strip()
        self.timeout = timeout
        self._session = NetworkSession()
        self._cancel_flag = cancel_flag

    def _check_cancelled(self) -> None:
        """Raise when the caller asked to cancel the running download."""
        if self._cancel_flag is not None and self._cancel_flag.is_set():
            msg = "Cancelled"
            raise AbookLinkApiError(msg, code="cancelled")

    def _wait(self, seconds: float) -> None:
        """Sleep between retries, returning immediately when cancelled."""
        if self._cancel_flag is not None:
            if self._cancel_flag.wait(seconds):
                self._check_cancelled()
        else:
            time.sleep(seconds)

    def _request(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        method: str = "GET",
        wait_for_rate_limit: bool = True,
    ) -> dict[str, Any]:
        """Send one API request, waiting out a single short rate-limit response."""
        if not self.api_key:
            msg = "abook.link API key is not configured"
            raise AbookLinkApiError(msg)
        if not path.startswith("/"):
            path = "/" + path
        url = f"{ABOOKLINK_BASE_URL}{ABOOKLINK_API_PREFIX}{path}"
        clean_params = (
            {k: v for k, v in params.items() if v is not None and str(v) != ""} if params else None
        )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }

        for attempt in range(_MAX_RATE_LIMIT_RETRIES + 1):
            self._check_cancelled()
            try:
                response = self._session.request(
                    method,
                    url,
                    params=clean_params,
                    headers=headers,
                    timeout=self.timeout,
                    data="" if method == "POST" else None,
                )
            except requests.RequestException as exc:
                msg = f"Could not reach abook.link: {exc.__class__.__name__}"
                raise AbookLinkApiError(msg) from exc

            if response.status_code == 429:
                err = _error_from_response(response)
                wait_s = err.retry_after if err.retry_after is not None else 5
                # Never retry before the server's Retry-After has elapsed: give the
                # rate-limit error back when the wait is longer than we'll block.
                if (
                    wait_for_rate_limit
                    and err.code == "rate_limited"
                    and attempt < _MAX_RATE_LIMIT_RETRIES
                    and wait_s <= _MAX_RETRY_AFTER_SECONDS
                ):
                    logger.info("abook.link rate limited; waiting %ss before retrying", wait_s)
                    self._wait(wait_s)
                    continue
                raise err
            if response.status_code >= 400:
                raise _error_from_response(response)

            try:
                data = response.json()
            except ValueError as exc:
                msg = "abook.link returned an unreadable response"
                raise AbookLinkApiError(msg) from exc
            if not isinstance(data, dict):
                msg = "abook.link returned an unexpected response"
                raise AbookLinkApiError(msg)
            return data

        msg = "abook.link rate limit retry exhausted"
        raise AbookLinkApiError(msg)

    def capabilities(self) -> dict[str, Any]:
        """Scopes, limits and allowed release boards for this key."""
        return self._request("/capabilities")

    def search_books(
        self,
        *,
        query: str | None = None,
        title: str | None = None,
        author: str | None = None,
        narrator: str | None = None,
        series: str | None = None,
        board: str | None = None,
        limit: int | None = 20,
        before: str | None = None,
    ) -> dict[str, Any]:
        """Catalogue search (catalogue:read scope). Never spends an unlock."""
        return self._request(
            "/books",
            params={
                "q": query,
                "title": title,
                "author": author,
                "narrator": narrator,
                "series": series,
                "board": board,
                "limit": limit,
                "before": before,
            },
        )

    def get_book(self, book_id: str | int, *, wait_for_rate_limit: bool = True) -> dict[str, Any]:
        """One release thread with its details (catalogue:read; free).

        Optional detail lookups pass ``wait_for_rate_limit=False`` so a rate limit
        returns to the caller immediately instead of consuming the search budget.
        """
        data = self._request(f"/books/{book_id}", wait_for_rate_limit=wait_for_rate_limit)
        item = data.get("item")
        return item if isinstance(item, dict) else data

    def unlock_book(self, book_id: str | int) -> dict[str, Any]:
        """Thank the release and return its searchString / password (releases:unlock).

        Counts against the daily API unlock limit the first time; re-unlocking
        an already-thanked post works and does not use quota.
        """
        return self._request(f"/books/{book_id}/unlock", method="POST")
