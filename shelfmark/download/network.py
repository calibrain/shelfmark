"""DNS rotation, mirror selection, and network utilities."""

import contextlib
import fnmatch
import functools
import http.cookiejar
import ipaddress
import os
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from socket import AddressFamily, SocketKind
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import dns.resolver
import httpx
import requests
import socksio
from dns.exception import DNSException
from publicsuffixlist import PublicSuffixList
from requests.adapters import HTTPAdapter
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import (
    ConnectTimeoutError,
    LocationParseError,
    NameResolutionError,
    NewConnectionError,
)
from urllib3.util.connection import allowed_gai_family
from urllib3.util.ssl_ import create_urllib3_context

from shelfmark.config import env
from shelfmark.core.config import config as app_config
from shelfmark.core.logger import setup_logger
from shelfmark.core.request_helpers import coerce_bool, normalize_optional_text
from shelfmark.core.utils import normalize_http_url
from shelfmark.download.socks_timeout import bound_socks_handshake

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence


def _get_no_proxy_patterns() -> list[str]:
    """Get list of NO_PROXY patterns from config."""
    no_proxy = normalize_optional_text(app_config.get("NO_PROXY", ""))
    if not no_proxy:
        return []
    return [p.strip().lower() for p in no_proxy.split(",") if p.strip()]


def should_bypass_proxy(url: str) -> bool:
    """Whether a request to ``url`` goes direct instead of through the configured proxy.

    Two reasons, either is enough:

    - The host is local by ``_is_local_address``: loopback or private IPs, single-label
      names such as Docker service names, and internal TLDs (``.local``, ``.lan`` ...). A
      proxy chosen for outbound privacy cannot reach these, so they never go through it.
    - The host matches a No Proxy pattern: an exact name (``myhost.example.com``), a
      wildcard prefix (``*.example.com``) or a wildcard suffix (``10.*``). This is for
      hosts that are local but don't look it, such as a LAN service under a public name.

    The decision is made from the name alone; nothing is resolved.
    """
    if not url:
        return False

    try:
        parsed = urllib.parse.urlparse(url)
        hostname = (parsed.hostname or "").lower()
    except ValueError as e:
        logger.debug("Failed to parse URL for proxy bypass check: %s", e)
        return False

    if not hostname:
        return False

    if _is_local_address(hostname):
        return True

    patterns = _get_no_proxy_patterns()
    return any(fnmatch.fnmatch(hostname, pattern) for pattern in patterns)


def tunnel_egress() -> str:
    """The egress mode that routes all traffic itself, or "" when there is none.

    Tor and WireGuard send every outbound connection through the tunnel with iptables and
    leave the private ranges off it. A proxy from Settings would undo that: one on the LAN
    would carry all traffic around the tunnel, and a public one would put its own address
    in front. So with either mode on, the proxy settings are not used.

    Both come from the environment, which is what starts them. The saved ``USING_TOR``
    setting stays true after the variable is removed, so it is not read here.
    """
    if env.USING_TOR:
        return "Tor"
    if env.USING_WIREGUARD:
        return "WireGuard"
    return ""


def get_proxies(url: str = "") -> dict:
    """Get current proxy configuration from config singleton.

    Empty when Tor or WireGuard routes the traffic (``tunnel_egress``), or when ``url``
    matches the local rule or a No Proxy pattern.

    Args:
        url: Optional URL to check against NO_PROXY patterns.
             If provided and matches a pattern, returns empty dict.

    """
    if tunnel_egress():
        return {}

    # Check NO_PROXY bypass first
    if url and should_bypass_proxy(url):
        return {}

    proxy_mode = app_config.get("PROXY_MODE", "none")

    if proxy_mode == "socks5":
        socks_proxy = app_config.get("SOCKS5_PROXY", "")
        if socks_proxy:
            return {"http": socks_proxy, "https": socks_proxy}
    elif proxy_mode == "http":
        proxies = {}
        http_proxy = app_config.get("HTTP_PROXY", "")
        https_proxy = app_config.get("HTTPS_PROXY", "")
        if http_proxy:
            proxies["http"] = http_proxy
        if https_proxy:
            proxies["https"] = https_proxy
        elif http_proxy:
            # Fallback: use HTTP proxy for HTTPS if HTTPS proxy not specified
            proxies["https"] = http_proxy
        return proxies

    return {}


def get_ssl_verify(url: str = "") -> bool:
    """Return the ``verify`` value for outbound requests.

    - ``enabled``        → always ``True``
    - ``disabled_local`` → ``False`` for local/private addresses, ``True`` otherwise
    - ``disabled``       → always ``False``
    """
    mode = app_config.get("CERTIFICATE_VALIDATION", "enabled")

    if mode == "disabled":
        return False

    if mode == "disabled_local" and url:
        try:
            parsed = urllib.parse.urlparse(url)
            hostname = parsed.hostname or ""
            if hostname and _is_local_address(hostname):
                return False
        except ValueError:
            pass

    return True


def _goes_direct(url: str) -> bool:
    """Whether no proxy of any kind, Settings or environment, may carry a request to ``url``.

    True under Tor or WireGuard, whose iptables rules route the traffic themselves, and for
    a local or No Proxy host.
    """
    return bool(tunnel_egress()) or should_bypass_proxy(url)


def _direct_if_bypassed(url: str) -> dict[str, None] | dict[str, str]:
    """Proxies for a request ``get_proxies`` sent nowhere: direct when ``_goes_direct``.

    An empty mapping lets requests fill in ``HTTP_PROXY``/``HTTPS_PROXY``/``ALL_PROXY`` from
    the environment, which would send a tunnelled, local or No Proxy request to an
    environment proxy. ``None`` for each scheme keeps requests from adding one; it drops the
    ``None`` entries once merged, so the request goes direct. With no proxy configured in
    Settings and nothing forcing it direct, the mapping stays empty and an environment proxy
    still applies.
    """
    if _goes_direct(url):
        return {"http": None, "https": None, "all": None}
    return {}


def proxy_for(url: str) -> str | None:
    """The proxy a request to ``url`` goes through, from Settings or the environment.

    The choice ``NetworkSession`` makes, for a client that has to be told.
    """
    proxies: Any = (
        get_proxies(url) or _direct_if_bypassed(url) or requests.utils.get_environ_proxies(url)
    )
    return requests.utils.select_proxy(url, proxies)


# Whether the request in this context was given explicit proxies and an explicit verify, as
# (proxies, verify). Redirects are followed in the context that made the request, so
# rebuild_proxies() and send() can read it. A ContextVar keeps one value per thread and per
# greenlet, whether or not gevent has patched threading yet (with gunicorn's --preload this
# module is imported first), so overlapping requests cannot see each other's flags.
# None means no request() is in progress, so a caller using send() directly is not mistaken
# for a redirect hop.
_redirect_state: ContextVar[tuple[bool, bool] | None] = ContextVar(
    "shelfmark_redirect_state", default=None
)


def _normalized_url(url: str) -> str:
    """``url`` as requests will send it, so the rules see the host that is really contacted.

    requests decodes and normalizes the host when it prepares a request, so ``api%2ehardcover%2eapp``
    reaches ``api.hardcover.app``. Choosing the proxy from the raw text would read it as a
    single-label name and send the request direct. A URL requests cannot prepare is kept as is.
    """
    try:
        return requests.Request("GET", url).prepare().url or url
    except requests.exceptions.RequestException, ValueError:
        return url


class NetworkRules:
    """Mixin that applies the Settings → Network proxy and TLS rules to each request.

    Each request gets ``proxies=get_proxies(url)`` and ``verify=get_ssl_verify(url)`` for
    its own URL, read when it is sent, so a settings change applies to the next request
    without a restart and a local host goes direct. A caller that passes ``proxies`` or
    ``verify`` itself keeps its value. Mixed into ``NetworkSession`` and into any session
    class a library builds for itself, such as the OIDC client's.
    """

    def request(self, method: Any, url: Any, *args: Any, **kwargs: Any) -> Any:
        """Send a request with the proxy and ``verify`` for its URL unless the caller set them."""
        target = _normalized_url(url.decode() if isinstance(url, bytes) else str(url))
        explicit = kwargs.get("proxies") is not None
        explicit_verify = kwargs.get("verify") is not None
        if not explicit:
            kwargs["proxies"] = get_proxies(target) or _direct_if_bypassed(target)
        if not explicit_verify:
            kwargs["verify"] = get_ssl_verify(target)
        token = _redirect_state.set((explicit, explicit_verify))
        try:
            return super().request(method, url, *args, **kwargs)  # type: ignore[misc]
        finally:
            _redirect_state.reset(token)

    def send(self, request: Any, **kwargs: Any) -> Any:
        """Send one hop, with ``verify`` chosen for that hop's own URL.

        requests reuses the first URL's ``verify`` for every redirect, so with
        ``disabled_local`` a local link that redirected to a public host was fetched without
        checking its certificate. Each hop now gets ``get_ssl_verify()`` for its URL, keeping
        a CA bundle from the environment where verification is on. A ``verify`` or
        ``proxies`` the caller passed explicitly is kept, on a direct call too.
        """
        state = _redirect_state.get()
        token = None
        if state is None:
            # None means unspecified here as in request(). Passed on, verify would read as
            # "do not verify", and a proxies key, even None, stops requests reading the
            # container's proxy.
            for name in ("verify", "proxies"):
                if kwargs.get(name) is None:
                    kwargs.pop(name, None)
            # Called directly, not from request(). What the caller passed is decided here
            # once and holds for every redirect this call follows, and a proxy it left out
            # is chosen from the URL as request() would.
            state = (kwargs.get("proxies") is not None, kwargs.get("verify") is not None)
            if not state[0]:
                target = str(request.url)
                # Left out when empty, so requests still reads a proxy the container set.
                if chosen := get_proxies(target) or _direct_if_bypassed(target):
                    kwargs["proxies"] = chosen
            token = _redirect_state.set(state)
        try:
            if not state[1]:
                url = str(request.url)
                if get_ssl_verify(url):
                    if kwargs.get("verify") in (None, False):
                        kwargs["verify"] = self.merge_environment_settings(  # type: ignore[attr-defined]
                            url, {}, None, True, None
                        )["verify"]
                else:
                    kwargs["verify"] = False
            return super().send(request, **kwargs)  # type: ignore[misc]
        finally:
            if token is not None:
                _redirect_state.reset(token)

    def rebuild_proxies(self, prepared_request: Any, proxies: Any) -> Any:
        """Choose the proxy for a redirect hop from the hop's own URL, as for any request.

        requests keeps the first URL's proxies for every redirect and only re-checks the
        environment's NO_PROXY, so a LAN link that redirects to the internet (a Prowlarr
        download with Redirect on) went out direct with a proxy configured. Proxies a
        caller passed explicitly are kept. ``send()`` does the same for ``verify``.
        """
        state = _redirect_state.get()
        if state is not None and state[0]:
            return super().rebuild_proxies(prepared_request, proxies)  # type: ignore[misc]
        url = str(prepared_request.url)
        configured = get_proxies(url)
        if configured:
            return super().rebuild_proxies(prepared_request, configured)  # type: ignore[misc]
        if _goes_direct(url):
            prepared_request.headers.pop("Proxy-Authorization", None)
            return {}
        return super().rebuild_proxies(prepared_request, {})  # type: ignore[misc]


class NetworkSession(NetworkRules, requests.Session):
    """The ``requests.Session`` every outbound HTTP call in Shelfmark goes through.

    ``tests/download/test_outbound_http_guard.py`` fails on a plain ``requests`` call or
    session anywhere else.
    """


class _NoCookies(http.cookiejar.DefaultCookiePolicy):
    """Refuse every cookie, so the shared session behaves like the one-off calls it replaced."""

    def set_ok(self, cookie: http.cookiejar.Cookie, request: Any) -> bool:
        """Never store a cookie."""
        return False


