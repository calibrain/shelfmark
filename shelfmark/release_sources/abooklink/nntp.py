"""Minimal NNTP header search and NZB builder for abook.link releases.

abook.link posts carry a search string in their Usenet subjects but issue no
NZB: after unlocking a post, the NZB has to be assembled from the article
headers in the newsgroup around the post's date. Only header commands are used
(GROUP, XHDR Date, XOVER).
"""

from __future__ import annotations

import contextlib
import re
import socket
import ssl
import time

# Only serializes NZB XML (never parses untrusted input), so stdlib ET is safe here.
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.header import decode_header
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

from shelfmark.core.logger import setup_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

logger = setup_logger(__name__)

DEFAULT_NEWSGROUP = "alt.binaries.mp3.abooks"
DEFAULT_PORT = 563
XOVER_CHUNK = 25000
DATE_PROBE_LIMIT = 50
DATE_PROBE_WIDTHS = (DATE_PROBE_LIMIT, 1_000, 25_000)
# Article numbers are arrival-ordered, not Date-ordered (RFC 5537), so after a
# binary search on Date, validate the boundary against nearby out-of-order dates.
BOUNDARY_VALIDATION_PROBES = 10
BOUNDARY_MAX_EXTEND_ARTICLES = 2000
# Log when a date window is wider than this; the scan still proceeds in O(1)
# XOVER_CHUNK requests, bounded by the deadline and cancellation checks.
LARGE_SCAN_ARTICLES = 150_000
SEARCH_TIMEOUT_SECONDS = 300.0
# Total NNTP connections used for large date-window scans (main + extras).
# Extra connections are optional; the scan falls back to one if they cannot open.
SEARCH_CONNECTIONS = 3
# (days before createdAt, days after createdAt) windows tried in order.
DATE_WINDOWS = ((1, 1), (5, 2))

SEGMENT_RE = re.compile(r"[\(\[](\d+)/(\d+)[\)\]]")


class NntpError(Exception):
    """NNTP connection or protocol failure."""


class NntpCancelledError(NntpError):
    """The header search was cancelled by the user."""


def _abort_check(
    deadline: float | None,
    cancel_check: Callable[[], bool] | None,
) -> None:
    """Raise when the deadline has passed or the caller asked to cancel."""
    if cancel_check is not None and cancel_check():
        msg = "Usenet header search cancelled"
        raise NntpCancelledError(msg)
    if deadline is not None and time.monotonic() > deadline:
        msg = "Usenet header search timed out"
        raise NntpError(msg)


