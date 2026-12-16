"""A page the browser could not load is a failure, not a bypassed page.

Chrome shows a page of its own when a load fails. Its text matches no challenge, so the
bypasser used to return it as the site's HTML and the caller parsed it as an empty result.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import shelfmark.bypass.internal_bypasser as b
from shelfmark.bypass import PageLoadError

URL = "https://example.com/search?q=dune"
ERROR_URL = "chrome-error://chromewebdata/"
HTML = "<html><body>The real page</body></html>"
BODY = "A page with enough text on it to look like the real content of a site."


def _browser(monkeypatch, urls, *, code="ERR_PROXY_CONNECTION_FAILED", bypassed=True):
    """A driver whose page reports ``urls`` in turn, the last one repeating."""
    addresses = list(urls)

    async def _current_url():
        return addresses.pop(0) if len(addresses) > 1 else addresses[0]

    page = SimpleNamespace(
        wait=AsyncMock(),
        get_title=AsyncMock(return_value="example.com"),
        get_current_url=_current_url,
        evaluate=AsyncMock(return_value=code),
    )
    cookies = AsyncMock()
    monkeypatch.setattr(b, "_bypass", AsyncMock(return_value=bypassed))
    monkeypatch.setattr(b, "_read_page_source", AsyncMock(return_value=HTML))
    monkeypatch.setattr(b, "_extract_cookies_from_cdp", cookies)
    return SimpleNamespace(get=AsyncMock(return_value=page)), cookies


@pytest.mark.parametrize("code", ["ERR_PROXY_CONNECTION_FAILED", "HTTP ERROR 500"])
def test_an_error_page_is_reported_with_chromes_code(monkeypatch, code):
    """No solving is tried on it, and nothing it left behind is stored as clearance."""
    driver, cookies = _browser(monkeypatch, [ERROR_URL], code=code)

    with pytest.raises(PageLoadError, match=f"could not load example.com: {code}"):
        asyncio.run(b._get(URL, driver))

    b._bypass.assert_not_awaited()
    cookies.assert_not_awaited()


@pytest.mark.parametrize("bypassed", [True, False])
def test_a_page_that_fails_after_the_challenge_is_reported_too(monkeypatch, bypassed):
    """The first two reads, before solving, see the site; the navigation after it fails."""
    driver, cookies = _browser(monkeypatch, [URL, URL, ERROR_URL], bypassed=bypassed)

    with pytest.raises(PageLoadError, match="ERR_PROXY_CONNECTION_FAILED"):
        asyncio.run(b._get(URL, driver))

    b._bypass.assert_awaited_once()
    cookies.assert_not_awaited()


def test_a_loaded_page_is_returned_with_its_cookies(monkeypatch):
    """A page of the site's own is never asked for an error code."""
    driver, cookies = _browser(monkeypatch, [URL])

    assert asyncio.run(b._get(URL, driver)) == HTML
    cookies.assert_awaited_once()
    driver.get.return_value.evaluate.assert_not_awaited()


def test_an_unreadable_error_code_still_fails(monkeypatch):
    """The address alone decides; the code only explains."""
    driver, _ = _browser(monkeypatch, [ERROR_URL])
    driver.get.return_value.evaluate.side_effect = b.ProtocolException("gone")

    with pytest.raises(PageLoadError, match="unknown error"):
        asyncio.run(b._get(URL, driver))


def test_only_chromes_own_address_marks_an_error_page():
    """A site that shows an ``ERR_`` code in its text is still a loaded page."""
    text = f"This site can't be reached. ERR_PROXY_CONNECTION_FAILED. {BODY}"

    assert b._is_bypassed_content("example.com", text, URL) is True
    assert b._is_bypassed_content("example.com", text, ERROR_URL) is False


