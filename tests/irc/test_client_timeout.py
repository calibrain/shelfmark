"""A silent channel must still time out.

An empty or misnamed channel sends nothing at all, so a timeout that is only
checked when a message arrives never fires and the search hangs forever.
"""

import time

import pytest

from shelfmark.release_sources.irc.client import IRCClient


class _SilentSocket:
    """A socket that never delivers a line, only recv timeouts."""

    def __init__(self) -> None:
        self.timeout: float | None = 300.0
        self.recv_calls = 0

    def gettimeout(self) -> float | None:
        return self.timeout

    def settimeout(self, value: float | None) -> None:
        self.timeout = value

    def recv(self, _bufsize: int) -> bytes:
        self.recv_calls += 1
        # A real socket blocks for the full timeout before raising; sleep a
        # sliver of it so the test stays fast but the deadline still advances.
        time.sleep(min(self.timeout or 0.0, 0.01))
        raise TimeoutError


def test_wait_for_dcc_times_out_on_silent_channel() -> None:
    client = IRCClient(nick="reader", server="irc.example.test", port=6697)
    sock = _SilentSocket()
    client._socket = sock
    client._connected = True

    start = time.time()
    offer = client.wait_for_dcc(timeout=0.5, result_type=True)
    elapsed = time.time() - start

    assert offer is None
    assert elapsed == pytest.approx(0.5, abs=0.5)
    assert sock.recv_calls > 0
    # The long connection-wide timeout is put back for the next caller
    assert sock.timeout == 300.0


def test_recv_lines_caps_socket_timeout_at_the_deadline() -> None:
    client = IRCClient(nick="reader", server="irc.example.test", port=6697)
    sock = _SilentSocket()
    client._socket = sock
    client._connected = True

    lines = list(client._recv_lines(deadline=time.time() + 0.05))

    assert lines == []
    # Never waits past the deadline on a single recv
    assert sock.timeout == 300.0


class _ClockedSocket:
    """Fake socket backed by a scripted timeline of (timestamp, raw_line) events."""

    def __init__(self, events: list[tuple[float, str]], start: float = 1000.0) -> None:
        self.events = sorted(events, key=lambda item: item[0])
        self.now = start
        self.timeout: float | None = 300.0
        self._idx = 0

    def time(self) -> float:
        return self.now

    def gettimeout(self) -> float | None:
        return self.timeout

    def settimeout(self, value: float | None) -> None:
        self.timeout = value

    def recv(self, _bufsize: int) -> bytes:
        wait = self.timeout if self.timeout is not None else 300.0
        limit = self.now + wait
        if self._idx < len(self.events) and self.events[self._idx][0] <= limit:
            event_time, line = self.events[self._idx]
            self._idx += 1
            self.now = max(self.now, event_time)
            return f"{line}\r\n".encode()
        self.now = limit
        raise TimeoutError


def _dcc_results_line(query_slug: str) -> str:
    return (
        f":SearchOok!bot@host PRIVMSG reader :"
        f'\x01DCC SEND "SearchOok_results_for__{query_slug}.txt.zip" 134744072 443 1024\x01'
    )


def test_wait_for_dcc_extends_deadline_on_matches_found(monkeypatch) -> None:
    """Matches reported just before 60s must extend the wait so the DCC offer is not lost."""
    import shelfmark.release_sources.irc.client as irc_client

    start = 1000.0
    sock = _ClockedSocket(
        [
            (
                start + 0.8,
                ':SearchOok!bot@host NOTICE reader :Your search for "1984 George Orwell" has been accepted.',
            ),
            (
                start + 57.8,
                ':SearchOok!bot@host NOTICE reader :Your search for "1984 George Orwell" returned 198 matches.',
            ),
            (start + 62.5, _dcc_results_line("1984_George_Orwell")),
        ],
        start=start,
    )
    monkeypatch.setattr(irc_client.time, "time", sock.time)

    client = IRCClient(nick="reader", server="irc.example.test", port=6697)
    client.online_servers = {"SearchOok"}
    client._socket = sock
    client._connected = True

    offer = client.wait_for_dcc(
        timeout=60.0,
        result_type=True,
        expected_query="1984 George Orwell",
    )

    assert offer is not None
    assert "1984_George_Orwell" in offer.filename
    assert client.last_wait_accepted is True
    assert client.last_wait_timed_out is False


