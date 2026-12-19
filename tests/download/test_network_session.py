"""NetworkSession applies the Settings → Network proxy and TLS rules to every request."""

import contextlib
import urllib.request

import pytest

from shelfmark.download import network

_PROXY = "http://proxy.example.com:8118"


@pytest.fixture
def settings(monkeypatch):
    """Network settings the session reads, editable by each test."""
    values = {"PROXY_MODE": "http", "HTTP_PROXY": _PROXY, "NO_PROXY": ""}

    def fake_get(key, default=""):
        return values.get(key, default)

    monkeypatch.setattr(network.app_config, "get", fake_get)
    return values


def test_a_remote_host_goes_through_the_proxy(settings, sent_requests):
    """A public URL gets the configured proxy."""
    network.NetworkSession().get("https://api.hardcover.app/v1/graphql")

    assert sent_requests.last()["proxies"] == {"http": _PROXY, "https": _PROXY}


def _proxy_after_requests_merges_the_environment(url, proxies):
    """The proxy requests would actually use for ``url``, environment variables included."""
    import requests
    from requests.utils import select_proxy

    merged = requests.Session().merge_environment_settings(url, dict(proxies), None, None, None)
    return select_proxy(url, merged["proxies"])


@pytest.mark.parametrize("environment_proxy", [None, "http://env-proxy.example.com:3128"])
def test_a_lan_host_goes_direct(settings, sent_requests, monkeypatch, environment_proxy):
    """A local URL goes direct, even with a proxy in the container's environment."""
    url = "http://prowlarr:9696/api/v1/system/status"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    if environment_proxy:
        monkeypatch.setenv("HTTP_PROXY", environment_proxy)
        monkeypatch.setenv("ALL_PROXY", environment_proxy)

    network.NetworkSession().get(url)

    assert (
        _proxy_after_requests_merges_the_environment(url, sent_requests.last()["proxies"]) is None
    )


def test_an_environment_proxy_still_applies_when_settings_have_none(
    settings, sent_requests, monkeypatch
):
    """With no proxy in Settings, a public host keeps the proxy from the environment."""
    url = "https://api.hardcover.app/v1/graphql"
    settings["PROXY_MODE"] = "none"
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy.example.com:3128")

    network.NetworkSession().get(url)

    proxy = _proxy_after_requests_merges_the_environment(url, sent_requests.last()["proxies"])
    assert proxy == "http://env-proxy.example.com:3128"


@pytest.mark.parametrize(
    ("mode", "url", "verify"),
    [
        ("enabled", "https://192.168.1.10", True),
        ("enabled", "https://api.hardcover.app", True),
        ("disabled", "https://192.168.1.10", False),
        ("disabled", "https://api.hardcover.app", False),
        ("disabled_local", "https://192.168.1.10", False),
        ("disabled_local", "https://api.hardcover.app", True),
        ("disabled_local", "https://[fd12:3456::7]", False),
        ("disabled_local", "https://[2606:4700::1]", True),
    ],
)
def test_verify_follows_certificate_validation(settings, sent_requests, mode, url, verify):
    """``verify`` comes from Certificate Validation for each request's own URL."""
    settings["CERTIFICATE_VALIDATION"] = mode

    network.NetworkSession().get(url)

    assert sent_requests.last()["verify"] is verify


def test_explicit_arguments_from_the_caller_win(settings, sent_requests):
    """A caller that passes ``proxies`` or ``verify`` keeps them."""
    network.NetworkSession().get(
        "https://api.hardcover.app", proxies={"https": "http://other:3128"}, verify=False
    )

    assert sent_requests.last()["proxies"] == {"https": "http://other:3128"}
    assert sent_requests.last()["verify"] is False


def test_a_settings_change_applies_to_the_next_request(settings, sent_requests):
    """The rules are read per request, so nothing needs a restart."""
    session = network.NetworkSession()
    session.get("https://api.hardcover.app")
    settings["PROXY_MODE"] = "none"
    session.get("https://api.hardcover.app")

    assert [call["proxies"] for call in sent_requests.calls] == [
        {"http": _PROXY, "https": _PROXY},
        {},
    ]  # an empty mapping: nothing in Settings, and the host is not one that bypasses


def _offer_cookie(session):
    """Hand ``session`` a response that sets a cookie, the way requests does after a reply."""
    import requests

    request = requests.Request("GET", "https://api.hardcover.app/").prepare()
    requests.cookies.extract_cookies_to_jar(session.cookies, request, _RawWithCookie())


def test_the_shared_session_is_one_instance_that_keeps_no_cookies(settings):
    """get_session() reuses one session, and it never stores a cookie from a response."""
    shared = network.get_session()
    own = network.NetworkSession()

    _offer_cookie(shared)
    _offer_cookie(own)

    assert network.get_session() is shared
    assert len(shared.cookies) == 0
    assert len(own.cookies) == 1  # the same reply does set a cookie on a session of its own


