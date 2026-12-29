"""Regression tests for HTTP content encoding negotiation."""

from requests import Request, Session

from shelfmark.download.http import DOWNLOAD_HEADERS


def test_download_headers_preserve_session_encoding_negotiation():
    with Session() as session:
        session.headers["Accept-Encoding"] = "gzip, deflate"
        request = session.prepare_request(
            Request("GET", "https://example.invalid/", headers=DOWNLOAD_HEADERS)
        )
    assert request.headers["Accept-Encoding"] == "gzip, deflate"