def test_wait_for_dcc_extends_deadline_after_search_accepted(monkeypatch) -> None:
    """An accepted search that takes over 60s to report matches still completes."""
    import shelfmark.release_sources.irc.client as irc_client

    start = 1000.0
    sock = _ClockedSocket(
        [
            (
                start + 7.0,
                ':SearchOok!bot@host NOTICE reader :Your search for "1984 Orwell" has been accepted.',
            ),
            (
                start + 75.0,
                ':SearchOok!bot@host NOTICE reader :Your search for "1984 Orwell" returned 147 matches.',
            ),
            (start + 78.0, _dcc_results_line("1984_Orwell")),
        ],
        start=start,
    )
    monkeypatch.setattr(irc_client.time, "time", sock.time)

    client = IRCClient(nick="reader", server="irc.example.test", port=6697)
    client.online_servers = {"SearchOok"}
    client._socket = sock
    client._connected = True

    offer = client.wait_for_dcc(
        timeout=60.0,
        result_type=True,
        expected_query="1984 Orwell",
    )

    assert offer is not None
    assert "1984_Orwell" in offer.filename
    assert client.last_wait_accepted is True
    assert client.last_wait_timed_out is False


def test_wait_for_dcc_records_accepted_when_extended_wait_still_times_out(monkeypatch) -> None:
    """If the bot accepts but never sends results, the wait still terminates and flags accepted."""
    import shelfmark.release_sources.irc.client as irc_client

    start = 1000.0
    sock = _ClockedSocket(
        [
            (
                start + 5.0,
                ':SearchOok!bot@host NOTICE reader :Your search for "1984 Orwell" has been accepted.',
            ),
        ],
        start=start,
    )
    monkeypatch.setattr(irc_client.time, "time", sock.time)

    client = IRCClient(nick="reader", server="irc.example.test", port=6697)
    client.online_servers = {"SearchOok"}
    client._socket = sock
    client._connected = True

    offer = client.wait_for_dcc(
        timeout=60.0,
        result_type=True,
        expected_query="1984 Orwell",
    )

    assert offer is None
    assert client.last_wait_timed_out is True
    assert client.last_wait_accepted is True
    assert "1984 Orwell" in client._stale_queries
    # Waited past the initial 60s window, but still bounded.
    assert 60.0 < sock.now - start <= 180.0


def test_wait_for_dcc_ignores_stale_progress_notices(monkeypatch) -> None:
    """A late acceptance notice for an earlier timed-out query must not extend this search."""
    import shelfmark.release_sources.irc.client as irc_client

    start = 1000.0
    sock = _ClockedSocket(
        [
            (
                start + 5.0,
                ':SearchOok!bot@host NOTICE reader :Your search for "Old Query" has been accepted.',
            ),
            (
                start + 10.0,
                ':SearchOok!bot@host NOTICE reader :Your search for "Old Query" returned 42 matches.',
            ),
        ],
        start=start,
    )
    monkeypatch.setattr(irc_client.time, "time", sock.time)

    client = IRCClient(nick="reader", server="irc.example.test", port=6697)
    client.online_servers = {"SearchOok"}
    client._stale_queries.add("Old Query")
    client._socket = sock
    client._connected = True

    offer = client.wait_for_dcc(
        timeout=60.0,
        result_type=True,
        expected_query="New Query",
    )

    assert offer is None
    assert client.last_wait_timed_out is True
    assert client.last_wait_accepted is False
    assert sock.now - start == pytest.approx(60.0, abs=0.1)


def test_wait_for_dcc_extension_respects_active_search_deadline() -> None:
    """Extending on SEARCH_ACCEPTED must never outlive the outer search_deadline."""
    from shelfmark.core import search_deadline

    class _AcceptedThenSilentSocket(_SilentSocket):
        def __init__(self) -> None:
            super().__init__()
            self._sent_accepted = False

        def recv(self, bufsize: int) -> bytes:
            if not self._sent_accepted:
                self._sent_accepted = True
                return (
                    b':SearchOok!bot@host NOTICE reader :Your search for "T" has been accepted.\r\n'
                )
            return super().recv(bufsize)

    client = IRCClient(nick="reader", server="irc.example.test", port=6697)
    client._socket = _AcceptedThenSilentSocket()
    client._connected = True

    started = time.monotonic()
    with search_deadline.search_deadline(0.25):
        offer = client.wait_for_dcc(timeout=0.2, result_type=True, expected_query="T")
    elapsed = time.monotonic() - started

    assert offer is None
    assert client.last_wait_accepted is True
    assert client.last_wait_timed_out is True
    assert elapsed < 0.6