def parse_iso_date(value: object) -> datetime | None:
    """Parse an API timestamp (e.g. 2026-12-01T12:00:00Z) to an aware UTC datetime."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _decode_mime(text: str) -> str:
    """Decode an RFC 2047 encoded header without failing on bad input."""
    try:
        parts = decode_header(text)
    except Exception:  # noqa: BLE001 - fall back to the raw header text
        return text
    out: list[str] = []
    for content, charset in parts:
        if isinstance(content, bytes):
            try:
                out.append(content.decode(charset or "utf-8", errors="replace"))
            except LookupError, ValueError:
                # Unknown or malformed charset: decode the bytes as UTF-8.
                out.append(content.decode("utf-8", errors="replace"))
        else:
            out.append(content)
    return "".join(out)


def validate_credentials(username: str, password: str) -> None:
    """Reject credentials that would break an NNTP command line."""
    for value, label in ((username, "username"), (password, "password")):
        if "\r" in value or "\n" in value:
            msg = f"NNTP {label} contains a line break"
            raise NntpError(msg)


def validate_group(group: str) -> str:
    """Return a validated newsgroup name (no whitespace or control characters)."""
    cleaned = str(group or "").strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        msg = f"Invalid newsgroup name: {group!r}"
        raise NntpError(msg)
    return cleaned


class NntpConnection:
    """Synchronous NNTP client: connect, select group, XHDR Date, XOVER."""

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        *,
        use_ssl: bool = True,
        username: str = "",
        password: str = "",
        timeout: float = 25.0,
        deadline: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> None:
        """Connect and authenticate to the news server."""
        host = str(host or "").strip()
        if not host:
            msg = "NNTP server host is not configured"
            raise NntpError(msg)
        username = str(username or "")
        password = str(password or "")
        validate_credentials(username, password)
        self.host = host
        self.sock: socket.socket | None = None
        self._buffer = b""
        self._timeout = float(timeout)
        self._closed = False
        _abort_check(deadline, cancel_check)
        connect_timeout = self._timeout
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _abort_check(deadline, cancel_check)
            connect_timeout = min(connect_timeout, max(0.01, remaining))
        try:
            raw_sock = socket.create_connection((host, int(port)), timeout=connect_timeout)
        except OSError as exc:
            msg = f"Could not connect to NNTP server {host}:{port}: {exc}"
            raise NntpError(msg) from exc
        self.sock = raw_sock
        try:
            _abort_check(deadline, cancel_check)
            if use_ssl:
                try:
                    context = ssl.create_default_context()
                    self.sock = context.wrap_socket(raw_sock, server_hostname=host)
                except ssl.SSLError as exc:
                    msg = f"TLS handshake with {host} failed: {exc}"
                    raise NntpError(msg) from exc
            _abort_check(deadline, cancel_check)
            socket_timeout = self._timeout
            if deadline is not None:
                socket_timeout = min(socket_timeout, max(0.01, deadline - time.monotonic()))
            self.sock.settimeout(socket_timeout)
            self._start_session(
                host,
                username,
                password,
                deadline=deadline,
                cancel_check=cancel_check,
            )
        except NntpError:
            self.close()
            raise
        except OSError as exc:
            self.close()
            msg = f"NNTP connection to {host}:{port} failed: {exc}"
            raise NntpError(msg) from exc

    def _start_session(
        self,
        host: str,
        username: str,
        password: str,
        *,
        deadline: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> None:
        """Read the greeting and authenticate (raises NntpError on failure)."""
        greeting = self._read_line(deadline=deadline, cancel_check=cancel_check)
        if not greeting.startswith(("200", "201")):
            msg = f"Unexpected NNTP greeting from {host}: {greeting[:80]}"
            raise NntpError(msg)
        if username:
            response = self._cmd(
                f"AUTHINFO USER {username}",
                deadline=deadline,
                cancel_check=cancel_check,
            )
            if response.startswith("281"):
                # RFC 4643: username-only authentication succeeded, no PASS needed.
                return
            if not response.startswith("381"):
                msg = f"Unexpected NNTP AUTHINFO USER response: {response[:3]}"
                raise NntpError(msg)
            if not password:
                msg = "NNTP server requested a password but none was configured"
                raise NntpError(msg)
            response = self._cmd(
                f"AUTHINFO PASS {password}",
                deadline=deadline,
                cancel_check=cancel_check,
            )
            if not response.startswith("281"):
                msg = f"Unexpected NNTP AUTHINFO PASS response: {response[:3]}"
                raise NntpError(msg)

    # -- low level ---------------------------------------------------------
    def _read_line(
        self,
        *,
        deadline: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> str:
        """Read one response line, bounding socket waits by timeout/deadline/cancel."""
        op_deadline = time.monotonic() + self._timeout
        while True:
            _abort_check(deadline, cancel_check)
            if time.monotonic() >= op_deadline:
                msg = "NNTP read timed out"
                raise NntpError(msg)
            newline = self._buffer.find(b"\n")
            if newline != -1:
                raw = self._buffer[: newline + 1]
                self._buffer = self._buffer[newline + 1 :]
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line == "":
                    msg = "Connection closed by NNTP server"
                    raise NntpError(msg)
                return line
            if self.sock is None:
                msg = "NNTP connection is not open"
                raise NntpError(msg)
            now = time.monotonic()
            wait_timeout = max(0.01, op_deadline - now)
            if deadline is not None:
                remaining = deadline - now
                if remaining <= 0:
                    _abort_check(deadline, cancel_check)
                wait_timeout = min(wait_timeout, remaining)
            if cancel_check is not None:
                wait_timeout = min(wait_timeout, 1.0)
            self.sock.settimeout(max(0.01, wait_timeout))
            try:
                chunk = self.sock.recv(65536)
            except TimeoutError as exc:
                if deadline is not None and time.monotonic() >= deadline:
                    msg = "Usenet header search timed out"
                    raise NntpError(msg) from exc
                if time.monotonic() >= op_deadline:
                    msg = f"NNTP read failed: {exc.__class__.__name__}"
                    raise NntpError(msg) from exc
                continue
            except OSError as exc:
                msg = f"NNTP read failed: {exc.__class__.__name__}"
                raise NntpError(msg) from exc
            if not chunk:
                msg = "Connection closed by NNTP server"
                raise NntpError(msg)
            self._buffer += chunk

    def _cmd(
        self,
        command: str,
        *,
        allowed_codes: tuple[str, ...] = (),
        expected_codes: tuple[str, ...] = (),
        deadline: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> str:
        """Send a command and return the first response line (raises on unexpected replies)."""
        if self.sock is None:
            msg = "NNTP connection is not open"
            raise NntpError(msg)
        _abort_check(deadline, cancel_check)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            self.sock.settimeout(max(0.01, min(self._timeout, max(0.01, remaining))))
        try:
            self.sock.sendall((command + chr(13) + chr(10)).encode("utf-8"))
        except OSError as exc:
            msg = f"NNTP send failed: {exc.__class__.__name__}"
            raise NntpError(msg) from exc
        _abort_check(deadline, cancel_check)
        resp = self._read_line(deadline=deadline, cancel_check=cancel_check)
        auth_command = command.startswith(("AUTHINFO USER ", "AUTHINFO PASS "))
        safe = f"AUTHINFO {command.split(' ', 2)[1]} ***" if auth_command else command
        # Authentication replies can echo the submitted credential; retain only the code.
        response_detail = resp[:3] if auth_command else resp[:120]
        if resp.startswith(("4", "5")):
            if resp[:3] in allowed_codes:
                return resp
            msg = f"NNTP rejected '{safe}': {response_detail}"
            raise NntpError(msg)
        if expected_codes and resp[:3] not in expected_codes:
            msg = f"Unexpected NNTP response for '{safe}': {response_detail}"
            raise NntpError(msg)
        return resp

    def _read_multiline(
        self,
        *,
        deadline: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> list[str]:
        """Read a dot-terminated block of lines."""
        lines: list[str] = []
        while True:
            line = self._read_line(deadline=deadline, cancel_check=cancel_check)
            if line == ".":
                break
            if line.startswith(".."):
                line = line[1:]
            lines.append(line)
        return lines

    # -- commands ----------------------------------------------------------
    def select_group(
        self,
        group: str,
        *,
        cancel_check: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> tuple[int, int, int]:
        """Select a newsgroup; returns (count, first, last) article numbers."""
        group = validate_group(group)
        resp = self._cmd(
            f"GROUP {group}",
            expected_codes=("211",),
            deadline=deadline,
            cancel_check=cancel_check,
        )
        parts = resp.split()
        if len(parts) < 4 or not all(part.isdigit() for part in parts[1:4]):
            msg = f"Unexpected GROUP response for {group}: {resp[:80]}"
            raise NntpError(msg)
        return int(parts[1]), int(parts[2]), int(parts[3])

    def article_date(
        self,
        article_id: int,
        *,
        cancel_check: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> datetime | None:
        """The Date header of one article, or None when the article is absent.

        Timeouts, disconnects and cancellation propagate so a late reply is never
        matched to the next command on this connection.
        """
        resp = self._cmd(
            f"XHDR Date {article_id}-{article_id}",
            allowed_codes=("420", "423", "430"),
            expected_codes=("221", "224"),
            deadline=deadline,
            cancel_check=cancel_check,
        )
        if resp[:3] in ("420", "423", "430"):
            return None
        lines = self._read_multiline(deadline=deadline, cancel_check=cancel_check)
        if not lines or " " not in lines[0]:
            return None
        return _parse_header_datetime(lines[0].split(" ", 1)[1])

    def first_article_date_in_range(
        self,
        start_id: int,
        end_id: int,
        *,
        cancel_check: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> tuple[int, datetime] | None:
        """First readable ``(article_id, Date)`` in a range, using one XHDR Range query."""
        if start_id > end_id:
            return None
        resp = self._cmd(
            f"XHDR Date {start_id}-{end_id}",
            allowed_codes=("420", "423", "430"),
            expected_codes=("221", "224"),
            deadline=deadline,
            cancel_check=cancel_check,
        )
        if resp[:3] in ("420", "423", "430"):
            return None
        lines = self._read_multiline(deadline=deadline, cancel_check=cancel_check)
        for line in lines:
            parts = line.split(" ", 1)
            if len(parts) < 2 or not parts[0].isdigit():
                continue
            dt = _parse_header_datetime(parts[1])
            if dt is not None:
                return int(parts[0]), dt
        return None

    def xover(
        self,
        start_id: int,
        end_id: int,
        *,
        cancel_check: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> Iterator[dict]:
        """Yield header dicts for an article-number range."""
        response = self._cmd(
            f"XOVER {start_id}-{end_id}",
            allowed_codes=("420", "423"),
            expected_codes=("224",),
            deadline=deadline,
            cancel_check=cancel_check,
        )
        if response[:3] in ("420", "423"):
            # RFC 2980/3977: an empty range returns 420/423 rather than 224 + no lines.
            return
        while True:
            _abort_check(deadline, cancel_check)
            line = self._read_line(deadline=deadline, cancel_check=cancel_check)
            if line == ".":
                break
            if line.startswith(".."):
                line = line[1:]
            cols = line.split("\t")
            if len(cols) < 8:
                continue
            try:
                num = int(cols[0])
            except ValueError:
                continue
            yield {
                "num": num,
                "subject": _decode_mime(cols[1]),
                "poster": _decode_mime(cols[2]),
                "date": cols[3],
                "msg_id": cols[4].strip("<>").strip(),
                "bytes": int(cols[6]) if cols[6].isdigit() else 0,
            }

    def close(self) -> None:
        """Send QUIT (briefly) and close the socket."""
        if self.sock is not None and not self._closed:
            self._closed = True
            with contextlib.suppress(NntpError, OSError):
                self._timeout = 2.0
                self.sock.settimeout(2.0)
                self._cmd("QUIT")
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.close()


def _probe_article_date(
    conn: NntpConnection,
    start_id: int,
    high: int,
    *,
    cancel_check: Callable[[], bool] | None,
    deadline: float | None,
) -> tuple[int, datetime] | None:
    """First article at/after ``start_id`` with a readable Date header.

    Uses widening XHDR Date range queries: NNTP servers omit missing articles from
    range replies, so a retention gap no longer turns into a chain of 50 single
    probes (and a gap at a binary-search midpoint does not collapse the scan range).
    """
    last_end = start_id - 1
    for width in DATE_PROBE_WIDTHS:
        end_id = min(high, start_id + width - 1)
        if end_id <= last_end:
            continue
        _abort_check(deadline, cancel_check)
        probed = conn.first_article_date_in_range(
            start_id, end_id, cancel_check=cancel_check, deadline=deadline
        )
        if probed is not None:
            return probed
        last_end = end_id
        if end_id >= high:
            break
    return None


def _find_boundary(
    conn: NntpConnection,
    low: int,
    high: int,
    target: datetime,
    *,
    want_upper: bool,
    cancel_check: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> int | None:
    """Binary search for a date boundary, tolerating unreadable (missing) articles.

    With ``want_upper`` the largest id with Date <= target is returned, otherwise the
    smallest id with Date >= target. An interval with no readable date stops the
    search with whatever boundary was already established; only a search that never
    read any date at all raises (XHDR Date unsupported), so sparse retention never
    discards a valid bound or falls back into scanning the whole group.
    """
    result: int | None = None
    saw_date = False
    search_low = low
    search_high = high
    while low <= high:
        _abort_check(deadline, cancel_check)
        mid = (low + high) // 2
        probed = _probe_article_date(conn, mid, high, cancel_check=cancel_check, deadline=deadline)
        if probed is None and not saw_date:
            # Before any date has been read, check the low edge once so a gap at the
            # midpoint does not hide an entirely readable start of the interval.
            probed = _probe_article_date(
                conn, low, high, cancel_check=cancel_check, deadline=deadline
            )
        if probed is None and not saw_date:
            # Large retention gaps can cover both the midpoint and low-edge probe.
            # Check the opposite edge before declaring XHDR Date unsupported.
            probe_start = max(low, high - DATE_PROBE_LIMIT + 1)
            probed = _probe_article_date(
                conn, probe_start, high, cancel_check=cancel_check, deadline=deadline
            )
        if probed is None:
            # The probe block is missing (retention gap). Keep a conservative bound
            # covering the remaining interval and stop: probing from ``low`` on every
            # pass would advance one retained article per pass and make a gap O(prefix).
            if want_upper:
                result = max(result, high) if result is not None else high
            else:
                result = min(result, low) if result is not None else low
            break
        mid, dt = probed
        saw_date = True
        if want_upper:
            if dt <= target:
                result = mid
                low = mid + 1
            else:
                high = mid - 1
        elif dt >= target:
            result = mid
            high = mid - 1
        else:
            low = mid + 1
    if not saw_date:
        msg = "News server returned no article dates - XHDR Date may be unsupported"
        raise NntpError(msg)
    return _widen_boundary_for_disorder(
        conn,
        result,
        search_low=search_low,
        search_high=search_high,
        target=target,
        want_upper=want_upper,
        cancel_check=cancel_check,
        deadline=deadline,
    )


def _widen_boundary_for_disorder(
    conn: NntpConnection,
    result: int | None,
    *,
    search_low: int,
    search_high: int,
    target: datetime,
    want_upper: bool,
    cancel_check: Callable[[], bool] | None,
    deadline: float | None,
) -> int | None:
    """Widen a binary-searched boundary over nearby out-of-order Date headers.

    Article numbers follow arrival order while ``Date`` records composition time, so a
    neighbour can carry a date outside the window and skew the binary search. Probe a
    bounded window past the boundary and pull it out to include any article whose Date
    still belongs to the request. Costs at most a few extra ``XHDR Date`` probes.
    """
    if want_upper:
        if result is None:
            best: int | None = None
            for offset in range(BOUNDARY_VALIDATION_PROBES):
                article_id = search_low + offset
                if article_id > search_high:
                    break
                _abort_check(deadline, cancel_check)
                dt = conn.article_date(article_id, cancel_check=cancel_check, deadline=deadline)
                if dt is not None and dt <= target:
                    best = article_id
            if best is None:
                return None
            result = best
        extended = 0
        while extended < BOUNDARY_MAX_EXTEND_ARTICLES:
            found: int | None = None
            for offset in range(1, BOUNDARY_VALIDATION_PROBES + 1):
                article_id = result + offset
                if article_id > search_high:
                    break
                _abort_check(deadline, cancel_check)
                dt = conn.article_date(article_id, cancel_check=cancel_check, deadline=deadline)
                if dt is not None and dt <= target:
                    found = article_id
            if found is None:
                break
            extended += found - result
            result = found
        return result

    if result is None:
        best = None
        for offset in range(BOUNDARY_VALIDATION_PROBES):
            article_id = search_high - offset
            if article_id < search_low:
                break
            _abort_check(deadline, cancel_check)
            dt = conn.article_date(article_id, cancel_check=cancel_check, deadline=deadline)
            if dt is not None and dt >= target:
                best = article_id
        if best is None:
            return None
        result = best
    extended = 0
    while extended < BOUNDARY_MAX_EXTEND_ARTICLES:
        found = None
        for offset in range(1, BOUNDARY_VALIDATION_PROBES + 1):
            article_id = result - offset
            if article_id < search_low:
                break
            _abort_check(deadline, cancel_check)
            dt = conn.article_date(article_id, cancel_check=cancel_check, deadline=deadline)
            if dt is not None and dt >= target:
                found = article_id
        if found is None:
            break
        extended += result - found
        result = found
    return result


def _first_article_on_or_after(
    conn: NntpConnection,
    low: int,
    high: int,
    target: datetime,
    *,
    cancel_check: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> int | None:
    """Smallest article id whose Date is >= target; None when none can be found."""
    return _find_boundary(
        conn,
        low,
        high,
        target,
        want_upper=False,
        cancel_check=cancel_check,
        deadline=deadline,
    )


def _last_article_on_or_before(
    conn: NntpConnection,
    low: int,
    high: int,
    target: datetime,
    *,
    cancel_check: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> int | None:
    """Largest article id whose Date is <= target; None when none can be found."""
    return _find_boundary(
        conn,
        low,
        high,
        target,
        want_upper=True,
        cancel_check=cancel_check,
        deadline=deadline,
    )


def _parse_header_datetime(value: object) -> datetime | None:
    """Parse an XOVER Date column into an aware UTC datetime."""
    try:
        dt = parsedate_to_datetime(str(value))
    except TypeError, ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _segment_in_window(segment: dict, start_dt: datetime, end_dt: datetime) -> bool:
    """Whether a grouped header segment's Date falls inside the search window."""
    dt = _parse_header_datetime(segment.get("date"))
    return dt is not None and start_dt <= dt <= end_dt


