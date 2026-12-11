"""Tests for Anna's Archive account-key session cookie authentication."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
import requests

import shelfmark.bypass.cookie_store as cs
import shelfmark.download.aa_session as aa_session
import shelfmark.download.http as http
from shelfmark.download.network import get_session as _shared_session

AA_ORIGIN = "https://annas-archive.gl"
SEARCH_URL = f"{AA_ORIGIN}/search?q=dune"


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        text: str = "",
        url: str = SEARCH_URL,
        raw_set_cookies: list[str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        self.cookies = cookies or {}
        self.text = text
        self.url = url
        self.raw = (
            SimpleNamespace(
                headers=SimpleNamespace(
                    getlist=lambda name: raw_set_cookies if name.lower() == "set-cookie" else []
                )
            )
            if raw_set_cookies is not None
            else None
        )

    @property
    def is_redirect(self) -> bool:
        return self.status_code in (301, 302, 303, 307, 308) and "Location" in self.headers

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            error = requests.exceptions.HTTPError(f"{self.status_code} Error")
            error.response = self
            raise error

    def iter_content(self, chunk_size: int = 8192):
        del chunk_size
        yield self.text.encode("utf-8")

    def close(self) -> None:
        return None


class _DummySelector:
    def __init__(self, base: str = AA_ORIGIN) -> None:
        self.current_base = base
        self.attempts_this_dns = 0
        self.last_failure: str | None = None

    def rewrite(self, url: str) -> str:
        return url

    def next_mirror_or_rotate_dns(
        self, allow_dns: bool = True, *, fatal: bool = False, reason: str = ""
    ):
        del allow_dns, fatal, reason
        return None, "exhausted"


@pytest.fixture(autouse=True)
def _clean_aa_session_state(monkeypatch):
    monkeypatch.setattr(aa_session, "_sessions", {})
    monkeypatch.setattr(aa_session, "_inflight", {})
    monkeypatch.setattr(cs, "_cf_cookies", {})
    monkeypatch.setattr(cs, "_cf_user_agents", {})
    monkeypatch.setattr(cs, "_get_full_cookie_domains", set)
    monkeypatch.setattr(aa_session.network, "get_aa_base_url", lambda: AA_ORIGIN)
    monkeypatch.setattr(aa_session.network, "get_available_aa_urls", lambda: [AA_ORIGIN])
    monkeypatch.setattr(aa_session.network, "ensure_public_destination", lambda _url: None)
    monkeypatch.setattr(
        http.network, "should_rotate_dns_for_url", lambda url: "annas-archive" in url
    )
    monkeypatch.setattr(http.network, "is_aa_auto_mode", lambda: True)
    monkeypatch.setattr(http.time, "sleep", lambda _seconds: None)


def _set_donator_key(monkeypatch, value: str | None) -> None:
    orig_get = aa_session.app_config.get

    def fake_get(key: str, default=None):
        if key == "AA_DONATOR_KEY":
            return value
        return orig_get(key, default)

    monkeypatch.setattr(aa_session.app_config, "get", fake_get)


def test_login_exchanges_key_and_caches_aa_cookie(monkeypatch):
    _set_donator_key(monkeypatch, "my-secret-aa-key")
    post_calls: list[dict] = []
    get_cookies: list[dict[str, str]] = []

    def fake_post(url, **kwargs):
        post_calls.append({"url": url, **kwargs})
        return _FakeResponse(
            302,
            headers={"Location": "/account/"},
            cookies={"aa_account_id2": "sess-token-123", "other_cookie": "ignored"},
            url=url,
        )

    def fake_get(url, **kwargs):
        get_cookies.append(dict(kwargs.get("cookies") or {}))
        return _FakeResponse(200, text="<html>search results</html>", url=url)

    session = _shared_session()
    monkeypatch.setattr(session, "post", fake_post)
    monkeypatch.setattr(session, "get", fake_get)

    first = http.html_get_page(SEARCH_URL, retry=1, selector=_DummySelector(), success_delay=0)
    second = http.html_get_page(SEARCH_URL, retry=1, selector=_DummySelector(), success_delay=0)

    assert first == "<html>search results</html>"
    assert second == "<html>search results</html>"
    assert len(post_calls) == 1
    assert post_calls[0]["url"] == f"{AA_ORIGIN}/account/"
    assert post_calls[0]["data"] == {"key": "my-secret-aa-key"}
    assert post_calls[0]["allow_redirects"] is False
    assert get_cookies == [
        {"aa_account_id2": "sess-token-123"},
        {"aa_account_id2": "sess-token-123"},
    ]


def test_extracts_aa_cookie_from_raw_set_cookie_header(monkeypatch):
    _set_donator_key(monkeypatch, "secret-key")
    session = _shared_session()
    monkeypatch.setattr(
        session,
        "post",
        lambda url, **_kwargs: _FakeResponse(
            302,
            headers={"Location": "/account/"},
            cookies={},
            raw_set_cookies=[
                "aa_account_id2=from-header-val; Path=/; HttpOnly; Secure",
                "session=not-aa; Path=/",
            ],
            url=url,
        ),
    )

    cookies = aa_session.get_aa_session_cookies(SEARCH_URL)
    assert cookies == {"aa_account_id2": "from-header-val"}


def test_skips_non_aa_and_non_https_origins(monkeypatch):
    _set_donator_key(monkeypatch, "secret-key")
    called = False

    def fail_post(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("POST /account/ must not run for non-AA or HTTP URLs")

    monkeypatch.setattr(_shared_session(), "post", fail_post)

    assert aa_session.get_aa_session_cookies("http://annas-archive.gl/search?q=dune") == {}
    assert aa_session.get_aa_session_cookies("https://libgen.li/index.php?req=dune") == {}
    assert aa_session.get_aa_session_cookies("https://evil.example/search?q=dune") == {}
    assert called is False


def test_changing_key_uses_new_cache_entry(monkeypatch):
    keys = {"current": "key-one"}
    orig_get = aa_session.app_config.get
    monkeypatch.setattr(
        aa_session.app_config,
        "get",
        lambda k, default=None: keys["current"] if k == "AA_DONATOR_KEY" else orig_get(k, default),
    )

    def fake_post(url, **kwargs):
        posted_key = kwargs["data"]["key"]
        return _FakeResponse(200, cookies={"aa_account_id2": f"cookie-for-{posted_key}"}, url=url)

    monkeypatch.setattr(_shared_session(), "post", fake_post)

    assert aa_session.get_aa_session_cookies(SEARCH_URL) == {"aa_account_id2": "cookie-for-key-one"}
    keys["current"] = "key-two"
    assert aa_session.get_aa_session_cookies(SEARCH_URL) == {"aa_account_id2": "cookie-for-key-two"}


def test_stale_cookie_check_redirect_refreshes_once_without_bypasser(monkeypatch):
    _set_donator_key(monkeypatch, "secret-key")
    monkeypatch.setattr(http, "_is_cf_bypass_enabled", lambda: True)
    bypasser_called = False

    def fail_bypasser(*_args, **_kwargs):
        nonlocal bypasser_called
        bypasser_called = True
        return "<html>bypassed</html>"

    monkeypatch.setattr(http, "get_bypassed_page", fail_bypasser)

    login_count = 0

    def fake_post(url, **_kwargs):
        nonlocal login_count
        login_count += 1
        return _FakeResponse(
            302,
            headers={"Location": "/account/"},
            cookies={"aa_account_id2": f"token-{login_count}"},
            url=url,
        )

    def fake_get(url, **kwargs):
        sent = dict(kwargs.get("cookies") or {})
        if sent.get("aa_account_id2") == "token-1":
            return _FakeResponse(302, headers={"Location": "/search?q=dune&check=1"}, url=url)
        assert sent.get("aa_account_id2") == "token-2"
        return _FakeResponse(200, text="<html>fresh results</html>", url=url)

    session = _shared_session()
    monkeypatch.setattr(session, "post", fake_post)
    monkeypatch.setattr(session, "get", fake_get)

    html = http.html_get_page(SEARCH_URL, retry=1, selector=_DummySelector(), success_delay=0)

    assert html == "<html>fresh results</html>"
    assert login_count == 2
    assert bypasser_called is False


def test_stale_cookie_403_refreshes_once_even_with_retry_1(monkeypatch):
    _set_donator_key(monkeypatch, "secret-key")
    monkeypatch.setattr(http, "_is_cf_bypass_enabled", lambda: False)

    login_count = 0

    def fake_post(url, **_kwargs):
        nonlocal login_count
        login_count += 1
        return _FakeResponse(200, cookies={"aa_account_id2": f"token-{login_count}"}, url=url)

    def fake_get(url, **kwargs):
        sent = dict(kwargs.get("cookies") or {})
        if sent.get("aa_account_id2") == "token-1":
            return _FakeResponse(403, headers={"Server": "ddos-guard"}, url=url)
        return _FakeResponse(200, text="<html>ok after 403 refresh</html>", url=url)

    session = _shared_session()
    monkeypatch.setattr(session, "post", fake_post)
    monkeypatch.setattr(session, "get", fake_get)

    html = http.html_get_page(SEARCH_URL, retry=1, selector=_DummySelector(), success_delay=0)

    assert html == "<html>ok after 403 refresh</html>"
    assert login_count == 2


def test_rejected_key_is_negatively_cached_briefly(monkeypatch):
    _set_donator_key(monkeypatch, "wrong-key")
    post_count = 0

    def fake_post(url, **_kwargs):
        nonlocal post_count
        post_count += 1
        return _FakeResponse(200, text="<html>Login form</html>", cookies={}, url=url)

    monkeypatch.setattr(_shared_session(), "post", fake_post)

    assert aa_session.get_aa_session_cookies(SEARCH_URL) == {}
    assert aa_session.get_aa_session_cookies(SEARCH_URL) == {}
    assert post_count == 1


def test_challenge_on_login_post_is_not_negatively_cached(monkeypatch):
    _set_donator_key(monkeypatch, "secret-key")
    post_count = 0

    def fake_post(url, **_kwargs):
        nonlocal post_count
        post_count += 1
        if post_count == 1:
            return _FakeResponse(403, headers={"Server": "ddos-guard"}, cookies={}, url=url)
        return _FakeResponse(200, cookies={"aa_account_id2": "recovered"}, url=url)

    monkeypatch.setattr(_shared_session(), "post", fake_post)

    assert aa_session.get_aa_session_cookies(SEARCH_URL) == {}
    assert aa_session.get_aa_session_cookies(SEARCH_URL) == {"aa_account_id2": "recovered"}
    assert post_count == 2


def test_concurrent_requests_share_single_login(monkeypatch):
    _set_donator_key(monkeypatch, "secret-key")
    started = threading.Event()
    release = threading.Event()
    post_count = 0
    post_lock = threading.Lock()

    def fake_post(url, **_kwargs):
        nonlocal post_count
        with post_lock:
            post_count += 1
        started.set()
        release.wait(timeout=5)
        return _FakeResponse(200, cookies={"aa_account_id2": "shared-cookie"}, url=url)

    monkeypatch.setattr(_shared_session(), "post", fake_post)

    results: list[dict[str, str]] = []

    def worker():
        results.append(aa_session.get_aa_session_cookies(SEARCH_URL))

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    assert started.wait(timeout=5)
    t2.start()
    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert post_count == 1
    assert results == [{"aa_account_id2": "shared-cookie"}, {"aa_account_id2": "shared-cookie"}]


def test_domain_scoped_cookie_jar_restricts_aa_cookies_to_origin_host():
    jar = aa_session.build_domain_scoped_cookies(
        SEARCH_URL,
        {"aa_account_id2": "secret-session", "cf_clearance": "cf-val"},
    )
    aa_cookie = next(c for c in jar if c.name == "aa_account_id2")
    assert aa_cookie.domain == "annas-archive.gl"
    assert aa_cookie.secure is True
    assert aa_cookie.value == "secret-session"
