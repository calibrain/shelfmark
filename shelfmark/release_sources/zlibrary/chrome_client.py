"""Z-Library requests sent with Chrome's network fingerprint, through curl_cffi.

DiamWall, the anti-bot wall of several Z-Library domains, refuses a client whose TLS and
HTTP/2 handshake, User-Agent and headers do not belong to one browser. curl_cffi sends
Chrome's set, so the ``User-Agent`` and ``Accept`` of the caller are left out here.

This does not go through ``network.get_session()``, so its rules are applied by hand: proxy
and certificate settings, no redirect followed, no cookie kept, and a size limit.
"""

from __future__ import annotations

from typing import Literal, cast
from urllib.parse import urlsplit

import requests
from curl_cffi import CurlOpt
from curl_cffi import requests as curl_requests
from curl_cffi.curl import CURL_WRITEFUNC_ERROR

from shelfmark.download import network

# What Chrome sends for a fetch() made by a page of the site. None removes a header that
# curl_cffi adds for a page load.
_FETCH_HEADERS: dict[str, str | None] = {
    "Accept": "*/*",
    "Priority": "u=1, i",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": None,
    "Upgrade-Insecure-Requests": None,
}


class ResponseTooLargeError(requests.exceptions.RequestException):
    """Raised when an answer is larger than the caller accepts."""


def send_as_chrome(
    method: str,
    url: str,
    *,
    data: list[tuple[str, str]] | None,
    headers: dict[str, str],
    timeout: tuple[int, int],
    max_bytes: int,
) -> requests.Response:
    """Send one request as Chrome and return its answer as a ``requests.Response``."""
    parts = urlsplit(url)
    kept = {k: v for k, v in headers.items() if k.lower() not in ("user-agent", "accept")}
    proxy = network.proxy_for(url)
    # Without these, libcurl would apply its own reading of the proxy environment variables.
    own_proxy_rules = {CurlOpt.NOPROXY: ""} if proxy else {CurlOpt.PROXY: ""}
    body = bytearray()
    too_large = False

    def receive(chunk: bytes) -> int:
        nonlocal too_large
        if len(body) + len(chunk) > max_bytes:
            too_large = True
            return CURL_WRITEFUNC_ERROR
        body.extend(chunk)
        return len(chunk)

    try:
        # thread="gevent": the request runs beside the event loop instead of freezing the app.
        with curl_requests.Session(thread="gevent", curl_options=own_proxy_rules) as session:
            answer = session.request(
                cast(Literal["GET", "POST"], method),
                url,
                data=data,
                headers={**_FETCH_HEADERS, "Referer": f"{parts.scheme}://{parts.netloc}/", **kept},
                impersonate="chrome",
                timeout=timeout,
                allow_redirects=False,
                verify=network.get_ssl_verify(url),
                proxy=proxy,
                content_callback=receive,
            )
    except curl_requests.exceptions.RequestException as exc:
        if too_large:
            msg = f"answer larger than {max_bytes} bytes"
            raise ResponseTooLargeError(msg) from None
        # The type only: the text of a curl error can quote the request.
        raise requests.exceptions.ConnectionError(type(exc).__name__) from None

    response = requests.Response()
    response.status_code = answer.status_code
    response.url = url
    response.headers.update((name, value) for name, value in answer.headers.items() if value)
    response._content = bytes(body)
    return response