def _segment_match(subject: str) -> re.Match[str] | None:
    """The (part/total) marker of a subject, preferring the one after yEnc."""
    yenc = re.search(r"yEnc\s*[\(\[](\d+)/(\d+)[\)\]]", subject, re.IGNORECASE)
    if yenc:
        inner = SEGMENT_RE.search(subject, yenc.start())
        if inner:
            return inner
    matches = list(SEGMENT_RE.finditer(subject))
    return matches[-1] if matches else None


def clean_base_subject(subject: str) -> str:
    """Strip the trailing (n/m) segment marker so parts group into one file."""
    match = _segment_match(subject)
    cleaned = subject[: match.start()] + subject[match.end() :] if match else subject
    return re.sub(r"\s+", " ", cleaned).strip()


def extract_segment_num(subject: str) -> tuple[int, int]:
    """Return (part, total) from a subject, defaulting to (1, 1)."""
    match = _segment_match(subject)
    if match:
        return int(match.group(1)), int(match.group(2))
    return 1, 1


_ABOOK_SEARCH_PREFIX_RE = re.compile(
    r"^abook\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\s*-\s*(.+)$",
    re.IGNORECASE,
)


def derive_queries(search_string: str) -> list[str]:
    """Candidate literal queries for an unlock's searchString.

    Current unlock strings are often just a token, but older posts use an
    ``abook.<domain> - <payload>`` announcement form (for example
    ``abook.ws - TOKEN``); Usenet subjects may wrap the payload in quotes or
    append an archive extension. Try the exact string first, then the payload
    without the abook domain prefix and surrounding quotes.
    """
    value = (search_string or "").strip()
    candidates = [value] if value else []
    match = _ABOOK_SEARCH_PREFIX_RE.match(value)
    if match:
        tail = match.group(1).strip().strip("\"'").strip()
        if tail and len(tail) >= 6 and tail not in candidates:
            candidates.append(tail)
    return candidates