def _run(monkeypatch, outcomes, *, retry=10, seconds_per_load=1.0):
    """Run the retry loop over scripted ``_get`` outcomes; return result, loads, browsers."""
    clock = {"now": 0.0}
    loads, browsers = [], []

    async def _create():
        browsers.append(object())
        return browsers[-1]

    async def _get(_url, driver, _cancel=None):
        loads.append(driver)
        clock["now"] += seconds_per_load
        outcome = outcomes[min(len(loads), len(outcomes)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(b.time, "monotonic", lambda: clock["now"])
    monkeypatch.delenv(b._BYPASS_CHILD_ENV, raising=False)
    monkeypatch.setattr(b, "_create_cdp_browser", _create)
    monkeypatch.setattr(b, "_get", _get)
    monkeypatch.setattr(b, "_close_cdp_driver", AsyncMock())
    worker = SimpleNamespace(run=lambda coro, timeout=None: asyncio.run(coro))
    monkeypatch.setattr(b, "_CDP_WORKER", worker)
    try:
        result = b._run_bypass_in_current_process(URL, retry)
    except PageLoadError as e:
        result = e
    return result, len(loads), len(browsers)


def test_a_failed_load_is_tried_once_more_in_the_same_browser(monkeypatch):
    """One dropped connection does not cost a browser restart or the whole bypass."""
    assert _run(monkeypatch, [PageLoadError("dropped"), HTML]) == (HTML, 2, 1)


def test_a_second_failed_load_ends_the_bypass(monkeypatch):
    """A dead proxy is not worth the ten attempts a stubborn challenge gets."""
    result, loads, browsers = _run(monkeypatch, [PageLoadError("first"), PageLoadError("second")])

    assert str(result) == "second"
    assert (loads, browsers) == (2, 1)


@pytest.mark.parametrize(("retry", "seconds"), [(1, 1.0), (10, 400.0)])
def test_a_failed_load_is_not_retried_without_an_attempt_or_time_left(monkeypatch, retry, seconds):
    """The reason is raised then too, where running out used to return an empty page."""
    result, loads, _ = _run(
        monkeypatch, [PageLoadError("slow")], retry=retry, seconds_per_load=seconds
    )

    assert isinstance(result, PageLoadError)
    assert loads == 1


def test_the_helper_process_passes_the_failure_on(monkeypatch):
    """In Docker the browser runs in a helper, and the error crosses as a name and a text."""
    answer = {"ok": False, "error_type": "PageLoadError", "error": "could not load example.com"}
    monkeypatch.setattr(b, "_BYPASS_HELPER", SimpleNamespace(run=lambda *_args: answer))

    with pytest.raises(PageLoadError, match=r"^could not load example\.com$"):
        b._get_via_subprocess(URL, retry=10)


def test_a_mirror_that_does_not_load_gives_way_to_the_next(monkeypatch):
    """The error page counted as a result, so the next mirror was never tried."""
    mirrors = iter(["https://down.example/x", "https://up.example/x"])
    asked = []

    def _get(url, cancel_flag=None):
        asked.append(url)
        if "down" in url:
            raise PageLoadError("The browser could not load down.example: ERR_CONNECTION_REFUSED")
        return HTML

    monkeypatch.setattr(b.network, "host_cooldown_remaining", lambda _: 0)
    monkeypatch.setattr(b, "_try_with_cached_cookies", lambda *_: None)
    monkeypatch.setattr(b, "get", _get)
    selector = SimpleNamespace(
        rewrite=lambda _url: next(mirrors),
        next_mirror_or_rotate_dns=lambda: ("https://up.example", "mirror"),
    )

    assert b.get_bypassed_page(URL, selector) == HTML
    assert asked == ["https://down.example/x", "https://up.example/x"]


def test_the_user_is_told_the_page_did_not_load(monkeypatch):
    """Not that the bypasser failed, nor that a challenge was left unsolved."""
    import shelfmark.download.http as http

    reason = "The browser could not load example.com: ERR_PROXY_CONNECTION_FAILED"

    def _fail(*_args, **_kwargs):
        raise PageLoadError(reason)

    monkeypatch.setattr(http, "_is_cf_bypass_enabled", lambda: True)
    monkeypatch.setattr(http, "_bypass_grace_seconds", lambda: 450)
    monkeypatch.setattr(http, "get_bypassed_page", _fail)
    selector = SimpleNamespace(rewrite=lambda url: url, last_failure=None)
    statuses = []

    html = http.html_get_page(
        URL,
        retry=1,
        selector=selector,
        status_callback=lambda stage, detail: statuses.append((stage, detail)),
        use_bypasser=True,
        success_delay=0,
    )

    assert html == ""
    assert selector.last_failure == reason
    assert ("error", reason) in statuses
