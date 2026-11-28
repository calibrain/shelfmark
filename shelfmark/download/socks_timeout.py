"""A time limit for the SOCKS5 handshake behind the httpx DoH client.

httpcore reads and writes the handshake without a timeout (encode/httpcore#1089), so a
proxy that accepts the connection and then goes quiet would hold a lookup forever.
"""

from typing import TYPE_CHECKING, Any, override

import httpcore

if TYPE_CHECKING:
    import ssl
    from collections.abc import Iterable


class _TimedStream(httpcore.NetworkStream):
    """A stream whose reads and writes always have a timeout."""

    def __init__(self, stream: httpcore.NetworkStream, timeout: float) -> None:
        self._stream = stream
        self._timeout = timeout

    @override
    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        """Read, using the default timeout when the caller gives none."""
        return self._stream.read(max_bytes, self._timeout if timeout is None else timeout)

    @override
    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        """Write, using the default timeout when the caller gives none."""
        self._stream.write(buffer, self._timeout if timeout is None else timeout)

    @override
    def close(self) -> None:
        self._stream.close()

    @override
    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        return self._stream.start_tls(ssl_context, server_hostname, timeout)

    @override
    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class _HandshakeTimeoutBackend(httpcore.SyncBackend):
    """The usual network backend, with a default timeout on every new connection."""

    def __init__(self, timeout: float) -> None:
        """Apply ``timeout`` seconds to reads and writes that carry none."""
        self._timeout = timeout

    @override
    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        stream = super().connect_tcp(host, port, timeout, local_address, socket_options)
        return _TimedStream(stream, self._timeout)


def bound_socks_handshake(client: Any, timeout: float) -> None:
    """Give every SOCKS transport of an httpx client a timeout for its handshake.

    httpx has no argument for the network backend, so it is set on the transport's pool.
    """
    for transport in getattr(client, "_mounts", {}).values():
        pool = getattr(transport, "_pool", None)
        if isinstance(pool, httpcore.SOCKSProxy):
            pool._network_backend = _HandshakeTimeoutBackend(timeout)