def _is_complete_entry(entry: dict) -> bool:
    """True when a file group has exactly one valid segment for every part."""
    total = entry.get("expected_parts")
    segments = entry.get("segments") or []
    if not isinstance(total, int) or total < 1 or not segments:
        return False
    if not entry.get("parts_consistent", True):
        return False
    parts = [seg.get("part") for seg in segments]
    if len(parts) != total or sorted(parts) != list(range(1, total + 1)):
        return False
    for seg in segments:
        msg_id = str(seg.get("msg_id") or "").strip()
        size = seg.get("bytes")
        if not msg_id or not isinstance(size, int) or size <= 0:
            return False
    entry["total_bytes"] = sum(seg["bytes"] for seg in segments)
    return True


@dataclass(frozen=True, slots=True)
class HeaderScanResult:
    """Complete matching file groups plus how many matching groups were incomplete."""

    complete: list[dict]
    incomplete: int


@dataclass(frozen=True, slots=True)
class ReleaseSearch:
    """Result of a date-window search: complete file groups and omitted count."""

    files: list[dict]
    incomplete: int


def _consume_header_chunk(
    headers: Iterable[dict],
    grouped: dict[tuple[str, str], dict],
    pattern: re.Pattern[str],
    start_dt: datetime,
    end_dt: datetime,
    *,
    scan_to_group_end: bool,
) -> tuple[bool, bool]:
    """Merge one XOVER chunk into ``grouped``; return chunk date flags."""
    chunk_has_date = False
    chunk_all_past_end = True
    for hdr in headers:
        header_dt = None
        if scan_to_group_end:
            header_dt = _parse_header_datetime(hdr["date"])
            if header_dt is not None:
                chunk_has_date = True
                if header_dt <= end_dt:
                    chunk_all_past_end = False
        if not pattern.search(hdr["subject"]):
            continue
        if not scan_to_group_end:
            header_dt = _parse_header_datetime(hdr["date"])
        if header_dt is not None and not start_dt <= header_dt <= end_dt:
            # Never let an out-of-window segment satisfy a missing part of a
            # current upload.
            continue
        if not hdr["msg_id"] or hdr["bytes"] <= 0:
            continue
        base_subject = clean_base_subject(hdr["subject"])
        part_num, total_parts = extract_segment_num(hdr["subject"])
        if total_parts < 1 or not 1 <= part_num <= total_parts:
            continue
        key = (base_subject, hdr["poster"])
        entry = grouped.get(key)
        if entry is None:
            timestamp = header_dt.timestamp() if header_dt is not None else 0
            entry = grouped[key] = {
                "poster": hdr["poster"],
                "timestamp": timestamp,
                "date_str": hdr["date"],
                "sample_subject": hdr["subject"],
                "total_bytes": 0,
                "expected_parts": total_parts,
                "parts_consistent": True,
                "segments": [],
            }
        segment = {
            "part": part_num,
            "bytes": hdr["bytes"],
            "msg_id": hdr["msg_id"],
            "date": hdr["date"],
            "total_parts": total_parts,
        }
        same_part = [existing for existing in entry["segments"] if existing["part"] == part_num]
        new_in_window = header_dt is not None and start_dt <= header_dt <= end_dt
        if not same_part:
            entry["segments"].append(segment)
        elif new_in_window:
            if any(_segment_in_window(existing, start_dt, end_dt) for existing in same_part):
                # Multiple in-window candidates for one part stay ambiguous.
                entry["segments"].append(segment)
            else:
                # Drop every stale out-of-window duplicate for this part.
                entry["segments"] = [
                    existing for existing in entry["segments"] if existing["part"] != part_num
                ]
                entry["segments"].append(segment)
        elif any(_segment_in_window(existing, start_dt, end_dt) for existing in same_part):
            continue
        else:
            entry["segments"].append(segment)
    return chunk_has_date, chunk_all_past_end