_shared_session: NetworkSession | None = None


class UnsafeDestinationError(requests.exceptions.InvalidURL):
    """A request target resolves to a loopback, private or otherwise non-public address."""


class UnsafeConnectionError(UnsafeDestinationError, requests.exceptions.ConnectionError):
    """An ``UnsafeDestinationError`` met while connecting.

    Also a ``ConnectionError``, so a mirror whose name is answered with a private address is
    rotated away from like one that does not answer at all.
    """


class _NonPublicAddressError(NewConnectionError):
    """Carries an ``UnsafeDestinationError`` out through urllib3's own error handling."""


class _PublicAddressMixin:
    """Connect only to a public address, judged on the address that is dialled.

    The name is resolved once and the connection goes to an address from that answer, so a
    name that answers differently the second time it is asked gains nothing.
    """

    mirrors_allowed = True

    def _new_conn(self) -> socket.socket:
        conn = cast("Any", self)
        host = conn._dns_host
        try:
            addresses = resolve_destination(
                host.strip("[]"), conn.port, allow_mirrors=self.mirrors_allowed
            )
        except socket.gaierror as e:
            raise NameResolutionError(conn.host, conn, e) from e
        except UnicodeError as e:
            msg = f"'{host}', label empty or too long"
            raise LocationParseError(msg) from e
        except UnsafeDestinationError as e:
            raise _NonPublicAddressError(conn, str(e)) from e
        failure: Exception | None = None
        for address in addresses:
            # What urllib3 dials. ``host``, which TLS checks the certificate against, is
            # derived from it, so the name goes back before the handshake.
            conn._dns_host = address
            try:
                return super()._new_conn()  # type: ignore[misc]
            except (ConnectTimeoutError, NewConnectionError) as e:
                failure = e
            finally:
                conn._dns_host = host
        raise failure or NewConnectionError(conn, f"{host} has no address")


@functools.cache
def _public_pool_class(pool_class: Any, *, allow_mirrors: bool) -> Any:
    """``pool_class`` with connections that go through ``_PublicAddressMixin``."""

    class Connection(_PublicAddressMixin, pool_class.ConnectionCls):
        mirrors_allowed = allow_mirrors

    class Pool(pool_class):
        ConnectionCls = Connection

    return Pool


class _PublicAddressAdapter(HTTPAdapter):
    """Refuse non-public destinations on every hop, redirects included.

    A direct request is checked where it connects. Behind a proxy the proxy does the
    connecting, so there the name is checked before the request is handed over, which
    holds only as far as the proxy's DNS agrees with ours.
    """

    def __init__(self, *, allow_mirrors: bool) -> None:
        self._allow_mirrors = allow_mirrors
        super().__init__()

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        # Proxied requests use managers of their own, which must reach a proxy on the LAN.
        self.poolmanager.pool_classes_by_scheme = {
            scheme: _public_pool_class(pool_class, allow_mirrors=self._allow_mirrors)
            for scheme, pool_class in (("http", HTTPConnectionPool), ("https", HTTPSConnectionPool))
        }

    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        """Send one hop, raising ``UnsafeDestinationError`` for a non-public target."""
        proxies = kwargs.get("proxies")
        if proxies and requests.utils.select_proxy(str(request.url), proxies):
            ensure_public_destination(str(request.url), allow_mirrors=self._allow_mirrors)
        try:
            return super().send(request, *args, **kwargs)
        except requests.exceptions.ConnectionError as e:
            reason = getattr(e.args[0], "reason", None) if e.args else None
            if isinstance(reason, _NonPublicAddressError):
                raise UnsafeConnectionError(str(reason.__cause__), request=request) from e
            raise


class PublicNetworkSession(NetworkSession):
    """A ``NetworkSession`` for URLs a remote site or an API caller had a hand in.

    It reaches public addresses only, and unless ``allow_mirrors`` is off, the operator's
    configured mirrors. Requests to a service the operator configured, which commonly lives
    on the LAN, use ``NetworkSession``.
    """

    def __init__(self, *, allow_mirrors: bool = True) -> None:
        super().__init__()
        self.mount("http://", _PublicAddressAdapter(allow_mirrors=allow_mirrors))
        self.mount("https://", _PublicAddressAdapter(allow_mirrors=allow_mirrors))


_shared_public_session: PublicNetworkSession | None = None


def get_public_session() -> PublicNetworkSession:
    """``get_session()`` for URLs that may only lead to a public address."""
    global _shared_public_session
    if _shared_public_session is None:
        session = PublicNetworkSession()
        session.cookies.set_policy(_NoCookies())
        _shared_public_session = session
    return _shared_public_session


def get_session() -> NetworkSession:
    """The shared session for one-off requests that keep no state of their own.

    It stores no cookies, so a request made through it carries nothing from an earlier
    one. A client that keeps headers, auth or cookies across its calls creates its own
    ``NetworkSession`` instead.
    """
    global _shared_session
    if _shared_session is None:
        session = NetworkSession()
        session.cookies.set_policy(_NoCookies())
        _shared_session = session
    return _shared_session


# The TLS 1.2 ciphers browsers put first. The list Python's ssl offers by default is how an
# anti-bot wall such as DiamWall, in front of several Z-Library domains, tells a script.
_BROWSER_CIPHERS = "ECDHE+AESGCM:ECDHE+CHACHA20"


@functools.cache
def _browser_tls_context(verify: bool | str) -> ssl.SSLContext:
    """The TLS context that offers ``_BROWSER_CIPHERS``, one for each ``verify`` value.

    urllib3 sets the verify mode and the CA bundle on the context it is given. With a shared
    one, a request that checks no certificate could turn the check off for one that does.
    """
    return create_urllib3_context(
        cert_reqs=ssl.CERT_REQUIRED if verify else ssl.CERT_NONE, ciphers=_BROWSER_CIPHERS
    )


