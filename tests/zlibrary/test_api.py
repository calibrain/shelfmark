"""Tests for the Z-Library eAPI client: domain fallback, login, session reuse, limits."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from shelfmark.download.network import get_session as _shared_session
from shelfmark.release_sources.zlibrary import api as zlibrary_api
from shelfmark.release_sources.zlibrary.api import (
    ZLibraryAuthError,
    ZLibraryClient,
    ZLibraryError,
    ZLibraryLimitError,
)

# Shaped like an /eapi/book/search answer.
SEARCH_PAYLOAD = {
    "success": 1,
    "books": [
        {
            "id": 1000001,
            "hash": "a1b2c3",
            "title": "Example Book",
            "author": "Jane Example",
            "year": 2026,
            "language": "English",
            "extension": "EPUB",
            "filesize": 5242880,
            "filesizeString": "5.00 MB",
            "href": "https://z-lib.example/book/AbCdEf1234/example-book.html",
        },
        {
            "id": 1000002,
            "hash": "d4e5f6",
            "title": "Another Example",
            "author": "",
            "year": 0,
            "language": "",
            "extension": "epub",
            "filesize": 0,
            "href": "javascript:alert(1)",
        },
        {"id": 1, "hash": "../x", "title": "Bad hash"},
        {"id": "abc", "hash": "ff", "title": "Bad id"},
        {"id": 2, "hash": "aa"},
    ],
}
LOGIN_OK = {"success": 1, "user": {"id": 42, "remix_userkey": "KEY1"}}
DOMAINS = ["https://walled.example", "https://z-lib.example"]


def _response(payload=None, *, status=200, redirect=False, text_only=False):
    response = MagicMock()
    response.status_code = status
    response.is_redirect = redirect
    if text_only:
        response.json.side_effect = ValueError("not json")
    else:
        response.json.return_value = payload
    return response


@pytest.fixture(autouse=True)
def _chrome_is_refused(monkeypatch):
    """Keep these tests off the network: the Chrome attempt meets the wall too."""
    refused = _response(status=513, text_only=True)
    monkeypatch.setattr(zlibrary_api, "send_as_chrome", lambda *a, **k: refused)


@pytest.fixture(autouse=True)
def _reset_client_state():
    ZLibraryClient._sessions.clear()
    ZLibraryClient._chrome_domains.clear()
    ZLibraryClient._last_good_domain = None
    yield
    ZLibraryClient._sessions.clear()
    ZLibraryClient._chrome_domains.clear()
    ZLibraryClient._last_good_domain = None


@pytest.fixture
def calls():
    """Record every eAPI request and answer it from a per-test router."""
    recorded: list[dict] = []
    routes: dict = {}

    def request(method, url, **kwargs):
        recorded.append({"method": method, "url": url, **kwargs})
        answer = routes["handler"](method, url, kwargs)
        if isinstance(answer, Exception):
            raise answer
        return answer

    with patch.object(_shared_session(), "request", side_effect=request):
        yield recorded, routes


def test_search_parses_books_and_skips_unusable_rows(calls):
    recorded, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(SEARCH_PAYLOAD)

    books = ZLibraryClient(["https://z-lib.example/"]).search(
        "Example Book", extensions=["epub", "mobi"], limit=10
    )

    assert [(b.id, b.hash) for b in books] == [("1000001", "a1b2c3"), ("1000002", "d4e5f6")]
    first, second = books
    assert first.title == "Example Book"
    assert first.author == "Jane Example"
    assert first.year == "2026"
    assert first.language == "en"
    assert first.extension == "epub"
    assert first.size_bytes == 5242880
    assert first.size == "5.00 MB"
    assert first.info_url == "https://z-lib.example/book/AbCdEf1234/example-book.html"
    assert (second.author, second.year, second.language, second.size_bytes) == (
        None,
        None,
        None,
        None,
    )
    assert second.info_url is None

    (call,) = recorded
    assert call["method"] == "POST"
    assert call["url"] == "https://z-lib.example/eapi/book/search"
    assert call["data"] == [
        ("message", "Example Book"),
        ("limit", "10"),
        ("extensions[]", "epub"),
        ("extensions[]", "mobi"),
    ]
    # Search is rejected without a client source header; it needs no account.
    assert call["headers"]["source"] == "android"
    assert "Cookie" not in call["headers"]
    assert call["allow_redirects"] is False


@pytest.mark.parametrize(
    "unusable",
    [
        _response(status=307, redirect=True, text_only=True),
        _response(status=517, text_only=True),
        _response(status=403, text_only=True),
        _response({"unexpected": True}),
        requests.exceptions.ConnectionError("refused"),
    ],
    ids=["diamwall-redirect", "diamwall-517", "html-challenge", "not-an-envelope", "unreachable"],
)
def test_unusable_domain_falls_through_and_the_next_is_remembered(calls, unusable):
    recorded, routes = calls
    routes["handler"] = lambda method, url, kwargs: (
        unusable if url.startswith("https://walled.example") else _response(SEARCH_PAYLOAD)
    )

    client = ZLibraryClient(DOMAINS)
    assert client.search("example")
    assert client.search("example")

    hosts = [call["url"].split("/eapi")[0] for call in recorded]
    assert hosts == ["https://walled.example", "https://z-lib.example", "https://z-lib.example"]


@pytest.mark.parametrize(("status", "redirect"), [(307, True), (513, False), (517, False)])
def test_walled_domain_is_asked_as_chrome_then_directly_so(calls, monkeypatch, status, redirect):
    recorded, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(
        status=status, redirect=redirect, text_only=True
    )
    as_chrome = []

    def chrome(method, url, **kwargs):
        as_chrome.append({"method": method, "url": url, **kwargs})
        return _response(SEARCH_PAYLOAD)

    monkeypatch.setattr(zlibrary_api, "send_as_chrome", chrome)
    for _ in range(2):
        assert ZLibraryClient(DOMAINS).search("example")

    assert len(recorded) == 1 and len(as_chrome) == 2
    for name in ("method", "url", "data", "headers", "timeout"):
        assert as_chrome[0][name] == recorded[0][name]


def test_domain_that_stops_answering_chrome_starts_over_with_a_plain_request(calls, monkeypatch):
    recorded, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(SEARCH_PAYLOAD)
    ZLibraryClient._chrome_domains.add(DOMAINS[1])

    client = ZLibraryClient(DOMAINS[1:])
    with pytest.raises(ZLibraryError, match="blocked"):
        client.search("example")
    assert recorded == []
    assert client.search("example")


def test_unreachable_domain_is_not_asked_again_as_chrome(calls, monkeypatch):
    _, routes = calls
    routes["handler"] = lambda method, url, kwargs: requests.exceptions.ConnectionError("refused")
    chrome = MagicMock()
    monkeypatch.setattr(zlibrary_api, "send_as_chrome", chrome)

    with pytest.raises(ZLibraryError, match="ConnectionError"):
        ZLibraryClient(DOMAINS).search("example")
    chrome.assert_not_called()


def test_every_domain_failing_names_each_problem(calls):
    _, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(
        status=307, redirect=True, text_only=True
    )

    with pytest.raises(ZLibraryError, match=r"walled\.example: blocked.*z-lib\.example: blocked"):
        ZLibraryClient(DOMAINS).search("example")


def test_search_error_envelope_raises(calls):
    _, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(
        {"success": 0, "error": "Access denied"}, status=400
    )

    with pytest.raises(ZLibraryError, match="Access denied"):
        ZLibraryClient(DOMAINS).search("example")


def test_login_session_is_sent_as_cookies_and_reused(calls):
    recorded, routes = calls

    def handler(method, url, kwargs):
        if url.endswith("/eapi/user/login"):
            return _response(LOGIN_OK)
        return _response({"success": 1, "file": {"downloadLink": "https://cdn.example/f.epub"}})

    routes["handler"] = handler
    client = ZLibraryClient(["https://z-lib.example"], email="me@example.com", password="pw")

    assert client.file_link("1000001", "a1b2c3") == "https://cdn.example/f.epub"
    assert client.file_link("1000001", "a1b2c3") == "https://cdn.example/f.epub"

    login, *file_calls = recorded
    assert login["data"] == [("email", "me@example.com"), ("password", "pw")]
    assert len(file_calls) == 2
    for call in file_calls:
        assert call["url"] == "https://z-lib.example/eapi/book/1000001/a1b2c3/file"
        assert call["headers"]["Cookie"] == "remix_userid=42; remix_userkey=KEY1"


def test_changed_password_logs_in_again(calls):
    recorded, routes = calls
    routes["handler"] = lambda method, url, kwargs: (
        _response(LOGIN_OK)
        if url.endswith("/login")
        else _response({"success": 1, "user": {"name": "me"}})
    )

    ZLibraryClient(DOMAINS[1:], email="me@example.com", password="old").profile()
    ZLibraryClient(DOMAINS[1:], email="me@example.com", password="new").profile()

    logins = [call["data"] for call in recorded if call["url"].endswith("/login")]
    assert logins == [
        [("email", "me@example.com"), ("password", "old")],
        [("email", "me@example.com"), ("password", "new")],
    ]


def test_expired_session_logs_in_once_more(calls):
    recorded, routes = calls
    keys = iter(["OLD", "NEW"])

    def handler(method, url, kwargs):
        if url.endswith("/login"):
            return _response({"success": 1, "user": {"id": 42, "remix_userkey": next(keys)}})
        if "remix_userkey=OLD" in kwargs["headers"]["Cookie"]:
            return _response({"success": 0, "error": "Please login"}, status=403)
        return _response({"success": 1, "user": {"name": "me"}})

    routes["handler"] = handler
    client = ZLibraryClient(DOMAINS[1:], email="me@example.com", password="pw")
    client.login()

    assert client.profile().name == "me"
    assert [call["url"].rsplit("/", 1)[-1] for call in recorded] == [
        "login",
        "profile",
        "login",
        "profile",
    ]


def test_saved_session_is_used_without_logging_in(calls):
    recorded, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(
        {"success": 1, "user": {"name": "me", "downloads_today": 3, "downloads_limit": 10}}
    )

    profile = ZLibraryClient(DOMAINS[1:], session_user_id="7", session_key="SAVED").profile()

    assert (profile.name, profile.downloads_today, profile.downloads_limit) == ("me", 3, 10)
    assert not profile.limit_reached
    (call,) = recorded
    assert call["headers"]["Cookie"] == "remix_userid=7; remix_userkey=SAVED"


def test_rejected_saved_session_asks_for_a_fresh_one(calls):
    _, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(
        {"success": 0, "error": "Invalid credentials"}, status=400
    )

    with pytest.raises(ZLibraryAuthError, match="saved session"):
        ZLibraryClient(DOMAINS[1:], session_user_id="7", session_key="OLD").profile()


def test_login_rejection_keeps_the_server_message(calls):
    _, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(
        {"success": 0, "error": "Incorrect email or password"}, status=400
    )

    with pytest.raises(ZLibraryAuthError, match="Incorrect email or password"):
        ZLibraryClient(DOMAINS[1:], email="me@example.com", password="bad").login()


def test_download_without_an_account_is_refused_before_any_request(calls):
    recorded, _ = calls
    with pytest.raises(ZLibraryAuthError):
        ZLibraryClient(DOMAINS).file_link("1", "ab")
    assert recorded == []


@pytest.mark.parametrize(("book_id", "book_hash"), [("1/../2", "ab"), ("1", "a/b"), ("", "ab")])
def test_invalid_book_reference_never_reaches_a_url(calls, book_id, book_hash):
    recorded, _ = calls
    client = ZLibraryClient(DOMAINS, session_user_id="7", session_key="K")
    with pytest.raises(ZLibraryError, match="Invalid"):
        client.file_link(book_id, book_hash)
    assert recorded == []


def test_refused_download_at_the_daily_limit_says_so(calls):
    _, routes = calls

    def handler(method, url, kwargs):
        if url.endswith("/file"):
            return _response({"success": 0, "error": "Some error occurred"}, status=400)
        return _response({"success": 1, "user": {"downloads_today": 10, "downloads_limit": 10}})

    routes["handler"] = handler
    client = ZLibraryClient(DOMAINS[1:], session_user_id="7", session_key="K")

    with pytest.raises(ZLibraryLimitError, match=r"daily download limit reached \(10 of 10"):
        client.file_link("1", "ab")


def test_refused_download_under_the_limit_keeps_the_server_message(calls):
    _, routes = calls

    def handler(method, url, kwargs):
        if url.endswith("/file"):
            return _response({"success": 0, "error": "File is unavailable"}, status=400)
        return _response({"success": 1, "user": {"downloads_today": 1, "downloads_limit": 10}})

    routes["handler"] = handler
    client = ZLibraryClient(DOMAINS[1:], session_user_id="7", session_key="K")

    with pytest.raises(ZLibraryError, match="File is unavailable") as excinfo:
        client.file_link("1", "ab")
    assert not isinstance(excinfo.value, ZLibraryLimitError)


@pytest.mark.parametrize(
    "file_payload",
    [{"success": 1, "file": {}}, {"success": 1, "file": {"downloadLink": "file:///etc/passwd"}}],
)
def test_missing_or_non_http_download_link_is_an_error(calls, file_payload):
    _, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(file_payload)
    client = ZLibraryClient(DOMAINS[1:], session_user_id="7", session_key="K")

    with pytest.raises(ZLibraryError, match="did not return a download link"):
        client.file_link("1", "ab")


def test_malformed_href_and_digit_lookalikes_do_not_break_parsing(calls):
    """``isdigit()`` accepts "²" and ``urlsplit`` rejects an open IPv6 bracket."""
    _, routes = calls
    row = {"id": 1, "hash": "ab", "title": "Example Book", "year": "²", "href": "http://[bad"}
    routes["handler"] = lambda method, url, kwargs: _response({"success": 1, "books": [row]})

    (book,) = ZLibraryClient(DOMAINS[1:]).search("example")

    assert (book.year, book.info_url) == (None, None)


def test_malformed_download_link_is_an_error(calls):
    _, routes = calls
    routes["handler"] = lambda method, url, kwargs: _response(
        {"success": 1, "file": {"downloadLink": "http://[bad"}}
    )
    client = ZLibraryClient(DOMAINS[1:], session_user_id="7", session_key="K")

    with pytest.raises(ZLibraryError, match="did not return a download link"):
        client.file_link("1", "ab")


@pytest.mark.parametrize(
    ("score", "rating"),
    [("5.0", 5.0), ("3.5", 3.5), ("0", None), (None, None), ("nan", None), ("9", None)],
)
def test_rating_is_out_of_five_or_unknown(score, rating):
    assert zlibrary_api._rating_or_none(score) == rating


@pytest.mark.parametrize(
    ("name", "code"),
    [("French", "fr"), ("Brazilian", "pt"), ("Simplified chinese", "zh"), ("", None), (None, None)],
)
def test_language_names_become_codes(name, code):
    assert zlibrary_api._language_or_none(name) == code