def _fetch_chunk(
    conn: NntpConnection,
    chunk_start: int,
    chunk_end: int,
    *,
    cancel_check: Callable[[], bool] | None,
    deadline: float | None,
) -> list[dict]:
    """Read one XOVER chunk into memory so the main connection can stay ordered."""
    return list(conn.xover(chunk_start, chunk_end, cancel_check=cancel_check, deadline=deadline))


def _open_extra_connections(
    connection_factory: Callable[[], NntpConnection],
    group: str,
    count: int,
    *,
    cancel_check: Callable[[], bool] | None,
    deadline: float | None,
) -> list[NntpConnection]:
    """Open optional parallel connections; keep any that opened for safe fallback."""
    extras: list[NntpConnection] = []
    try:
        for _ in range(count):
            _abort_check(deadline, cancel_check)
            extra = connection_factory()
            try:
                extra.select_group(group, cancel_check=cancel_check, deadline=deadline)
            except BaseException:
                extra.close()
                raise
            extras.append(extra)
    except NntpCancelledError:
        for opened in extras:
            opened.close()
        raise
    except NntpError as exc:
        logger.warning(
            "abook.link: could not open another NNTP connection for parallel header scan "
            "(%s); using %d connection(s)",
            exc,
            1 + len(extras),
        )
        return extras
    except BaseException:
        for opened in extras:
            opened.close()
        raise
    return extras