class _BrowserTLSAdapter(HTTPAdapter):
    """Connect with ``_browser_tls_context()``, directly and through a proxy alike."""

    def build_connection_pool_key_attributes(
        self, request: Any, verify: Any, cert: Any = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Add the TLS context to what selects the connection pool."""
        host, tls = super().build_connection_pool_key_attributes(request, verify, cert)
        tls["ssl_context"] = _browser_tls_context(verify)
        return host, tls


_shared_browser_session: NetworkSession | None = None


def get_browser_session() -> NetworkSession:
    """``get_session()`` for a site whose anti-bot wall refuses Python's TLS handshake.

    The proxy, DNS and certificate rules are the same. Such a wall also looks at the headers,
    so the caller sends the ones a browser would, ``Sec-Fetch-*`` included.
    """
    global _shared_browser_session
    if _shared_browser_session is None:
        session = NetworkSession()
        session.cookies.set_policy(_NoCookies())
        session.mount("https://", _BrowserTLSAdapter())
        _shared_browser_session = session
    return _shared_browser_session


_ssl_warnings_suppressed = False


def _apply_ssl_warning_suppression() -> None:
    """Suppress or restore urllib3 InsecureRequestWarning.

    Called once at init and again whenever the setting changes via the UI.
    Only modifies warning filters when the mode is not 'enabled', so the
    default case is a complete no-op (zero behavioural change for users who
    never touch the setting).
    """
    global _ssl_warnings_suppressed
    import urllib3

    mode = app_config.get("CERTIFICATE_VALIDATION", "enabled")
    if mode in ("disabled", "disabled_local"):
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        _ssl_warnings_suppressed = True
        logger.debug("SSL warnings suppressed (certificate validation: %s)", mode)
    elif _ssl_warnings_suppressed:
        import warnings

        warnings.simplefilter("default", urllib3.exceptions.InsecureRequestWarning)
        _ssl_warnings_suppressed = False
        logger.debug("SSL warnings restored (certificate validation: enabled)")


# DNS state - authoritative values managed by this module
# Other modules should use get_dns_config() to read these
CUSTOM_DNS: list[str] = []
DOH_SERVER: str = ""

# Try to use gevent locks if available (for gevent worker compatibility)
# Fall back to threading locks for non-gevent environments
try:
    from gevent.lock import RLock as _RLock

    _using_gevent_locks = True
except ImportError:
    from threading import RLock as _RLock

    _using_gevent_locks = False

logger = setup_logger(__name__)
_GETADDRINFO_SOCKADDR_INDEX = 4


def _call_dns_rotation_callback(
    callback: Callable[[str, list[str], str], None],
    provider_name: str,
    servers: list[str],
    doh_url: str,
) -> None:
    """Call one DNS rotation callback and log failures."""
    try:
        logger.debug("Calling DNS rotation callback: %s", callback.__name__)
        callback(provider_name, servers, doh_url)
    except (OSError, RuntimeError, TypeError, ValueError) as e:
        logger.warning("DNS rotation callback %s failed: %s", callback.__name__, e)


# In-memory state (no disk persistence)
STATE_TTL_DAYS = 30
_initialized = False
_dns_initialized = False
_aa_initialized = False
state: dict[str, Any] = {}

# Locks for greenlet-safe initialization and DNS switching
# Use RLock (reentrant lock) since init() calls init_dns() and init_aa()
_init_lock = _RLock()
_dns_switch_lock = _RLock()

# DNS rotation callbacks - called when DNS provider switches in auto mode
# Callbacks receive (provider_name: str, servers: List[str], doh_url: str)
_dns_rotation_callbacks: list[Callable[[str, list[str], str], None]] = []
_dns_callback_lock = _RLock()


def register_dns_rotation_callback(callback: Callable[[str, list[str], str], None]) -> None:
    """Register a callback to be called when DNS provider rotates.

    The callback receives (provider_name, servers, doh_url) as arguments.
    Use this to restart components that cache DNS resolution (e.g., Chrome).
    """
    with _dns_callback_lock:
        if callback not in _dns_rotation_callbacks:
            _dns_rotation_callbacks.append(callback)
            logger.debug("Registered DNS rotation callback: %s", callback.__name__)


def unregister_dns_rotation_callback(callback: Callable[[str, list[str], str], None]) -> None:
    """Unregister a previously registered DNS rotation callback."""
    with _dns_callback_lock:
        if callback in _dns_rotation_callbacks:
            _dns_rotation_callbacks.remove(callback)
            logger.debug("Unregistered DNS rotation callback: %s", callback.__name__)


def _notify_dns_rotation(provider_name: str, servers: list[str], doh_url: str) -> None:
    """Notify all registered callbacks about DNS rotation."""
    with _dns_callback_lock:
        callbacks = _dns_rotation_callbacks.copy()

    for callback in callbacks:
        _call_dns_rotation_callback(callback, provider_name, servers, doh_url)


def _load_state() -> dict[str, Any]:
    """Return current in-memory network state (no disk persistence)."""
    if state.get("chosen_at"):
        chosen = datetime.fromisoformat(state["chosen_at"])
        if chosen.tzinfo is None:
            chosen = chosen.replace(tzinfo=UTC)
        if datetime.now(UTC) - chosen > timedelta(days=STATE_TTL_DAYS):
            state.clear()
    return state


def _save_state(aa_url: str | None = None, dns_provider: str | None = None) -> None:
    """Update in-memory network state (no disk persistence)."""
    if aa_url:
        state["aa_base_url"] = aa_url
    if dns_provider:
        state["dns_provider"] = dns_provider
    state["chosen_at"] = datetime.now(UTC).isoformat()


def _set_runtime_dns_state(servers: list[str], doh_server: str) -> None:
    """Update the module DNS state and mirrored config attributes.

    The config singleton's `get()` values still represent persisted/configured
    settings. These attribute writes are only for runtime consumers that read
    the live resolver state via attribute access.
    """
    global CUSTOM_DNS, DOH_SERVER

    CUSTOM_DNS = list(servers)
    DOH_SERVER = doh_server
    runtime_config = cast(Any, app_config)
    runtime_config.CUSTOM_DNS = CUSTOM_DNS
    runtime_config.DOH_SERVER = DOH_SERVER


def _get_configured_aa_url() -> str:
    """Return the configured AA base URL normalized for runtime use."""
    from shelfmark.core.mirrors import is_aa_enabled

    if not is_aa_enabled():
        return "auto"
    configured_url = normalize_http_url(
        normalize_optional_text(app_config.get("AA_BASE_URL", "auto")),
        default_scheme="https",
        allow_special=("auto",),
    )
    return configured_url or "auto"


# AA URL failover state
_current_aa_url_index = 0
_aa_urls: list[str] = []  # Initialized lazily in _initialize_aa_state()
_aa_base_url: str = ""  # Current active AA URL

# Mirrors quarantined for this process: domains that are not a working AA mirror at
# all (NXDOMAIN, refused, or a 200 that isn't AA - seized/parked/for-sale domains all
# land here). Kept separate from ordinary failures: a 403 challenge or a 5xx means the
# mirror is alive and rotating away from it only discards the DDoS-Guard clearance we
# hold for it. Deliberately in-memory only, so a restart re-probes everything.
_dead_aa_urls: set[str] = set()
_dead_aa_urls_lock = _RLock()


# Per-host rate-limit backoff. A 429 is the origin throttling *this IP*, not a challenge:
# a DDoS-Guard/Cloudflare solve still renders, so the bypass "succeeds" yet the cleared
# request is rejected again and the throttle is only renewed. The single answer is to
# wait, so a 429 sidelines the host for a growing window - mirror selection and the
# bypasser both skip a cooling-down host until its deadline passes. The wait escalates
# 2 -> 5 -> 10 -> 15 -> 30 minutes each time the host throttles us again *after* we
# already waited a full window out; a host left clear for longer than the top step
# starts the ladder over. Keyed by host so every mirror and source shares one view;
# in-memory only, so a restart starts clean.
_RATE_LIMIT_COOLDOWN_LADDER_SECONDS: tuple[float, ...] = (120.0, 300.0, 600.0, 900.0, 1800.0)
# A host that has been clear this long is treated as a fresh episode: the next 429
# restarts the ladder at 2 minutes rather than resuming the escalation.
_RATE_LIMIT_RESET_AFTER_SECONDS = 1800.0


class _Cooldown(NamedTuple):
    """One host's active rate-limit window and how far up the ladder it has climbed."""

    deadline: float  # time.monotonic() value at which the wait expires
    level: int  # index into _RATE_LIMIT_COOLDOWN_LADDER_SECONDS


_host_cooldowns: dict[str, _Cooldown] = {}
_host_cooldowns_lock = _RLock()


class RateLimitedError(Exception):
    """Raised to abandon a request whose host is in a 429 cooldown.

    Not a transport failure - nothing is wrong with the network, the origin is
    throttling this IP and only time clears it. Callers surface it as a plain failure
    rather than retrying or handing the URL to the bypasser.
    """


def _cooldown_key(url: str) -> str:
    """Host a cooldown is keyed by; '' when the URL carries none."""
    return (urllib.parse.urlparse(url).hostname or "").lower()


def note_rate_limited(url: str) -> float:
    """Escalate a host's 429 backoff and (re)arm its cooldown; return the wait applied.

    The step advances only when a fresh 429 arrives *after* the previous window already
    elapsed - i.e. we waited it out and the host throttled us again. A 429 that lands
    while the host is still cooling is the same episode: it neither escalates the level
    nor shortens the wait. See the ladder note above.
    """
    host = _cooldown_key(url)
    if not host:
        return 0.0
    now = time.monotonic()
    ladder = _RATE_LIMIT_COOLDOWN_LADDER_SECONDS
    with _host_cooldowns_lock:
        prev = _host_cooldowns.get(host)
        if prev is not None and now < prev.deadline:
            # Still inside the current window - same throttling episode, leave it be.
            return prev.deadline - now
        if prev is None or now - prev.deadline > _RATE_LIMIT_RESET_AFTER_SECONDS:
            level = 0
        else:
            level = min(prev.level + 1, len(ladder) - 1)
        wait = ladder[level]
        _host_cooldowns[host] = _Cooldown(deadline=now + wait, level=level)
    logger.info(
        "Rate limited (429): backing off %s for %.0fs (step %d/%d)",
        host,
        wait,
        level + 1,
        len(ladder),
    )
    return wait


def host_cooldown_remaining(url: str) -> float:
    """Seconds left on a host's 429 cooldown; 0.0 when clear or expired.

    Leaves an expired record in place: the ladder level it carries is what a later 429
    escalates from (or resets, once the clear gap is long enough).
    """
    host = _cooldown_key(url)
    if not host:
        return 0.0
    now = time.monotonic()
    with _host_cooldowns_lock:
        rec = _host_cooldowns.get(host)
        if rec is None or rec.deadline <= now:
            return 0.0
        return rec.deadline - now


def is_host_cooling_down(url: str) -> bool:
    """True while ``url``'s host is inside its 429 cooldown window."""
    return host_cooldown_remaining(url) > 0.0


def clear_host_cooldowns() -> None:
    """Forget all rate-limit cooldowns (manual reset / tests)."""
    with _host_cooldowns_lock:
        _host_cooldowns.clear()


def _ensure_initialized() -> None:
    """Lazy guard so runtime setup happens once and late calls still work."""
    global _initialized
    if _initialized:
        return
    with _init_lock:
        # Double-check after acquiring lock
        if not _initialized:
            init()


# DNS provider definitions: (name, servers, doh_url)
# Note: Google uses /resolve endpoint for JSON API, others use /dns-query
DNS_PROVIDERS = [
    ("cloudflare", ["1.1.1.1", "1.0.0.1"], "https://cloudflare-dns.com/dns-query"),
    ("google", ["8.8.8.8", "8.8.4.4"], "https://dns.google/resolve"),
    ("quad9", ["9.9.9.9", "149.112.112.112"], "https://dns.quad9.net/dns-query"),
    ("opendns", ["208.67.222.222", "208.67.220.220"], "https://doh.opendns.com/dns-query"),
]


class _DoHTransportError(httpx.HTTPError):
    """Raised when an optional httpx transport (e.g. socksio/h2) cannot be initialised."""


# Seconds the wireformat DoH client waits on any one network step.
_DOH_HTTP2_TIMEOUT = 10.0

# httpx raises its own hierarchy, which shares no base class with requests', so a
# wireformat failure would escape a requests-only except clause. A SOCKS proxy that
# drops or garbles the handshake raises socksio's error, which httpx passes through.
_DOH_REQUEST_ERRORS = (
    OSError,
    ValueError,
    requests.RequestException,
    httpx.HTTPError,
    socksio.ProtocolError,
)


def _add_proxy_host(hosts: set[str], value: object) -> None:
    if not isinstance(value, str):
        return
    host = _hostname_of(value)
    if host:
        hosts.add(host)
    raw = value.strip()
    if not raw:
        return
    url_str = raw if "://" in raw else f"http://{raw}"
    with contextlib.suppress(httpx.InvalidURL, UnicodeError):
        raw_host = httpx.URL(url_str).raw_host
        if raw_host:
            decoded = raw_host.decode("ascii").lower()
            if decoded.startswith("[") and decoded.endswith("]"):
                decoded = decoded[1:-1]
            hosts.add(decoded)


def _configured_proxy_hostnames() -> set[str]:
    """Hostnames of active proxy endpoints that must resolve via system DNS.

    Sending a proxy hostname itself through DoH over that same proxy recurses back
    into the proxy transport and can deadlock httpcore's SOCKS connection lock.
    """
    hosts: set[str] = set()
    for value in get_proxies("").values():
        _add_proxy_host(hosts, value)
    for env_key in (
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        _add_proxy_host(hosts, os.environ.get(env_key, ""))
    return hosts


def _first_proxy(proxies: dict[str, str] | None) -> str | None:
    """Pick a single proxy URL from a requests-style mapping, for httpx."""
    if not proxies:
        return None
    return proxies.get("https") or proxies.get("http") or None


# DoH providers that speak RFC 8484 wireformat rather than the (non-standard) JSON API
# Cloudflare and Google popularised. Verified against the live services: both reject a
# ?name=&type= query outright - Quad9 with 505 (it also mandates HTTP/2 per RFC 8484
# section 5.2, which requests cannot speak), OpenDNS with 400 "No valid query received".
_DOH_WIREFORMAT_HOSTS = frozenset({"dns.quad9.net", "doh.opendns.com"})

# Domain patterns that should trigger DNS rotation on failure
DNS_ROTATION_DOMAINS = [
    "annas-archive",
]


def should_rotate_dns_for_url(url: str) -> bool:
    """Check if a URL matches a known source domain for DNS rotation."""
    url_lower = url.lower()
    return any(domain in url_lower for domain in DNS_ROTATION_DOMAINS)


# DNS state
_current_dns_index = -1  # -1 = system DNS
_dns_exhausted_logged = False


def _is_auto_dns_mode() -> bool:
    """Check if DNS is in auto-rotation mode."""
    custom_dns = app_config.get("CUSTOM_DNS", "auto")
    return str(custom_dns).lower().strip() == "auto" and not env.USING_TOR


def _current_dns_label() -> str:
    """Readable label for the active DNS choice."""
    if _current_dns_index >= 0:
        return DNS_PROVIDERS[_current_dns_index][0]
    if CUSTOM_DNS:
        return f"manual ({len(CUSTOM_DNS)} servers)"
    return "system"


def get_dns_config() -> dict:
    """Get the current DNS configuration.

    Returns:
        Dict with keys:
        - provider: str - Current provider name ('auto', 'system', 'google', 'cloudflare', etc.)
        - servers: List[str] - DNS server IPs in use
        - doh_url: str - DoH server URL (empty if disabled)
        - doh_enabled: bool - Whether DoH is active
        - is_auto_mode: bool - Whether auto-rotation is enabled

    """
    _ensure_initialized()

    custom_dns = str(app_config.get("CUSTOM_DNS", "auto")).lower().strip()
    if _current_dns_index >= 0:
        provider = DNS_PROVIDERS[_current_dns_index][0]
    elif custom_dns == "auto":
        provider = "auto"
    elif custom_dns == "system":
        provider = "system"
    elif custom_dns == "manual":
        provider = "manual"
    else:
        provider = custom_dns

    return {
        "provider": provider,
        "servers": list(CUSTOM_DNS),
        "doh_url": DOH_SERVER,
        "doh_enabled": bool(DOH_SERVER),
        "is_auto_mode": _is_auto_dns_mode(),
    }


# Common helper functions for DNS resolution
def _decode_host(host: str | bytes | None) -> str:
    """Convert host to string, handling bytes and None cases."""
    if host is None:
        return ""
    if isinstance(host, bytes):
        return host.decode("utf-8")
    return str(host)


def _decode_port(port: str | bytes | int | None) -> int:
    """Convert port to integer, handling various input types."""
    if port is None:
        return 0
    return int(port)


_INTERNAL_TLDS = (".local", ".internal", ".lan", ".home", ".docker", ".localdomain")

# The local-address rule as standard NO_PROXY entries, for code that reads the environment
# instead of calling get_proxies(). Single-label names (Docker services) have no NO_PROXY
# form, so this covers them only through No Proxy. 127.0.0.1 is listed besides its range
# because urllib and websockets do not read CIDR entries, and SeleniumBase uses both to
# reach the browser it starts on that address.
_LOCAL_NO_PROXY = (
    "localhost",
    "127.0.0.1",
    "127.0.0.0/8",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "::1",
    *_INTERNAL_TLDS,
)


def _hostname_of(value: object) -> str:
    """The host in a URL or ``host:port`` setting value, lower-cased, or empty."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlsplit(text if "://" in text else f"//{text}")
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def _port_of(value: object) -> int | None:
    """The explicit port in a URL or ``host:port`` setting value, or None."""
    text = str(value or "").strip()
    try:
        return urllib.parse.urlsplit(text if "://" in text else f"//{text}").port
    except ValueError:
        return None


def _configured_local_hostnames(*, with_port: bool = True) -> list[str]:
    """Single-label local hosts named in a service setting (``*_URL``, ``*_URLS``, ``*_HOST``).

    These are Docker service names such as ``qbittorrent``. The local rule covers them in
    ``get_proxies()``, but ``NO_PROXY`` has no pattern for "any single-label name", so a
    library reading the environment only skips the proxy for names listed by hand.

    requests matches an entry as a domain suffix, so a bare ``app`` would also bypass the
    proxy for ``notify.example.app`` on any port. ``app:8080`` narrows that to hosts ending
    in ``.app`` on port 8080, which is as close to exact as NO_PROXY gets, so the port is
    kept whenever the setting has one (``with_port=False`` leaves it off).
    """
    from shelfmark.core.settings_registry import get_settings_field_map

    names: list[str] = []
    for key in get_settings_field_map():
        if not key.endswith(("_URL", "_URLS", "_HOST")):
            continue
        value = app_config.get(key, "")
        for item in value if isinstance(value, list) else [value]:
            host = _hostname_of(item)
            if host and "." not in host and _is_local_address(host):
                port = _port_of(item)
                names.append(f"{host}:{port}" if port and with_port else host)
    return names


def no_proxy_for_environment() -> str:
    """A ``NO_PROXY`` value carrying the local-address rule and the No Proxy setting.

    requests matches ``NO_PROXY`` entries as IPv4 networks or as name suffixes, so the
    private ranges and internal TLDs come first, then the configured services' Docker
    names, then each No Proxy pattern, with a leading ``*.`` written as ``.`` because
    that is the form requests understands. A lone ``*`` means every host and requests only
    honours it as the whole value, so it is returned by itself.
    """
    patterns = [f".{p[2:]}" if p.startswith("*.") else p for p in _get_no_proxy_patterns()]
    if "*" in patterns:
        return "*"
    return ",".join(dict.fromkeys([*_LOCAL_NO_PROXY, *_configured_local_hostnames(), *patterns]))


_PUBLIC_SUFFIXES = PublicSuffixList()


def _is_public_suffix(name: str) -> bool:
    """Whether a single label is a public suffix such as ``app``, ``dev`` or ``io``."""
    return _PUBLIC_SUFFIXES.publicsuffix(name.lower(), accept_unknown=False) is not None


def script_environment() -> dict[str, str]:
    """The environment a custom script runs in: this process's, with service names listed bare.

    ``NO_PROXY`` keeps a configured service's port (``qbittorrent:8080``), which ``requests``
    matches but ``curl`` ignores, so a script calling that container through ``curl`` would go
    through the proxy. The script's copy also lists each name without its port. A name alone
    matches as a suffix, which is why the app's own value keeps the port, so a name that is
    also a public suffix (a service called ``app`` would then bypass the proxy for every
    ``.app`` site) is left out and keeps only its port entry. A ``NO_PROXY`` that is empty,
    absent or ``*`` is left as it is.
    """
    env = dict(os.environ)
    bare = [
        name for name in _configured_local_hostnames(with_port=False) if not _is_public_suffix(name)
    ]
    for name in ("NO_PROXY", "no_proxy"):
        value = env.get(name, "").strip()
        if not value or value == "*":
            continue
        entries = [entry.strip() for entry in value.split(",") if entry.strip()]
        env[name] = ",".join(dict.fromkeys([*entries, *bare]))
    return env


_PROXY_VARIABLES = (
    "HTTP_PROXY",
    "http_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
)
_proxy_env_lock = threading.Lock()
# The NO_PROXY / no_proxy values the deployment gave, kept because applying a proxy writes
# its own entries into the same variables and turning the proxy off must put these back.
_deployment_no_proxy: dict[str, str] = {}


def proxy_environment() -> dict[str, str]:
    """The proxy variables Settings → Network calls for, upper- and lower-case.

    Empty when no proxy is configured. ``NO_PROXY`` comes with the proxies, from
    ``no_proxy_for_environment()``. Under Tor or WireGuard (``tunnel_egress``) no proxy is
    written and ``NO_PROXY`` is ``*``, so a library that reads the environment goes direct
    and the tunnel carries the traffic, as it does for ``NetworkSession``.
    """
    if tunnel_egress():
        return {"NO_PROXY": "*", "no_proxy": "*"}
    proxies = get_proxies("")
    env: dict[str, str] = {}
    for scheme in ("http", "https"):
        value = str(proxies.get(scheme) or "").strip()
        if value:
            env[f"{scheme.upper()}_PROXY"] = value
            env[f"{scheme}_proxy"] = value
    if env:
        no_proxy = no_proxy_for_environment()
        env["NO_PROXY"] = no_proxy
        env["no_proxy"] = no_proxy
    return env


def apply_proxy_environment() -> None:
    """Make the process's proxy variables match Settings → Network.

    Some libraries (Apprise, qbittorrent-api) read ``HTTP_PROXY``/``HTTPS_PROXY``/
    ``NO_PROXY`` instead of calling ``get_proxies()``. Called at startup and after every
    settings save. A variable Shelfmark set is replaced or removed to follow the settings;
    one that was already in the environment when Shelfmark found it, such as a proxy given
    in the container's own environment, is left alone, except that under a tunnel its
    ``NO_PROXY`` is replaced by ``*``: a proxy from the container's environment would carry
    traffic around the tunnel. A ``NO_PROXY`` or ``no_proxy`` the container set is kept too,
    with the local-address rule added to it in both cases, because requests reads the
    lowercase one first and it would otherwise hide that rule; it goes back to the
    container's value when no proxy is set. The ones it writes are recorded with
    ``set_process_env`` so the Settings fields of the same names don't read as "set via env".
    """
    from shelfmark.core.settings_registry import is_process_written_env, set_process_env

    with _proxy_env_lock:
        # Read the settings under the lock too: two saves that overlap must apply in the
        # order they take the lock, or an older value computed first could land last.
        desired = proxy_environment()
        tunnel = bool(tunnel_egress())
        for name in ("NO_PROXY", "no_proxy"):
            value = os.environ.get(name)
            if value is not None and not is_process_written_env(name):
                _deployment_no_proxy[name] = value
        if _deployment_no_proxy and desired.get("NO_PROXY", "*") != "*":
            entries = [
                entry.strip()
                for value in (*_deployment_no_proxy.values(), desired["NO_PROXY"])
                for entry in value.split(",")
                if entry.strip()
            ]
            # "*" means bypass everything only as the whole value, so it is not listed.
            merged = "*" if "*" in entries else ",".join(dict.fromkeys(entries))
            desired["NO_PROXY"] = desired["no_proxy"] = merged
        for name in _PROXY_VARIABLES:
            if name in _deployment_no_proxy:
                if desired.get(name):
                    set_process_env(name, desired[name], deployment=_deployment_no_proxy[name])
                else:
                    os.environ[name] = _deployment_no_proxy[name]
                continue
            given = name in os.environ and not is_process_written_env(name)
            if given and not (tunnel and name in desired):
                continue
            set_process_env(name, desired.get(name) or None)


def _ipv4_from_shorthand(host_str: str) -> ipaddress.IPv4Address | None:
    """The address a dotless numeric host such as ``134744072`` or ``0x08080808`` connects to.

    The system resolver reads a single decimal, octal or hex number as an IPv4 address, so
    it is judged as that address and not as a single-label name.
    """
    if "." in host_str:
        return None
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host_str))
    except OSError, ValueError:
        return None


def _is_local_address(host_str: str) -> bool:
    """Whether a host is on the local network, judged from its name or literal IP alone.

    This is the one definition of "local" shared by custom DNS (local names are not sent
    to the custom resolver), certificate validation (``disabled_local``) and the proxy
    (``should_bypass_proxy``). It never resolves a name, so a LAN service under a public
    hostname is not local here; No Proxy covers that case for the proxy.

    Returns True for:
    - 'localhost'
    - Private/loopback/link-local IP addresses
    - Simple hostnames without a dot (e.g., 'booklore', 'prowlarr') - likely Docker service names
    - Hostnames ending in common internal TLDs (.local, .internal, .lan, .home, .docker)
    """
    if not host_str:
        return False

    host_lower = host_str.lower()

    # Check for localhost
    if host_lower == "localhost":
        return True

    # An IP literal first: an IPv6 address has no dot, so it must not fall through to the
    # single-label rule below, where a public one would count as local.
    try:
        addr = ipaddress.ip_address(host_str.strip("[]"))
    except ValueError:
        addr = _ipv4_from_shorthand(host_str)
    if addr is not None:
        return addr.is_private or addr.is_loopback or addr.is_link_local

    # Check for simple hostnames (no dot = likely internal Docker/container name)
    if "." not in host_str:
        return True

    # Check for common internal TLDs
    return any(host_lower.endswith(tld) for tld in _INTERNAL_TLDS)


# The only IPv6 range public addresses are handed out from. ``is_global`` also accepts forms
# outside it that end at an IPv4 address, such as ``::10.0.0.1``.
_PUBLIC_IPV6 = ipaddress.IPv6Network("2000::/3")
# Outside that range but usable: IPv4-mapped, and NAT64, which is how an IPv6-only host
# reaches IPv4 servers. Both are judged on the IPv4 address in their last 32 bits.
_IPV4_IN_IPV6 = (ipaddress.IPv6Network("::ffff:0:0/96"), ipaddress.IPv6Network("64:ff9b::/96"))


def is_public_address(address: str) -> bool:
    """Whether ``address`` is an IP address on the public internet."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if any(ip in network for network in _IPV4_IN_IPV6):
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        elif ip not in _PUBLIC_IPV6:
            return False
    return ip.is_global and not ip.is_multicast


def _answered_addresses(resolved: Iterable[Any]) -> list[str]:
    """The distinct IP addresses in what ``getaddrinfo`` returned.

    The custom DNS wrapper answers with the name itself when nothing could resolve it. That
    is not an address, and a socket given it would look the name up again, unchecked.
    """
    answers = dict.fromkeys(str(sockaddr[0]) for *_, sockaddr in resolved)
    return [answer for answer in answers if _is_ip_address(answer)]


def _system_getaddrinfo(hostname: str, port: None) -> list[Any]:
    return original_getaddrinfo(hostname, port)


def hostname_resolves_publicly(
    hostname: str, *, allow_unresolved: bool = False, use_custom_dns: bool = False
) -> bool:
    """Return True when every address ``hostname`` resolves to is globally routable.

    A name that does not resolve counts as public only with ``allow_unresolved``, so the
    caller's own request fails on it the way it always did. The check asks the system
    resolver unless ``use_custom_dns`` is set: a failed lookup through the patched
    resolver switches the DNS provider, and a pre-flight check must not do that.
    """
    hostname = hostname.strip("[]")
    if _is_ip_address(hostname):
        return is_public_address(hostname)
    resolver = socket.getaddrinfo if use_custom_dns else _system_getaddrinfo
    try:
        addresses = _answered_addresses(resolver(hostname, None))
    except OSError:
        return allow_unresolved
    except ValueError:
        return False
    if not addresses:
        return allow_unresolved
    return all(is_public_address(address) for address in addresses)


_STANDARD_PORTS = {"http": 80, "https": 443}

# Configured mirrors that have answered with a public address in this process.
_public_mirror_hosts: set[str] = set()


def get_public_mirror_hosts() -> list[str]:
    """Mirrors known to be public, to share with the bypass helper process."""
    return sorted(_public_mirror_hosts)


def add_public_mirror_hosts(hosts: Iterable[str]) -> None:
    """Take over what ``get_public_mirror_hosts`` returned in another process."""
    _public_mirror_hosts.update(hosts)


def _is_configured_mirror(hostname: str, port: int) -> bool:
    """Whether the operator configured a mirror at this host and port.

    A mirror on a standard port counts for both, as one may redirect from http to https.
    Any other port of its host belongs to some other service.
    """
    from shelfmark.core import mirrors

    pinned_aa_url = mirrors.get_pinned_aa_base_url()
    standard = _STANDARD_PORTS.values()
    for url in (
        *mirrors.get_aa_mirrors(),
        *([pinned_aa_url] if pinned_aa_url else []),
        *mirrors.get_libgen_mirrors(),
        *mirrors.get_zlib_mirrors(),
        *mirrors.get_welib_mirrors(),
        *mirrors.get_oceanofpdf_mirrors(),
    ):
        try:
            parsed = urllib.parse.urlparse(url)
            mirror_port = parsed.port or _STANDARD_PORTS.get(parsed.scheme)
        except ValueError:
            continue
        if (parsed.hostname or "").lower().rstrip(".") != hostname:
            continue
        if port == mirror_port or (port in standard and mirror_port in standard):
            return True
    return False


def resolve_destination(
    hostname: str, port: int, *, use_custom_dns: bool = True, allow_mirrors: bool = True
) -> list[str]:
    """The public addresses a connection to ``hostname`` may be made to.

    Raises ``UnsafeDestinationError`` when there are only others, and ``socket.gaierror``
    when the name does not resolve. Connect to an address returned here and not to the
    name, which can resolve to something else the next time.

    A mirror the operator configured may be on the LAN, so its private address is allowed,
    but only while it has never had a public one. Most mirrors are public sites, and one of
    those answering with a private address is its own DNS aiming us at the network.
    ``allow_mirrors`` off leaves mirrors no exception, for a URL that a user wrote.
    """
    resolver = socket.getaddrinfo if use_custom_dns else original_getaddrinfo
    # Positional: the custom DNS wrappers name the type parameter socket_type.
    resolved = resolver(hostname, port, allowed_gai_family(), socket.SOCK_STREAM)
    addresses = _answered_addresses(resolved)
    if not addresses:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    public = [address for address in addresses if is_public_address(address)]
    name = hostname.lower().rstrip(".")
    is_mirror = _is_configured_mirror(name, port)
    if public:
        if is_mirror:
            _public_mirror_hosts.add(name)
        return public
    if not (is_mirror and allow_mirrors) or name in _public_mirror_hosts:
        msg = f"Refusing to connect to {hostname!r}: it resolves to a non-public address"
        raise UnsafeDestinationError(msg)
    return addresses


def ensure_public_destination(url: str, *, allow_mirrors: bool = True) -> None:
    """Refuse a URL whose host resolves to a non-public address, before requesting it.

    Direct-download pages and file links come from remote sites or from API callers, so a
    hostile value could otherwise aim the server at loopback, the LAN or a sibling
    container. A mirror the operator configured is allowed as written, unless
    ``allow_mirrors`` is off.

    This is the early answer, and the only one for a request that something else connects
    for: a proxy or an external bypasser. ``PublicNetworkSession`` is what enforces the
    rule on direct connections. A name that does not resolve passes here, because the
    system resolver asked may be one that custom DNS or a proxy is there to get around.
    """
    parsed = urllib.parse.urlparse(url)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    try:
        port = parsed.port or _STANDARD_PORTS.get(parsed.scheme)
    except ValueError:
        port = None
    if parsed.scheme not in _STANDARD_PORTS or not hostname or port is None:
        msg = f"Refusing to request {url!r}: not an http(s) URL with a host"
        raise UnsafeDestinationError(msg)
    if allow_mirrors and _is_configured_mirror(hostname, port):
        return
    if not hostname_resolves_publicly(hostname, allow_unresolved=True):
        msg = f"Refusing to request {hostname!r}: it resolves to a non-public address"
        raise UnsafeDestinationError(msg)


def _is_ip_address(host_str: str) -> bool:
    """Check if a string is a valid IP address (IPv4 or IPv6)."""
    try:
        ipaddress.ip_address(host_str)
    except ValueError:
        return False
    else:
        return True


def _aa_hostnames() -> list[str]:
    """Return hostname portions for all configured AA URLs."""
    return [
        parsed.hostname
        for parsed in (urllib.parse.urlparse(url) for url in _aa_urls)
        if parsed.hostname
    ]


def _is_aa_hostname(host_str: str) -> bool:
    """Check if a hostname matches any configured AA mirror host."""
    return any(host_str.endswith(hostname) for hostname in _aa_hostnames())


# Store the original getaddrinfo function
original_getaddrinfo = socket.getaddrinfo


def _close_http2_client(client: Any) -> None:
    with contextlib.suppress(OSError, httpx.HTTPError):
        client.close()


class DoHResolver:
    """DNS over HTTPS resolver implementation with caching."""

    # Cache TTL in seconds (5 minutes)
    CACHE_TTL = 300

    def __init__(self, provider_url: str, hostname: str, ip: str) -> None:
        """Initialize DoH resolver with specified provider."""
        self.base_url = provider_url.lower().strip()
        self.hostname = hostname  # Store the hostname for hostname-based skipping
        self.ip = ip  # Store IP for direct connections
        self.session = requests.Session()
        # DNS cache: {(hostname, record_type): (ip_list, timestamp)}
        self._cache: dict[tuple[str, str], tuple[list[str], datetime]] = {}

        # RFC 8484 providers get a separate transport: they need wireformat, and Quad9
        # additionally refuses HTTP/1.1, which requests has no way to upgrade from.
        self.use_wireformat = urllib.parse.urlparse(self.base_url).hostname in (
            _DOH_WIREFORMAT_HOSTS
        )
        self._http2_client: Any | None = None
        self._http2_client_config: tuple[str | None, bool] | None = None
        # In-flight request count per HTTP/2 client. A client replaced after a live
        # proxy/TLS change is closed only once its count drops to zero.
        self._http2_borrowers: dict[Any, int] = {}
        self._http2_lock = threading.Lock()

        if self.use_wireformat:
            self.session.headers.update({"Accept": "application/dns-message"})
        elif "google" in self.base_url:
            self.session.headers.update(
                {
                    "Accept": "application/json",
                }
            )
        else:
            self.session.headers.update(
                {
                    "Accept": "application/dns-json",
                }
            )

    @contextlib.contextmanager
    def _borrow_http2_client(self) -> Iterator[Any]:
        """Lend the HTTP/2 client used for RFC 8484 providers for one request.

        Built on first use so a resolver pointed at a JSON provider never opens an
        HTTP/2 connection pool it will not use, and rebuilt whenever the effective
        proxy or TLS verification setting changes live. A client replaced while a
        request is still in flight on it stays open until that request returns it,
        so a concurrent lookup never sends on a closed client.
        """
        client, retired = self._acquire_http2_client()
        try:
            # Close the idle client this borrow replaced only once the release below
            # is guaranteed, so a failing close() cannot strand the new client's count.
            if retired is not None:
                _close_http2_client(retired)
            yield client
        finally:
            self._release_http2_client(client)

    def _build_http2_client(self, proxy: object, verify: bool) -> Any:
        if proxy is not None and not isinstance(proxy, str):
            msg = (
                f"Invalid proxy configuration for DoH ({self.base_url}): "
                f"expected str or None, got {type(proxy).__name__}"
            )
            raise _DoHTransportError(msg)
        try:
            client = httpx.Client(
                http2=True,
                timeout=_DOH_HTTP2_TIMEOUT,
                verify=verify,
                proxy=proxy,
            )
            bound_socks_handshake(client, _DOH_HTTP2_TIMEOUT)
        except (ImportError, httpx.InvalidURL, TypeError, ValueError) as exc:
            msg = f"Invalid or unavailable httpx transport for DoH ({self.base_url}): {exc}"
            raise _DoHTransportError(msg) from exc
        else:
            return client

    def _acquire_http2_client(self) -> tuple[Any, Any | None]:
        """Count a borrow of the current client, rebuilding it if settings changed.

        Returns the client plus the idle client it replaced, if any; the caller must
        close that one outside the lock.
        """
        retired: Any | None = None
        try:
            with self._http2_lock:
                proxy = _first_proxy(get_proxies(self.base_url))
                verify = get_ssl_verify(self.base_url)
                desired = (proxy, verify)
                client = self._http2_client
                if client is None or self._http2_client_config != desired:
                    if client is not None:
                        self._http2_client = None
                        self._http2_client_config = None
                        if client not in self._http2_borrowers:
                            retired = client
                    client = self._build_http2_client(proxy, verify)
                    self._http2_client = client
                    self._http2_client_config = desired
                self._http2_borrowers[client] = self._http2_borrowers.get(client, 0) + 1
        except BaseException:
            # No borrow was counted; the replaced idle client is no longer reachable.
            if retired is not None:
                _close_http2_client(retired)
            raise
        return client, retired

    def _release_http2_client(self, client: Any) -> None:
        with self._http2_lock:
            remaining = self._http2_borrowers.get(client, 0) - 1
            if remaining > 0:
                self._http2_borrowers[client] = remaining
                return
            self._http2_borrowers.pop(client, None)
            if client is self._http2_client:
                return
        _close_http2_client(client)

    def _resolve_wireformat(self, hostname: str, record_type: str) -> list[str]:
        """Resolve via RFC 8484: base64url query in, DNS message out."""
        from shelfmark.download import doh_wireformat

        qtype = doh_wireformat.TYPE_AAAA if record_type == "AAAA" else doh_wireformat.TYPE_A
        param = doh_wireformat.encode_query_param(hostname, qtype)
        with self._borrow_http2_client() as client:
            response = client.get(
                self.base_url,
                params={"dns": param},
                headers={"Accept": "application/dns-message"},
            )
        response.raise_for_status()
        return doh_wireformat.decode_answer(response.content, qtype)

    def _get_cached(self, hostname: str, record_type: str) -> list[str] | None:
        """Get cached DNS result if still valid."""
        key = (hostname, record_type)
        if key in self._cache:
            ips, timestamp = self._cache[key]
            if datetime.now(UTC) - timestamp < timedelta(seconds=self.CACHE_TTL):
                logger.debug("DoH cache hit for %s: %s", hostname, ips)
                return ips
            # Cache expired, remove it
            del self._cache[key]
        return None

    def _set_cached(self, hostname: str, record_type: str, ips: list[str]) -> None:
        """Cache DNS result."""
        if ips:  # Only cache non-empty results
            self._cache[(hostname, record_type)] = (ips, datetime.now(UTC))

    def resolve(self, hostname: str, record_type: str) -> list[str]:
        """Resolve a hostname using DoH.

        Args:
            hostname: The hostname to resolve
            record_type: The DNS record type (A or AAAA)

        Returns:
            List of resolved IP addresses

        """
        # Check if hostname is already an IP address, no need to resolve
        if _is_ip_address(hostname):
            logger.debug("Skipping DoH resolution for IP address: %s", hostname)
            return [hostname]

        # Check if hostname is a private IP address, and skip DoH if it is
        if _is_local_address(hostname):
            logger.debug("Skipping DoH resolution for private IP: %s", hostname)
            return [hostname]

        # Skip resolution for the DoH server itself to prevent recursion
        if hostname == self.hostname:
            logger.debug("Skipping DoH resolution for DoH server itself: %s", hostname)
            return [self.ip]

        # Check cache first
        cached = self._get_cached(hostname, record_type)
        if cached is not None:
            return cached

        try:
            if self.use_wireformat:
                answers = self._resolve_wireformat(hostname, record_type)
            else:
                params = {"name": hostname, "type": "AAAA" if record_type == "AAAA" else "A"}

                response = self.session.get(
                    self.base_url,
                    params=params,
                    proxies=get_proxies(self.base_url),
                    timeout=10,  # Increased from 5s to handle slow network conditions
                    verify=get_ssl_verify(self.base_url),
                )
                response.raise_for_status()

                data = response.json()
                if "Answer" not in data:
                    logger.warning("DoH resolution failed for %s: %s", hostname, data)
                    return []

                # Extract IP addresses from the response
                answers = [
                    answer["data"]
                    for answer in data["Answer"]
                    if answer.get("type") == (28 if record_type == "AAAA" else 1)
                ]

            # Cache the result
            self._set_cached(hostname, record_type, answers)

            # Don't log here - the caller (custom_getaddrinfo) will log the final result
        except _DOH_REQUEST_ERRORS as e:
            logger.warning("DoH resolution failed for %s: %s", hostname, e)
            return []
        else:
            return answers


def create_custom_resolver(
    servers: list[str] | None = None,
) -> dns.resolver.Resolver:
    """Create a custom DNS resolver using the specified or configured DNS servers."""
    custom_resolver = dns.resolver.Resolver()
    custom_resolver.nameservers = servers if servers is not None else CUSTOM_DNS
    return custom_resolver


def resolve_with_custom_dns(
    resolver: dns.resolver.Resolver, hostname: str, record_type: str
) -> list[str]:
    """Resolve hostname using custom DNS resolver."""
    try:
        answers = resolver.resolve(hostname, record_type)
        return [str(answer) for answer in answers]
    except DNSException:
        # Don't log here - let the caller handle it to prevent spam
        # Don't trigger DNS switch here either - caller handles it
        return []


def create_custom_getaddrinfo(
    resolve_ipv4: Callable[[str], list[str]],
    resolve_ipv6: Callable[[str], list[str]],
    skip_check: Callable[[str], bool] | None = None,
) -> Callable[
    [str | bytes | None, str | bytes | int | None, int, int, int, int],
    Sequence[tuple[AddressFamily, SocketKind, int, str, tuple[Any, ...]]],
]:
    """Create a custom getaddrinfo function that uses the provided resolvers.

    Args:
        resolve_ipv4: Function to resolve IPv4 addresses
        resolve_ipv6: Function to resolve IPv6 addresses
        skip_check: Optional function to check if custom resolution should be skipped

    Returns:
        A custom getaddrinfo function

    """

    def custom_getaddrinfo(
        host: str | bytes | None,
        port: str | bytes | int | None,
        family: int = 0,
        socket_type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> Sequence[tuple[AddressFamily, SocketKind, int, str, tuple[Any, ...]]]:
        host_str = _decode_host(host)
        port_int = _decode_port(port)

        def _log_results(
            source: str,
            provider_label: str,
            res: Sequence[tuple[AddressFamily, SocketKind, int, str, tuple[Any, ...]]],
        ) -> None:
            """Emit a unified resolver log with the IPs returned.

            Args:
                source: Description of resolver source
                provider_label: Label for the DNS provider
                res: Resolution results

            """
            # Skip logging entirely for localhost to reduce noise
            if host_str in ("localhost", "127.0.0.1", "::1"):
                return
            ips = []
            for entry in res:
                if not isinstance(entry, tuple) or len(entry) <= _GETADDRINFO_SOCKADDR_INDEX:
                    continue
                sockaddr = entry[_GETADDRINFO_SOCKADDR_INDEX]
                if not isinstance(sockaddr, tuple) or not sockaddr:
                    continue
                ip = sockaddr[0]
                if isinstance(ip, str):
                    ips.append(ip)
            logger.debug("Resolved %s via %s [%s]: %s", host_str, source, provider_label, ips)

        # Skip custom resolution for IP addresses, local addresses, or if skip check passes
        if (
            _is_ip_address(host_str)
            or _is_local_address(host_str)
            or (skip_check and skip_check(host_str))
        ):
            # Quietly bypass custom resolution for IP/local targets
            res = original_getaddrinfo(host, port, family, socket_type, proto, flags)
            _log_results("system resolver (bypass)", "system", res)
            return res

        results: list[tuple[AddressFamily, SocketKind, int, str, tuple[Any, ...]]] = []

        try:
            # Try IPv4 (IPv6 disabled to avoid noisy AAAA failures)
            if family in {0, socket.AF_INET}:
                ipv4_answers = resolve_ipv4(host_str)
                results.extend(
                    [
                        (
                            socket.AF_INET,
                            cast("SocketKind", socket_type),
                            proto,
                            "",
                            (answer, port_int),
                        )
                        for answer in ipv4_answers
                    ]
                )

            if results:
                _log_results("custom resolver", _current_dns_label(), results)
                return results

        except (
            DNSException,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
            requests.RequestException,
        ) as e:
            logger.warning(
                "Custom DNS resolution failed for %s: %s, falling back to system DNS", host_str, e
            )
            # Trigger DNS switch on failure (if auto mode)
            if (
                _is_auto_dns_mode()
                and not _is_local_address(host_str)
                and not _is_ip_address(host_str)
                and _current_dns_index < len(DNS_PROVIDERS)
            ):
                logger.info(
                    "Requesting DNS provider switch after custom resolver failure for %s", host_str
                )
                switch_dns_provider()

        # Fall back to system DNS if custom resolution fails
        logger.info(
            "Custom DNS returned no addresses for %s; falling back to system resolver", host_str
        )
        try:
            res = original_getaddrinfo(host, port, family, socket_type, proto, flags)
            _log_results("system resolver (fallback)", "system", res)
        except OSError:
            logger.exception("System DNS resolution also failed for %s", host_str)
            # Last resort: Try to connect to the hostname directly
            if family in {0, socket.AF_INET}:
                logger.warning("Using direct hostname as last resort for %s", host_str)
                return [
                    (
                        socket.AF_INET,
                        cast("SocketKind", socket_type),
                        proto,
                        "",
                        (host_str, port_int),
                    )
                ]
            raise  # Re-raise the exception if we can't provide a last resort
        else:
            return res

    return custom_getaddrinfo


def create_system_failover_getaddrinfo() -> Callable[
    [str | bytes | None, str | bytes | int | None, int, int, int, int],
    Sequence[tuple[AddressFamily, SocketKind, int, str, tuple[Any, ...]]],
]:
    """Wrap system getaddrinfo to trigger DNS provider switch on failure."""
    _switch_logged: set[str] = set()

    def system_failover_getaddrinfo(
        host: str | bytes | None,
        port: str | bytes | int | None,
        family: int = 0,
        socket_type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> Sequence[tuple[AddressFamily, SocketKind, int, str, tuple[Any, ...]]]:
        host_str = _decode_host(host)
        try:
            return original_getaddrinfo(host, port, family, socket_type, proto, flags)
        except OSError as e:
            if host_str not in _switch_logged:
                logger.warning("System DNS resolution failed for %s: %s", host_str, e)

            # Trigger DNS switch only in auto mode for non-local targets
            if (
                _is_auto_dns_mode()
                and not _is_ip_address(host_str)
                and not _is_local_address(host_str)
                and _current_dns_index + 1 < len(DNS_PROVIDERS)
            ):
                if host_str not in _switch_logged:
                    logger.info("Switching DNS provider after system DNS failure for %s", host_str)
                    _switch_logged.add(host_str)
                if switch_dns_provider():
                    return socket.getaddrinfo(host, port, family, socket_type, proto, flags)
            raise

    return system_failover_getaddrinfo


def _init_doh_resolver_internal(doh_server: str) -> DoHResolver:
    """Initialize a DNS-over-HTTPS resolver for the given server.

    Args:
        doh_server: The DoH server URL

    Returns:
        Configured DoHResolver instance

    """
    # Pre-resolve the DoH server hostname to prevent recursion
    url = urllib.parse.urlparse(doh_server)
    server_hostname = url.hostname or ""

    # Use system DNS for DoH server to prevent circular dependencies
    try:
        # Temporarily restore original getaddrinfo to resolve DoH server
        temp_getaddrinfo = socket.getaddrinfo
        socket.getaddrinfo = original_getaddrinfo

        server_ip = socket.gethostbyname(server_hostname)
        logger.info("DoH server %s resolved to IP: %s", server_hostname, server_ip)

        # Restore custom getaddrinfo if it was previously set
        socket.getaddrinfo = temp_getaddrinfo
    except OSError:
        logger.exception("Failed to resolve DoH server %s", server_hostname)
        # Fall back to a known public DNS if resolution fails
        server_ip = "1.1.1.1"
        logger.info("Using fallback IP for DoH server: %s", server_ip)

    # Create DoH resolver
    doh_resolver = DoHResolver(doh_server, server_hostname, server_ip)

    # Create resolver functions
    def resolve_ipv4(hostname: str) -> list[str]:
        return doh_resolver.resolve(hostname, "A")

    def resolve_ipv6(hostname: str) -> list[str]:
        return doh_resolver.resolve(hostname, "AAAA")

    # Skip DoH resolution for the DoH server itself, active proxy endpoints,
    # IP addresses, and private addresses.
    def skip_doh(hostname: str) -> bool:
        host_lower = hostname.lower()
        return (
            host_lower in (server_hostname.lower(), server_ip)
            or _is_ip_address(hostname)
            or _is_local_address(hostname)
            or host_lower in _configured_proxy_hostnames()
        )

    # Replace socket.getaddrinfo with our DoH-enabled version
    socket.getaddrinfo = cast(
        "Any", create_custom_getaddrinfo(resolve_ipv4, resolve_ipv6, skip_doh)
    )

    logger.info("DoH resolver successfully configured and activated")
    return doh_resolver


def _init_custom_resolver_internal(servers: list[str]) -> dns.resolver.Resolver:
    """Initialize a custom DNS resolver for the given servers.

    Args:
        servers: List of DNS server IPs to use

    """
    custom_resolver = create_custom_resolver(servers)

    # Create resolver functions
    def resolve_ipv4(hostname: str) -> list[str]:
        return resolve_with_custom_dns(custom_resolver, hostname, "A")

    def resolve_ipv6(hostname: str) -> list[str]:
        return resolve_with_custom_dns(custom_resolver, hostname, "AAAA")

    # Replace socket.getaddrinfo with our custom resolver
    socket.getaddrinfo = cast("Any", create_custom_getaddrinfo(resolve_ipv4, resolve_ipv6))

    logger.info("Custom DNS resolver successfully configured and activated")
    return custom_resolver


# --- ISP / network DNS interference detection ---------------------------------
# Compare what the (tamperable) system resolver returns for a host against a
# tamper-resistant DoH lookup. Divergent answers are a strong signal the network is
# hijacking or NXDOMAIN-blocking the domain (a common reason AA downloads "work" but
# land on an ISP block page). Used to surface an actionable hint to the user.
_dns_interference_warned: set[str] = set()
_dns_interference_active = False


def _build_detection_doh_resolver() -> DoHResolver | None:
    """Build a throwaway DoH resolver for interference checks (no socket patching).

    Honours the DoH provider the user selected (``DNS_PROVIDERS[_current_dns_index]``),
    falling back to the first configured provider when none is active. The endpoint is
    pinned to the provider's own nameserver IP so resolving the DoH host can't be
    redirected by the very DNS layer the check is meant to detect.
    """
    if 0 <= _current_dns_index < len(DNS_PROVIDERS):
        _name, servers, doh_url = DNS_PROVIDERS[_current_dns_index]
    elif DNS_PROVIDERS:
        _name, servers, doh_url = DNS_PROVIDERS[0]
    else:
        return None
    server_hostname = urllib.parse.urlparse(doh_url).hostname or ""
    if not server_hostname or not servers:
        return None
    return DoHResolver(doh_url, server_hostname, servers[0])


def detect_dns_interference(hostname: str) -> dict[str, list[str]] | None:
    """Detect network DNS interference by comparing system DNS against DoH.

    Returns ``{"system_ips": [...], "doh_ips": [...]}`` when the two resolvers disagree
    (no overlapping IPs), otherwise None. No-op for IP literals / local hostnames and
    when DoH resolution is unavailable, so it never produces a false positive.
    """
    host = (hostname or "").strip().lower()
    if not host or _is_ip_address(host) or _is_local_address(host):
        return None
    resolver = _build_detection_doh_resolver()
    if resolver is None:
        return None
    try:
        system_ips = {str(info[4][0]) for info in original_getaddrinfo(host, 443, socket.AF_INET)}
    except OSError:
        return None
    if not system_ips:
        return None
    doh_ips = {ip for ip in resolver.resolve(host, "A") if ip}
    if not doh_ips or (system_ips & doh_ips):
        return None
    return {"system_ips": sorted(system_ips), "doh_ips": sorted(doh_ips)}


def note_possible_dns_interference(hostname: str) -> bool:
    """Check ``hostname`` for DNS interference, logging an actionable warning once.

    Returns True when interference has been detected this session. The check runs at
    most once per host to avoid repeated DoH lookups and log spam.
    """
    global _dns_interference_active
    host = (hostname or "").strip().lower()
    if not host or host in _dns_interference_warned:
        return _dns_interference_active
    _dns_interference_warned.add(host)

    result = detect_dns_interference(host)
    if not result:
        return _dns_interference_active

    _dns_interference_active = True
    routing_via_doh = _current_dns_index >= 0 and bool(DOH_SERVER)
    remedy = (
        "Shelfmark is routing this domain through DNS-over-HTTPS to work around it."
        if routing_via_doh
        else "Enable DNS-over-HTTPS (USE_DOH=true) or set a custom DNS provider to bypass it."
    )
    logger.warning(
        "Possible ISP/network DNS interference for %s: system DNS resolves to %s but DoH "
        "resolves to %s. The network appears to be blocking or redirecting this domain. %s",
        host,
        result["system_ips"],
        result["doh_ips"],
        remedy,
    )
    return True


def dns_interference_detected() -> bool:
    """Whether network DNS interference has been detected this session."""
    return _dns_interference_active


def init_doh_resolver(doh_server: str = "") -> DoHResolver | None:
    """Initialize DNS over HTTPS resolver."""
    server = doh_server or DOH_SERVER
    if not server:
        return None
    return _init_doh_resolver_internal(server)


def init_custom_resolver() -> dns.resolver.Resolver | None:
    """Initialize custom DNS resolver using configured DNS servers."""
    if not CUSTOM_DNS:
        return None
    return _init_custom_resolver_internal(CUSTOM_DNS)


def switch_dns_provider() -> bool:
    """Switch to next DNS provider (auto mode only)."""
    global CUSTOM_DNS, DOH_SERVER, _current_dns_index, _dns_exhausted_logged

    if not _is_auto_dns_mode():
        return False

    with _dns_switch_lock:
        if _current_dns_index + 1 >= len(DNS_PROVIDERS):
            if not _dns_exhausted_logged:
                logger.warning("All DNS providers exhausted, staying with current")
                _dns_exhausted_logged = True
            return False

        _current_dns_index += 1
        name, servers, doh = DNS_PROVIDERS[_current_dns_index]
        _set_runtime_dns_state(servers, doh)

        logger.warning("Switched DNS provider to: %s (using DoH)", name)
        _save_state(dns_provider=name)
        init_dns_resolvers()

        # Notify listeners (e.g., Chrome bypasser) to restart with new DNS
        _notify_dns_rotation(name, servers, doh)
        return True


def rotate_dns_provider() -> bool:
    """Rotate DNS provider (auto mode only), cycling back if exhausted."""
    global _current_dns_index, _dns_exhausted_logged

    if not _is_auto_dns_mode():
        return False

    if _current_dns_index + 1 >= len(DNS_PROVIDERS):
        logger.warning("DNS rotation: cycling back to first provider")
        _current_dns_index = -1
        _dns_exhausted_logged = False

    return switch_dns_provider()


def rotate_dns_and_reset_aa() -> bool:
    """Switch DNS provider and reset the AA URL list.

    Note: This function can be called during initialization, so we must NOT call
    _ensure_initialized() here to avoid recursive init loops.
    """
    if not rotate_dns_provider():
        return False
    # Reset AA URL to first available auto option if using auto AA
    global _aa_base_url, _current_aa_url_index
    configured_url = _get_configured_aa_url()

    if configured_url == "auto":
        # Auto mode always resets to the first mirror to restart the cascade. Skip any
        # quarantined ones: a new DNS provider cannot revive a parked or seized domain.
        with _dead_aa_urls_lock:
            restart_urls = [url for url in _aa_urls if url not in _dead_aa_urls] or _aa_urls
        if restart_urls:
            _aa_base_url = restart_urls[0]
            _current_aa_url_index = _aa_urls.index(_aa_base_url)
            logger.info("After DNS switch, resetting AA URL to: %s", _aa_base_url)
            _save_state(aa_url=_aa_base_url)
        else:
            _aa_base_url = ""
            _current_aa_url_index = 0
            logger.info("After DNS switch, AA URL remains unconfigured")
    else:
        # Keep the user's configured primary mirror (if it exists in the list),
        # otherwise keep the configured URL as-is (custom/env).
        _current_aa_url_index = _aa_urls.index(configured_url) if configured_url in _aa_urls else 0
        _aa_base_url = configured_url
        logger.info("After DNS switch, keeping configured AA URL: %s", _aa_base_url)
        _save_state(aa_url=_aa_base_url)
    return True


def set_dns_provider(
    provider: str, manual_servers: list[str] | None = None, *, use_doh: bool | None = None
) -> bool:
    """Set DNS to a specific provider or manual servers.

    Args:
        provider: One of 'auto', 'system', 'google', 'cloudflare', 'quad9', 'opendns', 'manual'
        manual_servers: List of DNS server IPs when provider is 'manual'
        use_doh: Whether to use DNS over HTTPS. If None, uses current USE_DOH config setting.
                 Note: Auto mode always uses DoH for reliability during rotation.

    Returns:
        True if DNS was changed successfully.

    """
    global CUSTOM_DNS, DOH_SERVER, _current_dns_index, _dns_exhausted_logged

    provider = provider.lower().strip()

    # Determine DoH preference - use provided value or fall back to config setting
    doh_enabled = (
        use_doh
        if use_doh is not None
        else coerce_bool(app_config.get("USE_DOH", True), default=True)
    )

    with _dns_switch_lock:
        if provider == "system":
            # Use system DNS only - no custom resolver, no failover rotation
            _current_dns_index = -1
            _dns_exhausted_logged = False
            _set_runtime_dns_state([], "")
            # Restore original system getaddrinfo
            socket.getaddrinfo = original_getaddrinfo
            logger.info("DNS set to system mode (using OS default resolver)")
            _notify_dns_rotation("system", [], "")
            return True

        if provider == "auto":
            # Reset to auto mode - start with system DNS
            # Note: Auto mode always uses DoH when rotating for reliability
            _current_dns_index = -1
            _dns_exhausted_logged = False
            _set_runtime_dns_state([], "")
            logger.info("DNS set to auto mode (system DNS, will rotate on failure with DoH)")
            init_dns_resolvers()
            _notify_dns_rotation("auto", [], "")
            return True

        if provider == "manual":
            if not manual_servers:
                logger.warning("Manual DNS requested but no servers provided")
                return False
            _current_dns_index = -1  # Not using preset providers
            _set_runtime_dns_state(manual_servers, "")
            logger.info("DNS set to manual servers: %s", manual_servers)
            init_dns_resolvers()
            _notify_dns_rotation("manual", manual_servers, "")
            return True

        # Find the provider in DNS_PROVIDERS
        for i, (name, servers, doh) in enumerate(DNS_PROVIDERS):
            if name == provider:
                _current_dns_index = i
                _dns_exhausted_logged = False
                # Only set DoH server if DoH is enabled
                runtime_doh_server = doh if doh_enabled else ""
                _set_runtime_dns_state(servers, runtime_doh_server)
                doh_status = "DoH enabled" if doh_enabled else "standard DNS"
                logger.info("DNS set to: %s (%s)", name, doh_status)
                _save_state(dns_provider=name)
                init_dns_resolvers()
                _notify_dns_rotation(name, servers, DOH_SERVER)
                return True

        logger.warning("Unknown DNS provider: %s", provider)
        return False


def init_dns_resolvers() -> None:
    """Initialize DNS resolvers based on configuration."""
    if _is_auto_dns_mode():
        if _current_dns_index >= 0:
            name, servers, doh = DNS_PROVIDERS[_current_dns_index]
            _set_runtime_dns_state(servers, doh)
            logger.info("Using DNS provider: %s (DoH enabled)", name)
        else:
            _set_runtime_dns_state([], "")
            logger.debug("Using system DNS (auto mode - will switch on failure)")
            socket.getaddrinfo = cast("Any", create_system_failover_getaddrinfo())
            return

    if CUSTOM_DNS:
        init_custom_resolver()
        if DOH_SERVER:
            init_doh_resolver(DOH_SERVER)


def _get_initial_dns_config() -> tuple[str, list[str] | None, bool]:
    """Determine initial DNS configuration from config singleton.

    The config singleton already handles ENV > config file > default priority,
    so we just read from config.

    Returns:
        Tuple of (provider, manual_servers, use_doh)

    """
    provider = str(app_config.get("CUSTOM_DNS", "auto")).lower().strip()
    use_doh = coerce_bool(app_config.get("USE_DOH", True), default=True)
    manual_servers = None

    # Check for manual DNS servers in config
    if provider == "manual":
        manual_dns = str(app_config.get("CUSTOM_DNS_MANUAL", "")).strip()
        if manual_dns:
            manual_servers = [s.strip() for s in manual_dns.split(",") if s.strip()]

    # Handle legacy format: IPs directly in CUSTOM_DNS setting
    if provider and provider not in (
        "auto",
        "system",
        "google",
        "cloudflare",
        "quad9",
        "opendns",
        "manual",
        "",
    ):
        # Check if it looks like IP addresses
        parts = provider.split(",")
        potential_ips = [p.strip() for p in parts if p.strip()]
        if potential_ips and all(_looks_like_ip(p) for p in potential_ips):
            manual_servers = potential_ips
            provider = "manual"
            logger.info("Detected legacy DNS format, treating as manual: %s", manual_servers)

    return provider or "auto", manual_servers, use_doh


def _looks_like_ip(s: str) -> bool:
    """Check if a string looks like an IP address."""
    # Simple heuristic: contains only digits, dots, and colons
    return s.replace(".", "").replace(":", "").isdigit()


def _build_aa_urls() -> list[str]:
    """Build list of available AA URLs from centralized mirror config."""
    from shelfmark.core.mirrors import get_aa_mirrors

    return get_aa_mirrors()


def _initialize_aa_state() -> None:
    """Restore or probe AA URL state."""
    global _aa_base_url, _current_aa_url_index, _aa_urls

    # Build URL list from config
    previous_urls = _aa_urls
    _aa_urls = _build_aa_urls()

    # Drop quarantine decisions only when the mirror list itself changed - they were
    # made about a list that no longer applies. This runs on every re-init (settings
    # sync, DNS rotation, helper subprocess startup), and clearing unconditionally
    # would resurrect a parked mirror mid-session.
    if previous_urls != _aa_urls:
        with _dead_aa_urls_lock:
            _dead_aa_urls.clear()

    # Get configured base URL from config
    configured_url = _get_configured_aa_url()

    # If AA_BASE_URL is pinned to a custom URL that's not in the mirror list, we still
    # want to treat it as the active base (and rewrite known mirror links to it).
    if configured_url != "auto" and configured_url not in _aa_urls:
        _aa_urls = [configured_url, *_aa_urls]

    if not _aa_urls:
        _aa_base_url = ""
        _current_aa_url_index = 0
        logger.info("AA_BASE_URL: unconfigured")
        return

    if configured_url == "auto":
        # Never restore or probe a mirror quarantined this session: re-init happens
        # often, and re-electing a parked domain costs a wasted request every time
        # (its parking page answers 200, so the probe would happily pick it).
        with _dead_aa_urls_lock:
            candidates = [url for url in _aa_urls if url not in _dead_aa_urls]
        restored = state.get("aa_base_url")
        if restored and restored in candidates:
            _current_aa_url_index = _aa_urls.index(restored)
            _aa_base_url = restored
        else:
            logger.debug("AA_BASE_URL: auto, checking available urls %s", candidates)
            for url in candidates:
                try:
                    response = get_public_session().get(url, timeout=3)
                    if response.status_code == HTTPStatus.OK:
                        _current_aa_url_index = _aa_urls.index(url)
                        _aa_base_url = url
                        _save_state(aa_url=_aa_base_url)
                        break
                except (OSError, requests.RequestException) as exc:
                    logger.debug("Could not reach AA mirror candidate %s: %s", url, exc)
            # Also covers the case where every probe failed and the previous base is
            # itself quarantined - keeping it would aim the next search at a dead host.
            if not _aa_base_url or _aa_base_url == "auto" or _aa_base_url not in candidates:
                _aa_base_url = (candidates or _aa_urls)[0]
                _current_aa_url_index = _aa_urls.index(_aa_base_url)
    elif configured_url not in _aa_urls:
        logger.info("AA_BASE_URL set to custom value %s; skipping auto-switch", configured_url)
        _aa_base_url = configured_url
    else:
        _current_aa_url_index = _aa_urls.index(configured_url)
        _aa_base_url = configured_url

    logger.info("AA_BASE_URL: %s", _aa_base_url)


def init_dns(*, force: bool = False) -> None:
    """Initialize DNS state and resolvers using set_dns_provider() for consistency."""
    global state, _dns_initialized, _current_dns_index
    if _dns_initialized and not force:
        return
    with _init_lock:
        # Double-check after acquiring lock
        if _dns_initialized and not force:
            return
        # Do work first, set flag after to prevent race conditions.
        logger.debug(
            "Initializing DNS (using %s locks)", "gevent" if _using_gevent_locks else "threading"
        )
        state = _load_state()

        # Get initial DNS configuration from environment
        provider, manual_servers, use_doh = _get_initial_dns_config()

        if provider == "auto":
            # Auto mode: check for persisted provider from previous rotation
            persisted = state.get("dns_provider") if state else None
            if persisted:
                for i, (name, _, _) in enumerate(DNS_PROVIDERS):
                    if name == persisted:
                        _current_dns_index = i
                        logger.info("Restored DNS provider from state: %s", name)
                        break
            # Use init_dns_resolvers() for auto mode to preserve rotation capability
            init_dns_resolvers()
        else:
            # Non-auto mode: use set_dns_provider() for consistent initialization
            set_dns_provider(provider, manual_servers, use_doh=use_doh)

        # Only set flag AFTER work completes successfully.
        _dns_initialized = True


def init_aa(*, force: bool = False) -> None:
    """Initialize AA mirror selection."""
    global state, _aa_initialized
    if _aa_initialized and not force:
        return
    with _init_lock:
        # Double-check after acquiring lock
        if _aa_initialized and not force:
            return
        # Do work first, set flag after to prevent race conditions.
        state = _load_state()
        _initialize_aa_state()
        # Only set flag AFTER work completes successfully.
        _aa_initialized = True


def init(*, force: bool = False) -> None:
    """Initialize network state (DNS resolvers and AA mirror selection).

    Called lazily on first network operation. Safe to call repeatedly;
    later calls no-op unless force=True.
    """
    global _initialized
    if _initialized and not force:
        return
    with _init_lock:
        # Double-check after acquiring lock
        if _initialized and not force:
            return
        # Do the work first, then set flag to prevent race conditions
        # where another thread sees _initialized=True but _aa_base_url is still empty.
        init_dns(force=force)
        init_aa(force=force)
        _apply_ssl_warning_suppression()
        apply_proxy_environment()
        # Only set flag AFTER work completes successfully.
        _initialized = True


def get_aa_base_url() -> str:
    """Get current AA base URL."""
    _ensure_initialized()
    return _aa_base_url


def is_aa_auto_mode() -> bool:
    """Return True when AA_BASE_URL is set to 'auto' (mirror failover enabled)."""
    return _get_configured_aa_url() == "auto"


def get_available_aa_urls() -> list[str]:
    """Get configured AA URLs (copy), minus any quarantined this process.

    Falls back to the full list when every mirror has been quarantined: a wrong
    classification must not leave the app with nowhere to search.
    """
    _ensure_initialized()
    with _dead_aa_urls_lock:
        alive = [url for url in _aa_urls if url not in _dead_aa_urls]
        if not alive and _aa_urls:
            logger.warning("All AA mirrors quarantined; retrying the full list")
            _dead_aa_urls.clear()
            alive = _aa_urls.copy()
    # Prefer mirrors that are not serving a 429 cooldown so rotation stops hammering a
    # throttled host. When every live mirror is cooling, keep the full live list rather
    # than returning nothing: selection must never be left with nowhere to point, and
    # the bypasser's fail-fast reports the "all rate-limited" case with a clear error.
    breathing = [url for url in alive if not is_host_cooling_down(url)]
    return breathing or alive


def _aa_base_for_url(url: str) -> str:
    """Return the configured mirror base that ``url`` belongs to, if any."""
    for base in _aa_urls:
        if base and url.startswith(base):
            return base
    return ""


def mark_aa_url_dead(url: str, reason: str) -> bool:
    """Quarantine an AA mirror for the rest of this process.

    Only for hard evidence that the host is not a working AA mirror. Transient
    failures (403 challenge, 429, 5xx, timeouts) must never come through here -
    quarantining a live mirror throws away its bypass clearance.
    """
    _ensure_initialized()
    base = _aa_base_for_url(url) or url
    with _dead_aa_urls_lock:
        if base not in _aa_urls or base in _dead_aa_urls:
            return False
        # Keep at least one mirror in play, even if it is the failing one.
        if len([u for u in _aa_urls if u not in _dead_aa_urls]) <= 1:
            logger.warning("Not quarantining last remaining AA mirror %s (%s)", base, reason)
            return False
        _dead_aa_urls.add(base)
    logger.warning("Quarantined AA mirror %s for this session: %s", base, reason)
    return True


def get_dead_aa_urls() -> set[str]:
    """Return the mirrors quarantined this process (copy)."""
    with _dead_aa_urls_lock:
        return set(_dead_aa_urls)


def set_aa_url(url: str) -> bool:
    """Set the active AA base URL; returns True if applied."""
    _ensure_initialized()
    global _aa_base_url, _current_aa_url_index
    if url not in _aa_urls:
        return False
    _current_aa_url_index = _aa_urls.index(url)
    _aa_base_url = url
    logger.info("Set AA URL to: %s", _aa_base_url)
    _save_state(aa_url=_aa_base_url)
    return True


def set_aa_url_index(new_index: int) -> bool:
    """Set AA base URL by index in the full configured list; True if applied."""
    _ensure_initialized()
    if new_index < 0 or new_index >= len(_aa_urls):
        return False
    return set_aa_url(_aa_urls[new_index])


class AAMirrorSelector:
    """Keep AA mirror switching consistent across call sites.

    Tracks attempts per DNS cycle and rewrites URLs safely.
    """

    def __init__(self) -> None:
        """Initialize mirror state from the current AA configuration."""
        # Set by html_get_page at each give-up path so a caller that only sees the
        # returned empty page can still report *why* the fetch produced nothing
        # (403, 404, redirect loop, bypasser error, mirrors exhausted, ...) instead
        # of a blanket "network restricted" guess. None means "no failure recorded".
        self.last_failure: str | None = None
        self._ensure_fresh_state(reset_attempts=True)

    def _ensure_fresh_state(self, *, reset_attempts: bool = False) -> None:
        _ensure_initialized()
        self.aa_urls = get_available_aa_urls()
        # Rotation walks the live mirrors, but rewriting has to recognise every
        # configured base: a URL built before a mirror was quarantined still points at
        # it, and failing to rewrite would send the retry back to the dead host.
        self.all_aa_urls = _aa_urls.copy()
        self._index = self._safe_index(get_aa_base_url())
        self.current_base = self.aa_urls[self._index] if self.aa_urls else ""
        if reset_attempts:
            self.attempts_this_dns = 0

    def _safe_index(self, base: str) -> int:
        if base in self.aa_urls:
            return self.aa_urls.index(base)
        return 0

    def rewrite(self, url: str) -> str:
        """Replace any known AA base in url with current_base."""
        for base in self.all_aa_urls:
            if url.startswith(base):
                return url.replace(base, self.current_base, 1)
        return url

    def quarantine_current(self, reason: str) -> bool:
        """Quarantine the mirror this selector is on (hard failures only)."""
        if not self.current_base:
            return False
        dropped = mark_aa_url_dead(self.current_base, reason)
        if dropped:
            # Rebuild from the surviving mirrors so the dead one is out of the cycle.
            self._ensure_fresh_state(reset_attempts=False)
        return dropped

    def next_mirror_or_rotate_dns(
        self, *, allow_dns: bool = True, fatal: bool = False, reason: str = ""
    ) -> tuple[str | None, str]:
        """Advance to the next mirror or rotate DNS if needed.

        ``fatal`` marks the current mirror as not-an-AA-mirror (NXDOMAIN, refused, a
        200 that isn't AA) and drops it from this process's rotation. Leave it False
        for anything the mirror can recover from - a challenge or a 5xx means the host
        is alive, and quarantining it would discard its bypass clearance.

        Returns (new_base, action) where action is 'mirror', 'dns', or 'exhausted'.
        """
        if fatal and self.quarantine_current(reason or "unusable mirror"):
            # Quarantining rebuilt the state onto a surviving mirror, so that mirror is
            # the next one to try - advancing again here would skip straight past it.
            self.attempts_this_dns += 1
            if self.current_base and is_aa_auto_mode():
                set_aa_url(self.current_base)
                return self.current_base, "mirror"

        self.attempts_this_dns += 1
        max_attempts = len(self.aa_urls) if is_aa_auto_mode() else 1
        if self.attempts_this_dns >= max_attempts:
            if allow_dns and rotate_dns_and_reset_aa():
                self._ensure_fresh_state(reset_attempts=True)
                return self.current_base, "dns"
            return None, "exhausted"

        if not is_aa_auto_mode():
            # Mirror is explicitly configured; do not fail over to other mirrors.
            return None, "exhausted"

        if not self.aa_urls:
            return None, "exhausted"

        next_index = (self._index + 1) % len(self.aa_urls)
        set_aa_url(self.aa_urls[next_index])
        self._ensure_fresh_state(reset_attempts=False)
        return self.current_base, "mirror"


# Configure urllib opener with appropriate headers
opener = urllib.request.build_opener()
opener.addheaders = [
    (
        "User-agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/129.0.0.0 Safari/537.3",
    )
]
urllib.request.install_opener(opener)
