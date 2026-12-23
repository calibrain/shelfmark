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
from datetime import UTC, datetime, timedelta
from email.header import decode_header
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

from shelfmark.core.logger import setup_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

logger = setup_logger(__name__)

DEFAULT_NEWSGROUP = "alt.binaries.mp3.abooks"
DEFAULT_PORT = 563
XOVER_CHUNK = 25000
DATE_PROBE_LIMIT = 50
# Log when a date window is wider than this; the scan still proceeds in O(1)
# XOVER_CHUNK requests, bounded by the deadline and cancellation checks.
LARGE_SCAN_ARTICLES = 150_000
SEARCH_TIMEOUT_SECONDS = 300.0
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
        self.file = None
        self._closed = False
        try:
            raw_sock = socket.create_connection((host, int(port)), timeout=timeout)
        except OSError as exc:
            msg = f"Could not connect to NNTP server {host}:{port}: {exc}"
            raise NntpError(msg) from exc
        self.sock = raw_sock
        try:
            if use_ssl:
                try:
                    context = ssl.create_default_context()
                    self.sock = context.wrap_socket(raw_sock, server_hostname=host)
                except ssl.SSLError as exc:
                    msg = f"TLS handshake with {host} failed: {exc}"
                    raise NntpError(msg) from exc
            self.sock.settimeout(timeout)
            self.file = self.sock.makefile("rb")
            self._start_session(host, username, password)
        except NntpError:
            self.close()
            raise
        except OSError as exc:
            self.close()
            msg = f"NNTP connection to {host}:{port} failed: {exc}"
            raise NntpError(msg) from exc

    def _start_session(self, host: str, username: str, password: str) -> None:
        """Read the greeting and authenticate (raises NntpError on failure)."""
        greeting = self._read_line()
        if not greeting.startswith(("200", "201")):
            msg = f"Unexpected NNTP greeting from {host}: {greeting[:80]}"
            raise NntpError(msg)
        if username:
            self._cmd(f"AUTHINFO USER {username}")
            if password:
                self._cmd(f"AUTHINFO PASS {password}")

    # -- low level ---------------------------------------------------------
    def _read_line(self) -> str:
        """Read one response line."""
        if self.file is None:
            msg = "NNTP connection is not open"
            raise NntpError(msg)
        try:
            raw = self.file.readline()
        except OSError as exc:
            msg = f"NNTP read failed: {exc.__class__.__name__}"
            raise NntpError(msg) from exc
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if line == "":
            msg = "Connection closed by NNTP server"
            raise NntpError(msg)
        return line

    def _cmd(self, command: str) -> str:
        """Send a command and return the first response line (raises on 4xx/5xx)."""
        if self.sock is None:
            msg = "NNTP connection is not open"
            raise NntpError(msg)
        try:
            self.sock.sendall((command + "\r\n").encode("utf-8"))
        except OSError as exc:
            msg = f"NNTP send failed: {exc.__class__.__name__}"
            raise NntpError(msg) from exc
        resp = self._read_line()
        if resp.startswith(("4", "5")):
            safe = "AUTHINFO PASS ***" if command.startswith("AUTHINFO PASS") else command
            msg = f"NNTP rejected '{safe}': {resp[:120]}"
            raise NntpError(msg)
        return resp

    def _read_multiline(self) -> list[str]:
        """Read a dot-terminated block of lines."""
        lines: list[str] = []
        while True:
            line = self._read_line()
            if line == ".":
                break
            if line.startswith(".."):
                line = line[1:]
            lines.append(line)
        return lines

    # -- commands ----------------------------------------------------------
    def select_group(self, group: str) -> tuple[int, int, int]:
        """Select a newsgroup; returns (count, first, last) article numbers."""
        group = validate_group(group)
        resp = self._cmd(f"GROUP {group}")
        parts = resp.split()
        if len(parts) < 4 or not all(part.isdigit() for part in parts[1:4]):
            msg = f"Unexpected GROUP response for {group}: {resp[:80]}"
            raise NntpError(msg)
        return int(parts[1]), int(parts[2]), int(parts[3])

    def article_date(self, article_id: int) -> datetime | None:
        """The Date header of one article, or None when it cannot be read."""
        try:
            self._cmd(f"XHDR Date {article_id}-{article_id}")
            lines = self._read_multiline()
        except NntpError, OSError:
            return None
        if not lines or " " not in lines[0]:
            return None
        try:
            dt = parsedate_to_datetime(lines[0].split(" ", 1)[1])
        except TypeError, ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)

    def xover(
        self,
        start_id: int,
        end_id: int,
        *,
        cancel_check: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> Iterator[dict]:
        """Yield header dicts for an article-number range."""
        self._cmd(f"XOVER {start_id}-{end_id}")
        while True:
            _abort_check(deadline, cancel_check)
            line = self._read_line()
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
            if self.file is not None:
                with contextlib.suppress(NntpError, OSError):
                    self.sock.settimeout(2.0)
                    self._cmd("QUIT")
        for resource in (self.file, self.sock):
            if resource is not None:
                with contextlib.suppress(OSError):
                    resource.close()


def _probe_article_date(
    conn: NntpConnection,
    start_id: int,
    high: int,
    *,
    cancel_check: Callable[[], bool] | None,
    deadline: float | None,
) -> tuple[int, datetime] | None:
    """First article at/after ``start_id`` with a readable Date header."""
    for offset in range(DATE_PROBE_LIMIT):
        article_id = start_id + offset
        if article_id > high:
            break
        _abort_check(deadline, cancel_check)
        dt = conn.article_date(article_id)
        if dt is not None:
            return article_id, dt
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
    while low <= high:
        _abort_check(deadline, cancel_check)
        mid = (low + high) // 2
        probed = _probe_article_date(conn, mid, high, cancel_check=cancel_check, deadline=deadline)
        if probed is None:
            # The missing block may sit at the boundary itself: probe from the low edge
            # of the remaining interval before treating it as unreadable.
            probed = _probe_article_date(
                conn, low, high, cancel_check=cancel_check, deadline=deadline
            )
        if probed is None:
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
    if result is None and not saw_date:
        msg = "News server returned no article dates - XHDR Date may be unsupported"
        raise NntpError(msg)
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


def derive_queries(search_string: str) -> list[str]:
    """Candidate literal queries for an unlock's searchString."""
    value = (search_string or "").strip()
    candidates = [value] if value else []
    if " - " in value:
        tail = value.rsplit(" - ", 1)[-1].strip()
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


def search_headers(
    conn: NntpConnection,
    group: str,
    start_dt: datetime,
    end_dt: datetime,
    query: str,
    *,
    cancel_check: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> list[dict]:
    """Return complete Usenet file groups whose subjects contain ``query``."""
    _abort_check(deadline, cancel_check)
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    _, first_id, last_id = conn.select_group(group)
    range_start = _first_article_on_or_after(
        conn, first_id, last_id, start_dt, cancel_check=cancel_check, deadline=deadline
    )
    if range_start is None:
        return []
    range_end = _last_article_on_or_before(
        conn, range_start, last_id, end_dt, cancel_check=cancel_check, deadline=deadline
    )
    if range_end is None or range_end < range_start:
        return []
    span = range_end - range_start + 1
    if span > LARGE_SCAN_ARTICLES:
        logger.info(
            "abook.link: large header scan (%d articles) in %s; "
            "streaming in %d-article XOVER chunks",
            span,
            group,
            XOVER_CHUNK,
        )

    grouped: dict[tuple[str, str], dict] = {}
    for chunk_start in range(range_start, range_end + 1, XOVER_CHUNK):
        _abort_check(deadline, cancel_check)
        chunk_end = min(chunk_start + XOVER_CHUNK - 1, range_end)
        for hdr in conn.xover(chunk_start, chunk_end, cancel_check=cancel_check, deadline=deadline):
            if not pattern.search(hdr["subject"]):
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
                try:
                    timestamp = parsedate_to_datetime(hdr["date"]).timestamp()
                except TypeError, ValueError:
                    timestamp = 0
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
            elif entry["expected_parts"] != total_parts:
                entry["parts_consistent"] = False
            entry["segments"].append(
                {"part": part_num, "bytes": hdr["bytes"], "msg_id": hdr["msg_id"]}
            )

    complete: list[dict] = []
    for entry in grouped.values():
        entry["segments"].sort(key=lambda seg: seg["part"])
        if _is_complete_entry(entry):
            complete.append(entry)
    dropped = len(grouped) - len(complete)
    if dropped:
        logger.warning(
            "abook.link: dropped %d incomplete Usenet file header group(s) for %s",
            dropped,
            group,
        )
    return complete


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
) -> list[dict]:
    """Search the newsgroup around the post date; widen the window if needed."""
    queries = derive_queries(search_string)
    if not queries:
        return []
    deadline = time.monotonic() + deadline_seconds
    _abort_check(deadline, cancel_check)
    conn = NntpConnection(host, port, use_ssl=use_ssl, username=username, password=password or "")
    try:
        for before_days, after_days in windows:
            start_dt = created_at - timedelta(days=before_days)
            end_dt = created_at + timedelta(days=after_days)
            for query in queries:
                results = search_headers(
                    conn,
                    group,
                    start_dt,
                    end_dt,
                    query,
                    cancel_check=cancel_check,
                    deadline=deadline,
                )
                if results:
                    logger.info(
                        "abook.link: matched %d Usenet file(s) in %s for post dated %s",
                        len(results),
                        group,
                        created_at.strftime("%Y-%m-%d"),
                    )
                    return results
        return []
    finally:
        conn.close()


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
            poster=str(group_item.get("poster") or ""),
            date=str(int(group_item.get("timestamp") or 0)),
            subject=str(group_item.get("sample_subject") or ""),
        )
        groups_el = ET.SubElement(file_el, "groups")
        ET.SubElement(groups_el, "group").text = newsgroup
        segments_el = ET.SubElement(file_el, "segments")
        for seg in sorted(group_item.get("segments") or [], key=lambda s: s["part"]):
            seg_el = ET.SubElement(
                segments_el,
                "segment",
                bytes=str(seg["bytes"]),
                number=str(seg["part"]),
            )
            seg_el.text = seg["msg_id"]
    ET.indent(nzb, space="  ")
    return ET.tostring(nzb, encoding="utf-8", xml_declaration=True)