def _consume_chunks_sequential(
    conn: NntpConnection,
    chunk_starts: list[int],
    range_end: int,
    grouped: dict[tuple[str, str], dict],
    pattern: re.Pattern[str],
    start_dt: datetime,
    end_dt: datetime,
    *,
    scan_to_group_end: bool,
    cancel_check: Callable[[], bool] | None,
    deadline: float | None,
) -> None:
    """Scan XOVER chunks in order on the main connection."""
    for chunk_start in chunk_starts:
        _abort_check(deadline, cancel_check)
        chunk_end = min(chunk_start + XOVER_CHUNK - 1, range_end)
        chunk_has_date, chunk_all_past_end = _consume_header_chunk(
            conn.xover(
                chunk_start,
                chunk_end,
                cancel_check=cancel_check,
                deadline=deadline,
            ),
            grouped,
            pattern,
            start_dt,
            end_dt,
            scan_to_group_end=scan_to_group_end,
        )
        if scan_to_group_end and chunk_has_date and chunk_all_past_end:
            break


def _find_boundaries_sequential(
    conn: NntpConnection,
    first_id: int,
    last_id: int,
    start_dt: datetime,
    end_dt: datetime,
    *,
    cancel_check: Callable[[], bool] | None,
    deadline: float | None,
) -> tuple[int | None, int | None]:
    """Find the date-window article bounds on one connection."""
    range_start = _first_article_on_or_after(
        conn, first_id, last_id, start_dt, cancel_check=cancel_check, deadline=deadline
    )
    if range_start is None:
        return None, None
    range_end = _last_article_on_or_before(
        conn, range_start, last_id, end_dt, cancel_check=cancel_check, deadline=deadline
    )
    return range_start, range_end


def _find_boundaries_parallel(
    conn: NntpConnection,
    extra_conn: NntpConnection,
    first_id: int,
    last_id: int,
    start_dt: datetime,
    end_dt: datetime,
    *,
    cancel_check: Callable[[], bool] | None,
    deadline: float | None,
) -> tuple[int | None, int | None]:
    """Find the lower and (possibly upper) article bounds concurrently."""
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="AbookDates") as executor:
        last_future = executor.submit(
            _last_article_on_or_before,
            extra_conn,
            first_id,
            last_id,
            end_dt,
            cancel_check=cancel_check,
            deadline=deadline,
        )
        range_start = _first_article_on_or_after(
            conn, first_id, last_id, start_dt, cancel_check=cancel_check, deadline=deadline
        )
        if range_start is None:
            last_future.cancel()
            return None, None
        return range_start, last_future.result()