class _RawWithCookie:
    """Just enough of urllib3's response for requests to read a Set-Cookie header."""

    class _Headers:
        def get_all(self, name, default=None):
            """Return the Set-Cookie value, like urllib3's header map."""
            return ["tracker=1; Path=/"] if name.lower() == "set-cookie" else default

    _original_response = None

    def __init__(self):
        self._original_response = self
        self.msg = self._Headers()


@contextlib.contextmanager
def _inside_a_request(*, explicit_verify=False):
    """Run a block as the hops of a ``request()`` that was given no proxies of its own.

    ``send()`` called outside ``request()`` keeps the ``verify`` its caller passed, so a test
    standing in for a redirect hop has to say a request is in flight.
    """
    token = network._redirect_state.set((False, explicit_verify))
    try:
        yield
    finally:
        network._redirect_state.reset(token)


def _redirect_hop(url):
    """A prepared request for a redirect hop to ``url``, as requests builds it."""
    import requests

    return requests.Request("GET", url).prepare()


def test_a_redirect_from_the_lan_to_the_internet_goes_through_the_proxy(settings):
    """A local link that redirects to a public host gets the proxy for that hop."""
    session = network.NetworkSession()

    hop = session.rebuild_proxies(
        _redirect_hop("https://indexer.example.com/getnzb/1"),
        {"http": None, "https": None, "all": None},
    )

    assert hop == {"http": _PROXY, "https": _PROXY}


def test_a_redirect_from_the_internet_to_the_lan_goes_direct(settings):
    """A public link that redirects to a local host goes direct for that hop."""
    hop_request = _redirect_hop("http://192.168.1.20:8080/file")
    hop_request.headers["Proxy-Authorization"] = "Basic x"

    hop = network.NetworkSession().rebuild_proxies(hop_request, {"http": _PROXY, "https": _PROXY})

    assert hop == {}
    assert "Proxy-Authorization" not in hop_request.headers


def test_a_redirect_with_no_proxy_in_settings_keeps_the_environment_behaviour(
    settings, monkeypatch
):
    """With nothing in Settings, a hop still picks up a proxy from the environment."""
    settings["PROXY_MODE"] = "none"
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy.example.com:3128")

    hop = network.NetworkSession().rebuild_proxies(_redirect_hop("https://example.org/"), {})

    assert hop.get("https") == "http://env-proxy.example.com:3128"


def test_explicit_proxies_are_kept_across_redirects(settings, monkeypatch):
    """Proxies a caller passed are not replaced on a redirect hop."""
    session = network.NetworkSession()
    hops = []

    def record_hop(prepared_request, proxies):
        hops.append(network.NetworkSession.rebuild_proxies(session, prepared_request, proxies))
        return hops[-1]

    import requests

    def fake_send(self, request, **kwargs):
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response.request = request
        # One redirect hop to a public host, decided while the request is in flight.
        record_hop(_redirect_hop("https://indexer.example.com/getnzb/1"), kwargs["proxies"])
        return response

    monkeypatch.setattr(requests.Session, "send", fake_send)

    session.get("http://192.168.1.20/", proxies={"https": "http://chosen:1"})
    session.get("http://192.168.1.20/")

    assert hops[0].get("https") == "http://chosen:1"
    assert hops[1] == {"http": _PROXY, "https": _PROXY}


@pytest.fixture
def sent_hops(monkeypatch):
    """Record the ``verify`` each hop reaches the transport with."""
    import requests

    # requests swaps verify=True for a bundle named in these, so keep the host's out.
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)
    hops = []

    def fake_send(self, request, **kwargs):
        hops.append((request.url, kwargs.get("verify")))
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(requests.Session, "send", fake_send)
    return hops


def test_verify_is_chosen_again_for_a_redirect_hop(settings, sent_hops):
    """Under disabled_local, a hop from a local link to a public host is verified."""
    settings["CERTIFICATE_VALIDATION"] = "disabled_local"
    session = network.NetworkSession()

    with _inside_a_request():
        session.send(_redirect_hop("https://auth.example.com/jwks"), verify=False)
        session.send(_redirect_hop("https://192.168.1.20/jwks"), verify=True)

    assert sent_hops == [
        ("https://auth.example.com/jwks", True),
        ("https://192.168.1.20/jwks", False),
    ]


