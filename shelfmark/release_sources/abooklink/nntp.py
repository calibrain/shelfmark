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
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.header import decode_header
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

from shelfmark.core.logger import setup_logger

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = setup_logger(__name__)

DEFAULT_NEWSGROUP = "alt.binaries.mp3.abooks"
DEFAULT_PORT = 563
XOVER_CHUNK = 25000
DATE_PROBE_LIMIT = 50
# (days before createdAt, days after createdAt) windows tried in order.
DATE_WINDOWS = ((1, 1), (5, 2))

SEGMENT_RE = re.compile(r"[\(\[](\d+)/(\d+)[\)\]]")


class NntpError(Exception):
    """NNTP connection or protocol failure."""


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
            out.append(content.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(content)
    return "".join(out)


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
        self.host = host
        try:
            raw_sock = socket.create_connection((host, int(port)), timeout=timeout)
        except OSError as exc:
            msg = f"Could not connect to NNTP server {host}:{port}: {exc}"
            raise NntpError(msg) from exc
        if use_ssl:
            try:
                context = ssl.create_default_context()
                self.sock = context.wrap_socket(raw_sock, server_hostname=host)
            except ssl.SSLError as exc:
                raw_sock.close()
                msg = f"TLS handshake with {host} failed: {exc}"
                raise NntpError(msg) from exc
        else:
            self.sock = raw_sock
        self.sock.settimeout(timeout)
        self.file = self.sock.makefile("rb")
        greeting = self._read_line()
        if not greeting.startswith(("200", "201")):
            self.close()
            msg = f"Unexpected NNTP greeting from {host}: {greeting[:80]}"
            raise NntpError(msg)
        if username:
            self._cmd(f"AUTHINFO USER {username}")
            if password:
                self._cmd(f"AUTHINFO PASS {password}")

    # -- low level ---------------------------------------------------------
    def _read_line(self) -> str:
        """Read one response line."""
        line = self.file.readline().decode("utf-8", errors="replace").rstrip("\r\n")
        if line == "":
            msg = "Connection closed by NNTP server"
            raise NntpError(msg)
        return line

    def _cmd(self, command: str) -> str:
        """Send a command and return the first response line (raises on 4xx/5xx)."""
        self.sock.sendall((command + "\r\n").encode("utf-8"))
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
        resp = self._cmd(f"GROUP {group}")
        parts = resp.split()
        if len(parts) < 4:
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

    def xover(self, start_id: int, end_id: int) -> Iterator[dict]:
        """Yield header dicts for an article-number range."""
        self._cmd(f"XOVER {start_id}-{end_id}")
        while True:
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
                "msg_id": cols[4].strip("<>"),
                "bytes": int(cols[6]) if cols[6].isdigit() else 0,
            }

    def close(self) -> None:
        """Send QUIT and close the socket."""
        with contextlib.suppress(NntpError, OSError):
            self._cmd("QUIT")
        with contextlib.suppress(OSError):
            self.file.close()
        with contextlib.suppress(OSError):
            self.sock.close()


def _find_id_for_date(
    conn: NntpConnection,
    low: int,
    high: int,
    target: datetime,
    *,
    find_upper: bool = False,
) -> int:
    """Binary-search article numbers by their Date header."""
    best = high if find_upper else low
    while low <= high:
        mid = (low + high) // 2
        dt = None
        for offset in range(DATE_PROBE_LIMIT):
            if mid + offset > high:
                break
            dt = conn.article_date(mid + offset)
            if dt is not None:
                mid = mid + offset
                break
        if dt is None:
            break
        if dt < target:
            if find_upper:
                best = mid
            low = mid + 1
        else:
            if not find_upper:
                best = mid
            high = mid - 1
    return best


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


def search_headers(
    conn: NntpConnection,
    group: str,
    start_dt: datetime,
    end_dt: datetime,
    query: str,
) -> list[dict]:
    """Return Usenet file groups whose subjects contain ``query`` in the window."""
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    _, first_id, last_id = conn.select_group(group)
    range_start = _find_id_for_date(conn, first_id, last_id, start_dt, find_upper=False)
    range_end = _find_id_for_date(conn, range_start, last_id, end_dt, find_upper=True)

    grouped: dict[tuple[str, str], dict] = {}
    for chunk_start in range(range_start, range_end + 1, XOVER_CHUNK):
        chunk_end = min(chunk_start + XOVER_CHUNK - 1, range_end)
        for hdr in conn.xover(chunk_start, chunk_end):
            if not pattern.search(hdr["subject"]):
                continue
            base_subject = clean_base_subject(hdr["subject"])
            part_num, total_parts = extract_segment_num(hdr["subject"])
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
                    "segments": [],
                }
            entry["total_bytes"] += hdr["bytes"]
            entry["segments"].append(
                {"part": part_num, "bytes": hdr["bytes"], "msg_id": hdr["msg_id"]}
            )
    for entry in grouped.values():
        entry["segments"].sort(key=lambda seg: seg["part"])
    return list(grouped.values())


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
) -> list[dict]:
    """Search the newsgroup around the post date; widen the window if needed."""
    queries = derive_queries(search_string)
    if not queries:
        return []
    conn = NntpConnection(host, port, use_ssl=use_ssl, username=username, password=password or "")
    try:
        for before_days, after_days in windows:
            start_dt = created_at - timedelta(days=before_days)
            end_dt = created_at + timedelta(days=after_days)
            for query in queries:
                results = search_headers(conn, group, start_dt, end_dt, query)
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
    """Build NZB XML from grouped segment results."""
    nzb = ET.Element("nzb", xmlns="http://www.newzbin.com/DTD/2003/nzb")
    for group_item in results:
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