def scan_headers(
    conn: NntpConnection,
    group: str,
    start_dt: datetime,
    end_dt: datetime,
    query: str,
    *,
    cancel_check: Callable[[], bool] | None = None,
    deadline: float | None = None,
    connection_factory: Callable[[], NntpConnection] | None = None,
) -> HeaderScanResult:
    """Scan one date window and report complete groups plus incomplete ones.

    ``connection_factory`` optionally supplies authenticated extra NNTP connections
    so date-boundary probes and large XOVER scans can run concurrently. Failures to
    use extra connections fall back to scanning on the main connection.
    """
    _abort_check(deadline, cancel_check)
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    _, first_id, last_id = conn.select_group(group, cancel_check=cancel_check, deadline=deadline)
    boundary_extras: list[NntpConnection] = []
    if connection_factory is not None:
        boundary_extras = _open_extra_connections(
            connection_factory,
            group,
            1,
            cancel_check=cancel_check,
            deadline=deadline,
        )
    try:
        if boundary_extras:
            try:
                range_start, range_end = _find_boundaries_parallel(
                    conn,
                    boundary_extras[0],
                    first_id,
                    last_id,
                    start_dt,
                    end_dt,
                    cancel_check=cancel_check,
                    deadline=deadline,
                )
            except NntpCancelledError:
                raise
            except NntpError as exc:
                logger.warning(
                    "abook.link: parallel date boundary lookup failed (%s); "
                    "retrying on the main connection",
                    exc,
                )
                range_start, range_end = _find_boundaries_sequential(
                    conn,
                    first_id,
                    last_id,
                    start_dt,
                    end_dt,
                    cancel_check=cancel_check,
                    deadline=deadline,
                )
        else:
            range_start, range_end = _find_boundaries_sequential(
                conn,
                first_id,
                last_id,
                start_dt,
                end_dt,
                cancel_check=cancel_check,
                deadline=deadline,
            )
    finally:
        for boundary_conn in boundary_extras:
            boundary_conn.close()
    if range_start is None:
        return HeaderScanResult(complete=[], incomplete=0)
    scan_to_group_end = range_end is None
    if scan_to_group_end:
        # A None upper bound may itself be caused by out-of-order Date headers
        # (RFC 5537 does not order Date by article number). Stream forward from the
        # lower bound and stop once a chunk's readable dates are all past end_dt.
        range_end = last_id
        logger.info(
            "abook.link: no upper date bound in %s; streaming forward until dates pass %s",
            group,
            end_dt.isoformat(),
        )
    elif range_end < range_start:
        return HeaderScanResult(complete=[], incomplete=0)
    span = range_end - range_start + 1
    if not scan_to_group_end and span > LARGE_SCAN_ARTICLES:
        logger.info(
            "abook.link: large header scan (%d articles) in %s; "
            "streaming in %d-article XOVER chunks",
            span,
            group,
            XOVER_CHUNK,
        )

    grouped: dict[tuple[str, str], dict] = {}
    chunk_starts = list(range(range_start, range_end + 1, XOVER_CHUNK))
    extra_connections: list[NntpConnection] = []
    if not scan_to_group_end and connection_factory is not None and len(chunk_starts) > 1:
        extra_connections = _open_extra_connections(
            connection_factory,
            group,
            min(SEARCH_CONNECTIONS, len(chunk_starts)) - 1,
            cancel_check=cancel_check,
            deadline=deadline,
        )
    if extra_connections:
        batch_size = len(extra_connections) + 1
        logger.info(
            "abook.link: scanning %d header chunk(s) in %s with %d connections",
            len(chunk_starts),
            group,
            batch_size,
        )
        executor = ThreadPoolExecutor(
            max_workers=len(extra_connections),
            thread_name_prefix="AbookXover",
        )
        parallel_error: NntpError | None = None
        try:
            for batch_offset in range(0, len(chunk_starts), batch_size):
                _abort_check(deadline, cancel_check)
                batch = chunk_starts[batch_offset : batch_offset + batch_size]
                futures = []
                for conn_offset, extra_conn in enumerate(extra_connections):
                    chunk_index = conn_offset + 1
                    if chunk_index >= len(batch):
                        break
                    chunk_start = batch[chunk_index]
                    chunk_end = min(chunk_start + XOVER_CHUNK - 1, range_end)
                    futures.append(
                        executor.submit(
                            _fetch_chunk,
                            extra_conn,
                            chunk_start,
                            chunk_end,
                            cancel_check=cancel_check,
                            deadline=deadline,
                        )
                    )
                chunk_start = batch[0]
                chunk_end = min(chunk_start + XOVER_CHUNK - 1, range_end)
                _consume_header_chunk(
                    conn.xover(
                        chunk_start,
                        chunk_end,
                        cancel_check=cancel_check,
                        deadline=deadline,
                    ),
                    grouped,
                    pattern,
                    start_dt,
                    end_dt,
                    scan_to_group_end=False,
                )
                for future in futures:
                    _consume_header_chunk(
                        future.result(),
                        grouped,
                        pattern,
                        start_dt,
                        end_dt,
                        scan_to_group_end=False,
                    )
        except NntpCancelledError:
            raise
        except NntpError as exc:
            parallel_error = exc
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
            for extra_conn in extra_connections:
                extra_conn.close()
        if parallel_error is not None:
            logger.warning(
                "abook.link: parallel header scan failed (%s); retrying on the main connection",
                parallel_error,
            )
            grouped.clear()
            _consume_chunks_sequential(
                conn,
                chunk_starts,
                range_end,
                grouped,
                pattern,
                start_dt,
                end_dt,
                scan_to_group_end=False,
                cancel_check=cancel_check,
                deadline=deadline,
            )
    else:
        _consume_chunks_sequential(
            conn,
            chunk_starts,
            range_end,
            grouped,
            pattern,
            start_dt,
            end_dt,
            scan_to_group_end=scan_to_group_end,
            cancel_check=cancel_check,
            deadline=deadline,
        )

    complete: list[dict] = []
    for entry in grouped.values():
        entry["segments"].sort(key=lambda seg: seg["part"])
        totals = {seg.pop("total_parts", None) for seg in entry["segments"]}
        totals.discard(None)
        entry["parts_consistent"] = len(totals) == 1
        if len(totals) == 1:
            entry["expected_parts"] = next(iter(totals))
        if _is_complete_entry(entry):
            complete.append(entry)
    dropped = len(grouped) - len(complete)
    if dropped:
        logger.warning(
            "abook.link: dropped %d incomplete Usenet file header group(s) for %s",
            dropped,
            group,
        )
    return HeaderScanResult(complete=complete, incomplete=dropped)


