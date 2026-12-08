"""DCC SEND receivers acknowledge what they have read, or ack-paced senders stall."""

import socket
import threading

from shelfmark.release_sources.irc import dcc
from shelfmark.release_sources.irc.dcc import DCCOffer, download_dcc

PAYLOAD = (bytes(range(256)) * 19532)[:5_000_000]
# Bytes an iroffer-style bot sends past the last acknowledgement before it waits for one.
WINDOW = 2 * 1024 * 1024


def _ack_paced_sender(server: socket.socket) -> None:
    """Send PAYLOAD no more than WINDOW bytes ahead of the receiver's last acknowledgement.

    Like those bots, hang up when no acknowledgement arrives for 2 seconds.
    """
    conn, _ = server.accept()
    conn.settimeout(2)
    sent = acked = 0
    pending = b""
    with conn:
        try:
            while acked < len(PAYLOAD):
                if sent < len(PAYLOAD) and sent - acked < WINDOW:
                    sent += conn.send(PAYLOAD[sent : min(sent + 65536, acked + WINDOW)])
                    continue
                data = conn.recv(4096)
                if not data:
                    return
                pending += data
                whole = len(pending) // 4 * 4
                if whole:
                    acked = int.from_bytes(pending[whole - 4 : whole], "big")
                    pending = pending[whole:]
        except OSError:
            return


def test_download_dcc_acknowledges_so_ack_paced_senders_finish(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(dcc, "validate_dcc_endpoint", lambda _offer: None)  # the sender is local
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    sender = threading.Thread(target=_ack_paced_sender, args=(server,), daemon=True)
    sender.start()
    offer = DCCOffer(
        filename="book.epub", ip="127.0.0.1", port=server.getsockname()[1], size=len(PAYLOAD)
    )

    try:
        download_dcc(offer, tmp_path / "book.epub", timeout=5.0)
    finally:
        server.close()
    sender.join(timeout=5)

    assert (tmp_path / "book.epub").read_bytes() == PAYLOAD
