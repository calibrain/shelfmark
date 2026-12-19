from unittest.mock import MagicMock

import pytest

from shelfmark.release_sources.irc.connection_manager import IRCConnectionManager


@pytest.fixture
def manager():
    IRCConnectionManager._instance = None
    connection_manager = IRCConnectionManager()
    yield connection_manager
    connection_manager._running = False
    IRCConnectionManager._instance = None


def test_cleanup_idle_connections_tolerates_disconnect_error(manager):
    client = MagicMock()
    client.disconnect.side_effect = OSError("socket closed")
    key = manager._connection_key("irc.example.com", 6697, "reader")

    manager._connections[key] = client
    manager._last_used[key] = 0
    manager._channels[key] = "#books"

    manager._cleanup_idle_connections()

    assert key not in manager._connections
    client.disconnect.assert_called_once()


def test_get_connection_clears_connecting_flag_on_failure(manager, monkeypatch):
    class FailingIRCClient:
        def __init__(self, nick, server, port, *, use_tls):
            self.nick = nick
            self.server = server
            self.port = port

        def connect(self):
            raise RuntimeError("connect failed")

    monkeypatch.setattr(
        "shelfmark.release_sources.irc.connection_manager.IRCClient",
        FailingIRCClient,
    )

    with pytest.raises(RuntimeError, match="connect failed"):
        manager.get_connection(
            server="irc.example.com",
            port=6697,
            nick="reader",
            use_tls=True,
            channel="books",
        )

    key = manager._connection_key("irc.example.com", 6697, "reader")
    assert key not in manager._connecting


def test_close_connection_tolerates_disconnect_error(manager):
    client = MagicMock()
    client.server = "irc.example.com"
    client.port = 6697
    client.nick = "reader"
    client.disconnect.side_effect = RuntimeError("disconnect failed")
    key = manager._connection_key(client.server, client.port, client.nick)

    manager._connections[key] = client
    manager._last_used[key] = 1.0
    manager._channels[key] = "#books"

    manager.close_connection(client)

    assert key not in manager._connections
    client.disconnect.assert_called_once()


class _JoiningIRCClient:
    """Connects and joins at once, logging each step to `events`."""

    def __init__(self, events, nick, server, port, *, use_tls):
        self.events = events
        self.nick = nick
        self.server = server
        self.port = port
        self.is_connected = False

    def connect(self):
        self.events.append("connect")
        self.is_connected = True

    def join_channel(self, channel):
        self.events.append(f"join #{channel}")


@pytest.fixture
def joining(manager, monkeypatch):
    """The manager with a fake client and clock; returns the event log and a config dict."""
    events: list[str] = []
    settings: dict[str, object] = {}
    module = "shelfmark.release_sources.irc.connection_manager"
    monkeypatch.setattr(
        f"{module}.IRCClient",
        lambda *args, **kwargs: _JoiningIRCClient(events, *args, **kwargs),
    )
    monkeypatch.setattr(f"{module}.time.sleep", lambda s: events.append(f"sleep {s:g}"))
    monkeypatch.setattr(
        f"{module}.config.get", lambda key, default=None: settings.get(key, default)
    )
    return events, settings


def _get(manager, channel="ebooks"):
    return manager.get_connection(
        server="irc.example.com", port=6697, nick="reader", use_tls=True, channel=channel
    )


def test_a_new_connection_waits_after_joining_before_it_is_used(manager, joining):
    """irchighway's search bot ignores a nick that joined moments ago (#1883)."""
    events, _settings = joining

    _get(manager)

    assert events == ["connect", "join #ebooks", "sleep 8"]


def test_a_reused_connection_in_the_same_channel_does_not_wait(manager, joining):
    events, _settings = joining
    first = _get(manager)
    events.clear()

    assert _get(manager) is first
    assert events == []


def test_switching_channel_on_a_reused_connection_waits_after_the_join(manager, joining):
    events, _settings = joining
    first = _get(manager)
    events.clear()

    assert _get(manager, channel="bookz") is first
    assert events == ["join #bookz", "sleep 8"]


def test_the_join_wait_follows_the_setting(manager, joining):
    events, settings = joining
    settings["IRC_JOIN_DELAY"] = 0

    _get(manager)

    assert events == ["connect", "join #ebooks"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (5, 5.0),
        ("12", 12.0),
        (0, 0.0),
        (-3, 0.0),
        (600, 60.0),
        ("soon", 8.0),
        ("nan", 8.0),
        (None, 8.0),
        (True, 8.0),
    ],
)
def test_join_delay_setting_is_read_defensively(monkeypatch, value, expected):
    from shelfmark.release_sources.irc import connection_manager as module

    monkeypatch.setattr(module.config, "get", lambda _key, _default=None: value)

    assert module.join_delay_seconds() == expected