def search_headers(
    conn: NntpConnection,
    group: str,
    start_dt: datetime,
    end_dt: datetime,
    query: str,
    *,
    cancel_check: Callable[[], bool] | None = None,
    deadline: float | None = None,
    connection_factory: Callable[[], NntpConnection] | None = None,
) -> list[dict]:
    """Return complete Usenet file groups whose subjects contain ``query``."""
    return scan_headers(
        conn,
        group,
        start_dt,
        end_dt,
        query,
        cancel_check=cancel_check,
        deadline=deadline,
        connection_factory=connection_factory,
    ).complete


def find_release(
    *,
    host: str,
    port: int = DEFAULT_PORT,
    use_ssl: bool = True,
    username: str = "",
    password: str = "",
    group: str = DEFAULT_NEWSGROUP,
    created_at: datetime,
    search_string: str,
    windows: tuple[tuple[int, int], ...] = DATE_WINDOWS,
    cancel_check: Callable[[], bool] | None = None,
    deadline_seconds: float = SEARCH_TIMEOUT_SECONDS,
) -> ReleaseSearch:
    """Search the newsgroup around the post date; widen the window if needed."""
    queries = derive_queries(search_string)
    if not queries:
        return ReleaseSearch(files=[], incomplete=0)
    deadline = time.monotonic() + deadline_seconds
    _abort_check(deadline, cancel_check)
    conn = NntpConnection(
        host,
        port,
        use_ssl=use_ssl,
        username=username,
        password=password or "",
        deadline=deadline,
        cancel_check=cancel_check,
    )

    def _open_search_connection() -> NntpConnection:
        return NntpConnection(
            host,
            port,
            use_ssl=use_ssl,
            username=username,
            password=password or "",
            deadline=deadline,
            cancel_check=cancel_check,
        )

    try:
        for query in queries:
            best_partial: list[dict] = []
            best_incomplete = 0
            for before_days, after_days in windows:
                start_dt = created_at - timedelta(days=before_days)
                end_dt = created_at + timedelta(days=after_days)
                try:
                    scan = scan_headers(
                        conn,
                        group,
                        start_dt,
                        end_dt,
                        query,
                        cancel_check=cancel_check,
                        deadline=deadline,
                        connection_factory=_open_search_connection,
                    )
                except NntpCancelledError:
                    raise
                except NntpError:
                    if best_partial or best_incomplete:
                        logger.warning(
                            "abook.link: later window scan failed; returning saved partial result "
                            "(%d complete file(s), %d incomplete group(s))",
                            len(best_partial),
                            best_incomplete,
                        )
                        return ReleaseSearch(files=best_partial, incomplete=best_incomplete)
                    raise
                if scan.complete and scan.incomplete == 0:
                    logger.info(
                        "abook.link: matched %d Usenet file(s) in %s for post dated %s",
                        len(scan.complete),
                        group,
                        created_at.strftime("%Y-%m-%d"),
                    )
                    return ReleaseSearch(files=scan.complete, incomplete=0)
                if len(scan.complete) > len(best_partial):
                    best_partial = scan.complete
                    best_incomplete = scan.incomplete
                elif not best_partial and scan.incomplete > best_incomplete:
                    best_incomplete = scan.incomplete
            if best_partial or best_incomplete:
                # This query matched file groups; do not let a fallback query in a
                # narrower window replace them with a different upload.
                if best_partial:
                    logger.info(
                        "abook.link: matched %d complete Usenet file(s) in %s for post dated %s "
                        "with %d other matching file group(s) incomplete",
                        len(best_partial),
                        group,
                        created_at.strftime("%Y-%m-%d"),
                        best_incomplete,
                    )
                return ReleaseSearch(files=best_partial, incomplete=best_incomplete)
        return ReleaseSearch(files=[], incomplete=0)
    finally:
        conn.close()


_XML_ILLEGAL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _xml_safe(value: object) -> str:
    """Remove characters that XML 1.0 cannot represent."""
    return _XML_ILLEGAL_CHARS.sub("", str(value or ""))


def build_nzb(results: list[dict], newsgroup: str) -> bytes:
    """Build NZB XML from grouped segment results.

    Raises:
        NntpError: When no result carries a complete segment set.

    """
    usable = [entry for entry in results if _is_complete_entry(entry)]
    if not usable:
        msg = "No complete Usenet segments available to build an NZB"
        raise NntpError(msg)
    nzb = ET.Element("nzb", xmlns="http://www.newzbin.com/DTD/2003/nzb")
    for group_item in usable:
        file_el = ET.SubElement(
            nzb,
            "file",
            poster=_xml_safe(group_item.get("poster")),
            date=str(int(group_item.get("timestamp") or 0)),
            subject=_xml_safe(group_item.get("sample_subject")),
        )
        groups_el = ET.SubElement(file_el, "groups")
        ET.SubElement(groups_el, "group").text = _xml_safe(newsgroup)
        segments_el = ET.SubElement(file_el, "segments")
        for seg in sorted(group_item.get("segments") or [], key=lambda s: s["part"]):
            msg_id = _xml_safe(seg.get("msg_id"))
            if not msg_id:
                msg = "Usenet segment has an invalid message ID"
                raise NntpError(msg)
            seg_el = ET.SubElement(
                segments_el,
                "segment",
                bytes=str(seg["bytes"]),
                number=str(seg["part"]),
            )
            seg_el.text = msg_id
    ET.indent(nzb, space="  ")
    return ET.tostring(nzb, encoding="utf-8", xml_declaration=True)