def test_a_ca_bundle_from_the_environment_is_kept_for_a_verified_hop(
    settings, sent_hops, monkeypatch
):
    """Turning verification back on for a hop uses the CA bundle requests would have used."""
    settings["CERTIFICATE_VALIDATION"] = "disabled_local"
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/etc/ssl/custom.pem")

    with _inside_a_request():
        network.NetworkSession().send(_redirect_hop("https://auth.example.com/jwks"), verify=False)

    assert sent_hops == [("https://auth.example.com/jwks", "/etc/ssl/custom.pem")]


def test_a_direct_send_without_verify_uses_the_ca_bundle_from_the_environment(
    settings, sent_hops, monkeypatch
):
    """A ``send()`` that leaves ``verify`` out reads the environment bundle, as ``request()`` does."""
    settings["CERTIFICATE_VALIDATION"] = "disabled_local"
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/etc/ssl/custom.pem")

    network.NetworkSession().send(_redirect_hop("https://auth.example.com/jwks"))
    network.NetworkSession().send(_redirect_hop("https://auth.example.com/jwks"), verify=None)

    assert sent_hops == [("https://auth.example.com/jwks", "/etc/ssl/custom.pem")] * 2


def test_an_explicit_verify_is_kept_on_every_hop(settings, sent_hops):
    """A caller's own ``verify`` is not replaced, on the first hop or a redirect."""
    settings["CERTIFICATE_VALIDATION"] = "disabled"

    network.NetworkSession().get("https://auth.example.com/", verify=True)

    assert sent_hops == [("https://auth.example.com/", True)]


def test_redirect_state_is_kept_per_greenlet(settings, monkeypatch):
    """Two requests in flight on one thread, as under gevent, do not share explicit proxies.

    The state used to be a ``threading.local()``. Created before gevent patched threading
    (gunicorn with ``--preload``) it was one value for every greenlet, so a request that
    passed its own proxies could lose them on a redirect while another request was in flight.
    """
    gevent = pytest.importorskip("gevent")
    import requests

    session = network.NetworkSession()
    hops = {}

    def fake_send(self, request, **kwargs):
        # Let the other request start before this one follows its redirect.
        gevent.sleep(0)
        hops[request.url] = network.NetworkSession.rebuild_proxies(
            session, _redirect_hop("https://indexer.example.com/getnzb/1"), kwargs["proxies"]
        )
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(requests.Session, "send", fake_send)

    gevent.joinall(
        [
            gevent.spawn(
                session.get, "http://192.168.1.20/explicit", proxies={"https": "http://chosen:1"}
            ),
            gevent.spawn(session.get, "http://192.168.1.20/plain"),
        ],
        raise_error=True,
    )

    assert hops["http://192.168.1.20/explicit"].get("https") == "http://chosen:1"
    assert hops["http://192.168.1.20/plain"] == {"http": _PROXY, "https": _PROXY}


def test_the_proxy_is_chosen_from_the_host_requests_will_contact(settings, sent_requests):
    """A host spelled with ``%2e`` is the public host requests normalizes it to, not a LAN name."""
    network.NetworkSession().get("https://api%2ehardcover%2eapp/v1/graphql")

    assert sent_requests.last()["proxies"] == {"http": _PROXY, "https": _PROXY}


def test_a_direct_send_keeps_the_verify_the_caller_passed(settings, monkeypatch):
    """``send()`` outside ``request()`` is not a redirect hop, so its explicit ``verify`` stays."""
    import requests

    settings["CERTIFICATE_VALIDATION"] = "disabled"
    seen = []

    def fake_send(self, request, **kwargs):
        seen.append(kwargs.get("verify"))
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(requests.Session, "send", fake_send)
    session = network.NetworkSession()
    prepared = requests.Request("GET", "https://example.com/").prepare()

    session.send(prepared, verify=True)
    session.send(prepared)

    assert seen == [True, False]


@pytest.fixture
def recorded_hops(monkeypatch):
    """Record the ``proxies`` and ``verify`` each hop reaches the transport adapter with."""
    import requests

    hops = []

    class Recorder(requests.adapters.BaseAdapter):
        def send(self, request, **kwargs):
            """Answer a redirect for ``/start`` and record what reached the adapter."""
            hops.append((request.url, (kwargs.get("proxies") or {}).get("https"), kwargs["verify"]))
            response = requests.Response()
            response.url = request.url
            response.request = request
            response._content = b""
            response._content_consumed = True
            if request.url.endswith("/start"):
                response.status_code = 302
                response.headers["location"] = "https://public.example.org/end"
            else:
                response.status_code = 200
            return response

        def close(self):
            pass

    def session():
        """A ``NetworkSession`` whose https requests end at the recorder."""
        net = network.NetworkSession()
        net.mount("https://", Recorder())
        return net

    return hops, session


def test_a_direct_send_gets_the_proxy_from_settings(settings, recorded_hops):
    """``send()`` without ``proxies`` is routed like ``request()``, not left to the environment."""
    import requests

    hops, session = recorded_hops

    session().send(requests.Request("GET", "https://api.example.org/").prepare())

    assert hops == [("https://api.example.org/", _PROXY, True)]


