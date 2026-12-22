"""abook.link API client - catalogue search and release unlocking (api/abook/v1)."""

from __future__ import annotations

import time
from typing import Any

import requests

from shelfmark.core.logger import setup_logger
from shelfmark.download.network import NetworkSession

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
    retry_after: int | None = None
    raw_retry_after = response.headers.get("Retry-After") if response.headers else None
    if raw_retry_after and str(raw_retry_after).isdigit():
        retry_after = int(raw_retry_after)
    if response.status_code == 429 and code == "unlock_limit":
        return AbookLinkUnlockLimitError(message, status=429, code=code, retry_after=retry_after)
    return AbookLinkApiError(
        message, status=response.status_code, code=code, retry_after=retry_after
    )


class AbookLinkClient:
    """Client for the abook.link developer API (Bearer key, /api/abook/v1 routes)."""

    def __init__(self, api_key: str, *, timeout: int = REQUEST_TIMEOUT) -> None:
        """Initialize the client with a member's API key."""
        self.api_key = str(api_key or "").strip()
        self.timeout = timeout
        self._session = NetworkSession()

    def _request(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        method: str = "GET",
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
                if err.code == "rate_limited" and attempt < _MAX_RATE_LIMIT_RETRIES:
                    wait_s = min(err.retry_after or 5, _MAX_RETRY_AFTER_SECONDS)
                    logger.info("abook.link rate limited; waiting %ss before retrying", wait_s)
                    time.sleep(wait_s)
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

    def get_book(self, book_id: str | int) -> dict[str, Any]:
        """One release thread with its details (catalogue:read; free)."""
        data = self._request(f"/books/{book_id}")
        item = data.get("item")
        return item if isinstance(item, dict) else data

    def unlock_book(self, book_id: str | int) -> dict[str, Any]:
        """Thank the release and return its searchString / password (releases:unlock).

        Counts against the daily API unlock limit the first time; re-unlocking
        an already-thanked post works and does not use quota.
        """
        return self._request(f"/books/{book_id}/unlock", method="POST")