def test_a_direct_send_keeps_its_own_proxies_across_a_redirect(settings, recorded_hops):
    """Proxies the caller passed to ``send()`` stay on the hop after a redirect."""
    import requests

    hops, session = recorded_hops

    session().send(
        requests.Request("GET", "https://a.example.org/start").prepare(),
        proxies={"https": "http://callers-proxy:2"},
    )

    assert [hop[1] for hop in hops] == ["http://callers-proxy:2", "http://callers-proxy:2"]


def test_a_direct_send_checks_the_certificate_of_a_public_redirect(settings, recorded_hops):
    """Under disabled_local, a direct send from a LAN host to a public one is verified there."""
    import requests

    settings["CERTIFICATE_VALIDATION"] = "disabled_local"
    hops, session = recorded_hops

    session().send(requests.Request("GET", "https://192.168.1.20/start").prepare())

    assert [hop[2] for hop in hops] == [False, True]


def test_a_direct_send_with_verify_false_keeps_it_on_every_hop(settings, recorded_hops):
    """A ``verify`` the caller passed stays authoritative for the whole redirect chain."""
    import requests

    settings["CERTIFICATE_VALIDATION"] = "disabled_local"
    hops, session = recorded_hops

    session().send(requests.Request("GET", "https://192.168.1.20/start").prepare(), verify=False)

    assert [hop[2] for hop in hops] == [False, False]


def test_a_direct_send_leaves_a_container_proxy_to_requests(settings, recorded_hops, monkeypatch):
    """With no proxy in Settings, a direct ``send()`` still uses the one the container set."""
    import requests

    settings["PROXY_MODE"] = "none"
    monkeypatch.setenv("HTTPS_PROXY", "http://container-proxy:3")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    hops, session = recorded_hops

    session().send(requests.Request("GET", "https://api.example.org/").prepare())

    assert hops == [("https://api.example.org/", "http://container-proxy:3", True)]


@pytest.mark.parametrize(("mode", "verify"), [("enabled", True), ("disabled", False)])
def test_a_direct_send_with_verify_none_follows_certificate_validation(
    settings, recorded_hops, mode, verify
):
    """``verify=None`` is unspecified, and is never passed on to read as "do not verify"."""
    import requests

    settings["CERTIFICATE_VALIDATION"] = mode
    hops, session = recorded_hops

    session().send(requests.Request("GET", "https://api.example.org/").prepare(), verify=None)

    assert hops[0][2] is verify


def test_a_direct_send_with_proxies_none_leaves_a_container_proxy_to_requests(
    settings, recorded_hops, monkeypatch
):
    """``proxies=None`` is unspecified, the same as leaving it out."""
    import requests

    settings["PROXY_MODE"] = "none"
    monkeypatch.setenv("HTTPS_PROXY", "http://container-proxy:3")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    hops, session = recorded_hops

    session().send(requests.Request("GET", "https://api.example.org/").prepare(), proxies=None)

    assert hops == [("https://api.example.org/", "http://container-proxy:3", True)]


@pytest.mark.parametrize(
    ("settings", "environment", "url", "expected"),
    [
        ({}, {}, "https://site.example/", None),
        # NO_PROXY alone is no proxy. requests reports it in the same mapping.
        ({}, {"NO_PROXY": "nas.example"}, "https://site.example/", None),
        ({}, {"HTTPS_PROXY": "http://env:1"}, "https://site.example/", "http://env:1"),
        ({}, {"HTTPS_PROXY": "http://env:1"}, "http://site.example/", None),
        ({}, {"HTTPS_PROXY": "http://env:1"}, "https://192.168.1.5/", None),
        (
            {"PROXY_MODE": "socks5", "SOCKS5_PROXY": "socks5://set:1"},
            {"HTTPS_PROXY": "http://env:1"},
            "https://site.example/",
            "socks5://set:1",
        ),
        (
            {"PROXY_MODE": "http", "HTTP_PROXY": "http://set:1", "NO_PROXY": "site.example"},
            {},
            "https://site.example/",
            None,
        ),
    ],
)
def test_proxy_for_names_the_proxy_a_request_would_use(
    monkeypatch, settings, environment, url, expected
):
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    # macOS adds the system's proxy settings to these.
    monkeypatch.setattr("requests.utils.getproxies", urllib.request.getproxies_environment)
    monkeypatch.setattr("requests.utils.proxy_bypass", urllib.request.proxy_bypass_environment)
    monkeypatch.setattr(
        network.app_config, "get", lambda key, default=None: settings.get(key, default)
    )

    assert network.proxy_for(url) == expected
