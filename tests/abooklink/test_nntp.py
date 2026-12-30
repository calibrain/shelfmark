"""Unit tests for the abook.link NNTP header search and NZB builder."""

from __future__ import annotations

import time

# Parses XML the tests build themselves from our own NZB builder (no untrusted input).
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

import pytest

from shelfmark.release_sources.abooklink import nntp

NS = {"nzb": "http://www.newzbin.com/DTD/2003/nzb"}


class TestParseIsoDate:
    def test_utc_z_suffix(self):
        assert nntp.parse_iso_date("2026-12-01T15:04:05Z") == datetime(
            2026, 12, 1, 15, 4, 5, tzinfo=UTC
        )

    def test_offset_is_normalized_to_utc(self):
        parsed = nntp.parse_iso_date("2026-12-01T08:04:05-07:00")
        assert parsed == datetime(2026, 12, 1, 15, 4, 5, tzinfo=UTC)

    def test_naive_timestamp_is_treated_as_utc(self):
        parsed = nntp.parse_iso_date("2026-12-01T15:04:05")
        assert parsed is not None
        assert parsed.tzinfo == UTC

    @pytest.mark.parametrize("value", [None, "", "not a date", 12345])
    def test_invalid_values(self, value):
        assert nntp.parse_iso_date(value) is None


class TestDecodeMime:
    def test_plain_text(self):
        assert nntp._decode_mime("Dune - Frank Herbert") == "Dune - Frank Herbert"

    def test_encoded_word(self):
        assert nntp._decode_mime("=?utf-8?Q?Dune_=E2=80=94_Frank?=") == "Dune — Frank"

    def test_unknown_charset_falls_back_to_utf8(self):
        assert nntp._decode_mime("=?not-a-charset?B?SGVsbG8=?=") == "Hello"

    def test_malformed_header_is_returned_raw(self):
        raw = "=?broken"
        assert nntp._decode_mime(raw) == raw


class TestSubjectParsing:
    def test_strips_yenc_segment_marker(self):
        subject = "Andy Weir - Project Hail Mary (2021) [M4B] yEnc (17/250)"
        assert nntp.clean_base_subject(subject) == "Andy Weir - Project Hail Mary (2021) [M4B] yEnc"

    def test_strips_trailing_part_marker(self):
        subject = 'J.K. Rowling - Harry Potter #2 (2025) "book.m4b" (3/9)'
        assert (
            nntp.clean_base_subject(subject) == 'J.K. Rowling - Harry Potter #2 (2025) "book.m4b"'
        )

    def test_plain_subject_is_unchanged(self):
        assert nntp.clean_base_subject("Some Book yEnc") == "Some Book yEnc"

    def test_segment_numbers(self):
        assert nntp.extract_segment_num("Book yEnc (17/250)") == (17, 250)
        assert nntp.extract_segment_num("Book (1/9)") == (1, 9)
        assert nntp.extract_segment_num("Book yEnc") == (1, 1)


class TestDeriveQueries:
    def test_prefixed_search_string_yields_tail(self):
        assert nntp.derive_queries("abook.link - abc123xyz456") == [
            "abook.link - abc123xyz456",
            "abc123xyz456",
        ]

    def test_legacy_abook_domain_prefix_yields_tail(self):
        assert nntp.derive_queries("abook.ws - release-token(2016)") == [
            "abook.ws - release-token(2016)",
            "release-token(2016)",
        ]

    def test_any_abook_domain_prefix_and_quotes_yield_tail(self):
        assert nntp.derive_queries('ABOOK.EXAMPLE - "Release Name (2016).part01.rar"') == [
            'ABOOK.EXAMPLE - "Release Name (2016).part01.rar"',
            "Release Name (2016).part01.rar",
        ]

    def test_legacy_prefix_keeps_dashes_inside_payload(self):
        assert nntp.derive_queries("abook.ws - Author - Title (2016)") == [
            "abook.ws - Author - Title (2016)",
            "Author - Title (2016)",
        ]

    def test_plain_search_string(self):
        assert nntp.derive_queries("  plainstring99 ") == ["plainstring99"]

    def test_non_abook_prefix_does_not_derive_a_tail_query(self):
        assert nntp.derive_queries("another indexer - abc123xyz456") == [
            "another indexer - abc123xyz456"
        ]

    def test_empty(self):
        assert nntp.derive_queries("   ") == []

    def test_tail_too_short_is_not_added(self):
        assert nntp.derive_queries("abook.link - abc") == ["abook.link - abc"]


class TestNntpConnectionValidation:
    def test_username_line_break_rejected(self):
        with pytest.raises(nntp.NntpError, match="username contains a line break"):
            nntp.NntpConnection("news.example", username="user\nQUIT")

    def test_cancel_after_connect_closes_socket(self, monkeypatch):
        closed: list[bool] = []

        class _Sock:
            def close(self):
                closed.append(True)

            def settimeout(self, _timeout):
                pass

            def sendall(self, _data):
                raise OSError("closed")

        monkeypatch.setattr(nntp.socket, "create_connection", lambda *_a, **_k: _Sock())
        checks = iter([False, True])
        with pytest.raises(nntp.NntpCancelledError):
            nntp.NntpConnection(
                "news.example",
                use_ssl=False,
                cancel_check=lambda: next(checks),
            )
        assert closed == [True]

    def test_password_line_break_rejected(self):
        with pytest.raises(nntp.NntpError, match="password contains a line break"):
            nntp.NntpConnection("news.example", password="pw\r\nQUIT")

    def test_group_with_whitespace_rejected(self):
        conn = object.__new__(nntp.NntpConnection)
        with pytest.raises(nntp.NntpError, match="Invalid newsgroup name"):
            conn.select_group("alt.binaries.mp3.abooks\r\nQUIT")
        with pytest.raises(nntp.NntpError, match="Invalid newsgroup name"):
            conn.select_group("two groups")

    def test_group_with_control_characters_rejected(self):
        conn = object.__new__(nntp.NntpConnection)
        with pytest.raises(nntp.NntpError, match="Invalid newsgroup name"):
            conn.select_group("alt.binaries.mp3.abooks\x00extra")
        with pytest.raises(nntp.NntpError, match="Invalid newsgroup name"):
            conn.select_group("alt.binaries.mp3.abooks\x7f")


class TestNntpAuthentication:
    @staticmethod
    def _conn(responses: list[str]):
        conn = object.__new__(nntp.NntpConnection)
        conn._read_line = lambda **_kwargs: "200 news.example ready"  # type: ignore[method-assign]
        calls: list[str] = []

        def fake_cmd(command: str, **_kwargs) -> str:
            calls.append(command)
            return responses.pop(0)

        conn._cmd = fake_cmd  # type: ignore[method-assign]
        return conn, calls

    def test_username_only_accepts_281_without_pass(self):
        conn, calls = self._conn(["281 authentication accepted"])
        conn._start_session("news.example", "user", "secret")
        assert calls == ["AUTHINFO USER user"]

    def test_password_sent_only_after_381(self):
        conn, calls = self._conn(["381 password required", "281 authentication accepted"])
        conn._start_session("news.example", "user", "secret")
        assert calls == ["AUTHINFO USER user", "AUTHINFO PASS secret"]

    def test_missing_password_after_381_raises(self):
        conn, calls = self._conn(["381 password required"])
        with pytest.raises(nntp.NntpError, match="none was configured"):
            conn._start_session("news.example", "user", "")
        assert calls == ["AUTHINFO USER user"]

    def test_unexpected_user_response_raises(self):
        conn, _calls = self._conn(["480 authentication required"])
        with pytest.raises(nntp.NntpError, match="Unexpected NNTP AUTHINFO USER response"):
            conn._start_session("news.example", "user", "secret")


class TestNntpCommands:
    @staticmethod
    def _conn(response: str):
        class _Sock:
            sent = b""

            def sendall(self, data):
                self.sent = data

        conn = object.__new__(nntp.NntpConnection)
        conn.sock = _Sock()
        conn._read_line = lambda **kwargs: response
        return conn

    @pytest.mark.parametrize("code", ["420", "423"])
    def test_xover_empty_range_is_empty_not_fatal(self, code):
        conn = self._conn(f"{code} no articles in range")
        assert list(conn.xover(1, 2)) == []

    def test_xover_other_error_is_still_fatal(self):
        conn = self._conn("500 command not supported")
        with pytest.raises(nntp.NntpError, match="XOVER"):
            list(conn.xover(1, 2))

    @pytest.mark.parametrize("code", ["420", "423"])
    def test_xover_allowed_error_codes_from_cmd(self, code):
        conn = self._conn(f"{code} no articles in range")
        assert conn._cmd("XOVER 1-2", allowed_codes=("420", "423"))[:3] == code

    @pytest.mark.parametrize(
        ("command", "response", "secret", "masked"),
        [
            (
                "AUTHINFO USER private-user",
                "480 private-user authentication required",
                "private-user",
                "AUTHINFO USER ***",
            ),
            (
                "AUTHINFO PASS private-pass",
                "482 private-pass rejected",
                "private-pass",
                "AUTHINFO PASS ***",
            ),
        ],
    )
    def test_auth_errors_hide_credentials(self, command, response, secret, masked):
        conn = self._conn(response)
        with pytest.raises(nntp.NntpError) as excinfo:
            conn._cmd(command)
        message = str(excinfo.value)
        assert masked in message
        assert secret not in message
        assert response[:3] in message

    def test_cmd_rejects_error_not_in_allowed_codes(self):
        conn = self._conn("420 no articles in range")
        with pytest.raises(nntp.NntpError, match="XOVER"):
            conn._cmd("XOVER 1-2", allowed_codes=("423",))


class TestNntpBoundedReads:
    def test_cancellation_interrupts_incomplete_line(self):
        from threading import Event

        flag = Event()

        class _SlowSocket:
            def settimeout(self, _timeout):
                return None

            def recv(self, _size):
                flag.set()
                return b"partial-data-without-newline"

        conn = object.__new__(nntp.NntpConnection)
        conn._buffer = b""
        conn._timeout = 25.0
        conn.sock = _SlowSocket()
        with pytest.raises(nntp.NntpCancelledError):
            conn._read_line(cancel_check=flag.is_set)

    def test_expired_deadline_interrupts_read_before_recv(self):
        class _NoReadSocket:
            def settimeout(self, _timeout):
                return None

            def recv(self, _size):
                raise AssertionError("recv should not run after deadline")

        conn = object.__new__(nntp.NntpConnection)
        conn._buffer = b""
        conn._timeout = 25.0
        conn.sock = _NoReadSocket()
        with pytest.raises(nntp.NntpError, match="timed out"):
            conn._read_line(deadline=time.monotonic() - 1.0)

    def test_complete_line_buffered_across_recv_chunks(self):
        class _ChunkSocket:
            def __init__(self):
                self.chunks = iter([b"221 We", b"lcome\r\n"])

            def settimeout(self, _timeout):
                return None

            def recv(self, _size):
                return next(self.chunks)

        conn = object.__new__(nntp.NntpConnection)
        conn._buffer = b""
        conn._timeout = 25.0
        conn.sock = _ChunkSocket()
        assert conn._read_line() == "221 Welcome"

    def test_operation_deadline_bounds_read_without_search_deadline(self, monkeypatch):
        times = iter([0.0, 999.0])
        monkeypatch.setattr(nntp.time, "monotonic", lambda: next(times))

        class _EndlessSocket:
            def settimeout(self, _timeout):
                return None

            def recv(self, _size):
                raise AssertionError("recv should not run after the operation deadline")

        conn = object.__new__(nntp.NntpConnection)
        conn._buffer = b""
        conn._timeout = 25.0
        conn.sock = _EndlessSocket()
        with pytest.raises(nntp.NntpError, match="NNTP read timed out"):
            conn._read_line()


def _header(
    subject: str,
    *,
    poster="Uploader <u@example.com>",
    number=1,
    size=100,
    msg=None,
    date="Mon, 04 May 2021 08:00:00 +0000",
):
    return {
        "num": number,
        "subject": subject,
        "poster": poster,
        "date": date,
        "msg_id": f"msg{number}@news" if msg is None else msg,
        "bytes": size,
    }


IN_WINDOW = datetime(2021, 5, 4, 12, 0, tzinfo=UTC)
START = datetime(2021, 5, 4, 0, 0, tzinfo=UTC)
END = datetime(2021, 5, 5, 0, 0, tzinfo=UTC)


class _FakeConn:
    """Fake connection exposing article dates and range-filtered XOVER."""

    def __init__(self, headers, *, first=1, last=1000, dates=IN_WINDOW):
        self.headers = headers
        self.first = first
        self.last = last
        self.dates = dates
        self.group = None
        self.xover_ranges: list[tuple[int, int]] = []
        self.probe_queries = 0

    def select_group(self, group, **kwargs):
        self.group = group
        return len(self.headers), self.first, self.last

    def article_date(self, article_id, **kwargs):
        if callable(self.dates):
            return self.dates(article_id)
        if isinstance(self.dates, dict):
            return self.dates.get(article_id)
        return self.dates

    def first_article_date_in_range(self, start_id, end_id, *, cancel_check=None, deadline=None):
        self.probe_queries += 1
        for article_id in range(start_id, end_id + 1):
            dt = self.article_date(article_id)
            if dt is not None:
                return article_id, dt
        return None

    def xover(self, start_id, end_id, *, cancel_check=None, deadline=None):
        self.xover_ranges.append((start_id, end_id))
        for hdr in self.headers:
            if start_id <= hdr["num"] <= end_id:
                yield hdr


class _ClosableFakeConn(_FakeConn):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.closed = False

    def close(self):
        self.closed = True


def _file_signature(entry: dict) -> tuple:
    return (
        entry.get("expected_parts"),
        [(seg["part"], seg["msg_id"], seg["bytes"]) for seg in entry["segments"]],
        entry.get("total_bytes"),
    )


def _by_date(date_map: dict[int, datetime]):
    return lambda article_id: date_map.get(article_id)


class TestDateBounds:
    @staticmethod
    def _conn():
        dates = {number: datetime(2021, 1, number, 12, 0, tzinfo=UTC) for number in range(1, 6)}
        return _FakeConn([], first=1, last=5, dates=_by_date(dates))

    def test_first_on_or_after_finds_boundary(self):
        conn = self._conn()
        target = datetime(2021, 1, 3, 0, 0, tzinfo=UTC)
        assert nntp._first_article_on_or_after(conn, 1, 5, target) == 3

    def test_first_on_or_after_returns_none_when_all_earlier(self):
        conn = self._conn()
        target = datetime(2021, 2, 1, tzinfo=UTC)
        assert nntp._first_article_on_or_after(conn, 1, 5, target) is None

    def test_last_on_or_before_finds_boundary(self):
        conn = self._conn()
        target = datetime(2021, 1, 3, 23, 0, tzinfo=UTC)
        assert nntp._last_article_on_or_before(conn, 1, 5, target) == 3

    def test_last_on_or_before_returns_none_when_all_later(self):
        conn = self._conn()
        target = datetime(2020, 12, 31, tzinfo=UTC)
        assert nntp._last_article_on_or_before(conn, 1, 5, target) is None

    def test_no_readable_dates_raises_instead_of_scanning(self):
        conn = _FakeConn([], first=1, last=5, dates=None)
        with pytest.raises(nntp.NntpError, match="no article dates"):
            nntp.search_headers(conn, "g", START, END, "Dune")
        assert conn.xover_ranges == []

    def test_unreadable_gap_keeps_conservative_upper_bound(self):
        # Only IDs 1 and 900 have readable dates; a matching post at 900 must not be
        # dropped because an unprobed/unreadable interval sits between probe points.
        dates = {
            1: IN_WINDOW,
            900: IN_WINDOW,
        }
        headers = [_header("Dune - Frank Herbert yEnc (1/1)", number=900)]
        conn = _FakeConn(headers, first=1, last=1000, dates=_by_date(dates))
        results = nntp.search_headers(conn, "g", START, END, "Dune")
        assert len(results) == 1
        assert conn.xover_ranges[-1][1] == 1000

    def test_large_low_and_midpoint_gaps_still_find_tail_headers(self):
        # Neither the low edge nor the initial midpoint has a readable date within
        # the 25,000-article probe limit; only the group tail is retained/readable.
        dates = {100_000: IN_WINDOW}
        headers = [_header("Dune - Frank Herbert yEnc (1/1)", number=100_000)]
        conn = _FakeConn(headers, first=1, last=100_000, dates=_by_date(dates))
        results = nntp.search_headers(conn, "g", START, END, "Dune")
        assert len(results) == 1
        assert conn.xover_ranges

    def test_out_of_order_dates_are_not_excluded(self):
        # ID 2 carries a later Date than ID 3, which is inside the window.
        dates = {
            1: datetime(2021, 5, 3, 23, 0, tzinfo=UTC),
            2: datetime(2021, 5, 6, 12, 0, tzinfo=UTC),
            3: IN_WINDOW,
        }
        headers = [_header("Dune - Frank Herbert yEnc (1/1)", number=3)]
        conn = _FakeConn(headers, first=1, last=3, dates=_by_date(dates))
        results = nntp.search_headers(conn, "g", START, END, "Dune")
        assert len(results) == 1
        assert conn.xover_ranges[-1][1] >= 3


class TestSearchHeaders:
    def test_groups_segments_by_subject_and_poster(self):
        headers = [
            _header("Dune - Frank Herbert yEnc (1/2)", number=1, size=100),
            _header("Dune - Frank Herbert yEnc (2/2)", number=2, size=120),
            _header("Unrelated Post yEnc (1/1)", number=3, size=99),
        ]
        results = nntp.search_headers(
            _FakeConn(headers), "alt.binaries.mp3.abooks", START, END, "Dune"
        )
        assert len(results) == 1
        entry = results[0]
        assert entry["total_bytes"] == 220
        assert entry["expected_parts"] == 2
        assert [seg["part"] for seg in entry["segments"]] == [1, 2]
        assert [seg["msg_id"] for seg in entry["segments"]] == ["msg1@news", "msg2@news"]

    def test_match_is_case_insensitive_literal(self):
        headers = [_header("dune - frank herbert yEnc (1/1)", number=1)]
        results = nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune")
        assert len(results) == 1

    def test_regex_special_chars_are_literal(self):
        headers = [
            _header("C++ Primer yEnc (1/1)", number=1),
            _header("C Primer yEnc (1/1)", number=2),
        ]
        results = nntp.search_headers(_FakeConn(headers), "g", START, END, "C++")
        assert len(results) == 1
        assert "C++" in results[0]["sample_subject"]

    def test_incomplete_segment_set_is_dropped(self):
        headers = [
            _header("Dune yEnc (1/3)", number=1),
            _header("Dune yEnc (3/3)", number=3),
        ]
        assert nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune") == []

    def test_duplicate_part_numbers_are_dropped(self):
        headers = [
            _header("Dune yEnc (1/2)", number=1),
            _header("Dune yEnc (1/2)", number=2),
        ]
        assert nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune") == []

    def test_stray_out_of_window_duplicate_part_does_not_break_complete_upload(self):
        headers = [
            _header(
                "Dune yEnc (1/2)",
                number=3,
                msg="stray-old@news",
                date="Fri, 01 Jan 2021 08:00:00 +0000",
            ),
            _header(
                "Dune yEnc (1/2)",
                number=4,
                msg="stray-older@news",
                date="Thu, 31 Dec 2020 08:00:00 +0000",
            ),
            _header("Dune yEnc (1/2)", number=1, msg="part1@news"),
            _header("Dune yEnc (2/2)", number=2, msg="part2@news"),
        ]
        results = nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune")
        assert len(results) == 1
        assert [seg["msg_id"] for seg in results[0]["segments"]] == [
            "part1@news",
            "part2@news",
        ]

    def test_stale_duplicate_with_different_total_does_not_poison_complete_upload(self):
        headers = [
            _header(
                "Dune yEnc (1/3)",
                number=3,
                msg="stale-old@news",
                date="Fri, 01 Jan 2021 08:00:00 +0000",
            ),
            _header("Dune yEnc (1/2)", number=1, msg="part1@news"),
            _header("Dune yEnc (2/2)", number=2, msg="part2@news"),
        ]
        results = nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune")
        assert len(results) == 1
        assert [seg["msg_id"] for seg in results[0]["segments"]] == [
            "part1@news",
            "part2@news",
        ]
        assert results[0]["expected_parts"] == 2

    def test_out_of_window_segment_cannot_complete_mixed_upload(self):
        dates = {
            1: datetime(2021, 5, 4, 8, tzinfo=UTC),
            2: datetime(2021, 5, 1, 8, tzinfo=UTC),
            3: datetime(2021, 5, 4, 9, tzinfo=UTC),
        }
        headers = [
            _header("Dune yEnc (1/2)", number=1, msg="part1@news"),
            _header(
                "Dune yEnc (2/2)",
                number=2,
                msg="oldpart2@news",
                date="Sat, 01 May 2021 08:00:00 +0000",
            ),
            _header("Unrelated yEnc (1/1)", number=3, msg="keep@news"),
        ]
        conn = _FakeConn(headers, first=1, last=3, dates=_by_date(dates))
        assert nntp.search_headers(conn, "g", START, END, "Dune") == []

    def test_inconsistent_totals_are_dropped(self):
        headers = [
            _header("Dune yEnc (1/2)", number=1),
            _header("Dune yEnc (2/3)", number=2),
        ]
        assert nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune") == []

    def test_zero_byte_or_empty_message_id_segments_are_dropped(self):
        headers = [
            _header("Dune yEnc (1/2)", number=1, size=100),
            _header("Dune yEnc (2/2)", number=2, size=0),
        ]
        assert nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune") == []
        headers = [
            _header("Dune yEnc (1/2)", number=1, size=100),
            _header("Dune yEnc (2/2)", number=2, size=100, msg=""),
        ]
        assert nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune") == []

    def test_complete_group_with_out_of_order_parts_is_accepted(self):
        headers = [
            _header("Dune yEnc (3/3)", number=3, size=30),
            _header("Dune yEnc (1/3)", number=1, size=10),
            _header("Dune yEnc (2/3)", number=2, size=20),
        ]
        results = nntp.search_headers(_FakeConn(headers), "g", START, END, "Dune")
        assert len(results) == 1
        assert [seg["part"] for seg in results[0]["segments"]] == [1, 2, 3]
        assert results[0]["total_bytes"] == 60

    def test_xover_is_bounded_to_the_date_window(self):
        dates = {
            1: datetime(2021, 5, 1, tzinfo=UTC),
            2: datetime(2021, 5, 4, 8, tzinfo=UTC),
            3: datetime(2021, 5, 4, 9, tzinfo=UTC),
            4: datetime(2021, 5, 9, tzinfo=UTC),
        }
        headers = [
            _header("Dune yEnc (1/1)", number=2),
            _header("Dune Messiah yEnc (1/1)", number=3),
        ]
        conn = _FakeConn(headers, first=1, last=4, dates=_by_date(dates))
        results = nntp.search_headers(conn, "g", START, END, "Dune")
        assert len(results) == 2
        assert conn.xover_ranges == [(2, 3)]

    def test_target_after_newest_article_returns_nothing(self):
        conn = _FakeConn(
            [_header("Dune yEnc (1/1)", number=1)],
            first=1,
            last=1,
            dates=datetime(2021, 1, 1, tzinfo=UTC),
        )
        assert nntp.search_headers(conn, "g", START, END, "Dune") == []
        assert conn.xover_ranges == []

    def test_target_before_oldest_article_returns_nothing(self):
        conn = _FakeConn(
            [_header("Dune yEnc (1/1)", number=1, date="Sat, 01 Jan 2022 12:00:00 +0000")],
            first=1,
            last=1,
            dates=datetime(2022, 1, 1, tzinfo=UTC),
        )
        assert nntp.search_headers(conn, "g", START, END, "Dune") == []
        # A None upper bound triggers a bounded forward scan that stops immediately
        # once the headers' dates are past the window.
        assert conn.xover_ranges == [(1, 1)]

    def test_out_of_order_release_past_validation_window_is_found(self):
        win_start = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
        win_end = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
        late = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        dates = dict.fromkeys(range(1, 101), late)
        dates[40] = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
        headers = [
            _header(
                "Dune yEnc (1/1)",
                number=40,
                date="Tue, 01 Dec 2026 12:00:00 +0000",
            )
        ]
        conn = _FakeConn(headers, first=1, last=100, dates=_by_date(dates))
        results = nntp.search_headers(conn, "g", win_start, win_end, "Dune")
        assert len(results) == 1

    def test_scan_headers_reports_incomplete_matching_groups(self):
        headers = [
            _header("Dune - Frank Herbert yEnc (1/1)", number=1, size=100),
            _header("Dune Archive yEnc (1/2)", number=2, size=100),
        ]
        scan = nntp.scan_headers(_FakeConn(headers), "g", START, END, "Dune")
        assert len(scan.complete) == 1
        assert scan.incomplete == 1

    def test_large_window_scans_in_chunks_instead_of_refusing(self):
        last_id = nntp.LARGE_SCAN_ARTICLES + 1
        headers = [
            _header("Dune - Frank Herbert yEnc (1/2)", number=last_id - 1, size=100),
            _header("Dune - Frank Herbert yEnc (2/2)", number=last_id, size=120),
        ]
        conn = _FakeConn(headers, first=1, last=last_id, dates=IN_WINDOW)
        results = nntp.search_headers(conn, "g", START, END, "Dune")
        assert len(results) == 1
        assert len(results[0]["segments"]) == 2
        chunk = nntp.XOVER_CHUNK
        expected = [
            (start, min(start + chunk - 1, last_id)) for start in range(1, last_id + 1, chunk)
        ]
        assert conn.xover_ranges == expected

    def test_large_window_uses_parallel_connections_in_order(self, monkeypatch):
        monkeypatch.setattr(nntp, "XOVER_CHUNK", 2)
        headers = [
            _header("Dune - Frank Herbert yEnc (1/4)", number=1, size=100),
            _header("Dune - Frank Herbert yEnc (2/4)", number=3, size=100),
            _header("Dune - Frank Herbert yEnc (3/4)", number=5, size=100),
            _header("Dune - Frank Herbert yEnc (4/4)", number=6, size=120),
        ]
        main = _FakeConn(headers, first=1, last=6)
        extras: list[_ClosableFakeConn] = []

        def factory():
            conn = _ClosableFakeConn(headers, first=1, last=6)
            extras.append(conn)
            return conn

        results = nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert len(results) == 1
        assert [seg["msg_id"] for seg in results[0]["segments"]] == [
            "msg1@news",
            "msg3@news",
            "msg5@news",
            "msg6@news",
        ]
        assert main.xover_ranges == [(1, 2)]
        # One extra for the date boundaries, then two for the XOVER chunks.
        assert len(extras) == 3
        assert extras[0].xover_ranges == []
        assert sorted(conn.xover_ranges[0] for conn in extras[1:]) == [(3, 4), (5, 6)]
        assert all(conn.group == "g" and conn.closed for conn in extras)

    def test_parallel_scan_falls_back_when_extra_connection_fails(self, monkeypatch):
        monkeypatch.setattr(nntp, "XOVER_CHUNK", 2)
        headers = [
            _header("Dune - Frank Herbert yEnc (1/2)", number=1, size=100),
            _header("Dune - Frank Herbert yEnc (2/2)", number=3, size=120),
        ]
        main = _FakeConn(headers, first=1, last=4)
        calls = 0

        def factory():
            nonlocal calls
            calls += 1
            msg = "too many connections"
            raise nntp.NntpError(msg)

        results = nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert len(results) == 1
        assert [seg["part"] for seg in results[0]["segments"]] == [1, 2]
        assert main.xover_ranges == [(1, 2), (3, 4)]
        # One attempt for the boundary helper, one for the chunk helpers.
        assert calls == 2

    def test_parallel_boundary_failure_falls_back_to_main_connection(self, monkeypatch):
        monkeypatch.setattr(nntp, "XOVER_CHUNK", 2)
        headers = [
            _header("Dune - Frank Herbert yEnc (1/2)", number=1, size=100),
            _header("Dune - Frank Herbert yEnc (2/2)", number=3, size=120),
        ]
        main = _FakeConn(headers, first=1, last=4)
        extras: list[_ClosableFakeConn] = []

        class _BoundaryFailConn(_ClosableFakeConn):
            def first_article_date_in_range(self, *args, **kwargs):
                msg = "boundary probe failed"
                raise nntp.NntpError(msg)

        def factory():
            conn = _BoundaryFailConn(headers, first=1, last=4)
            extras.append(conn)
            return conn

        results = nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert len(results) == 1
        assert [seg["part"] for seg in results[0]["segments"]] == [1, 2]
        assert main.xover_ranges == [(1, 2)]
        assert extras[0].xover_ranges == []
        assert extras[1].xover_ranges == [(3, 4)]
        assert all(conn.closed for conn in extras)

    def test_parallel_xover_failure_falls_back_to_main_connection(self, monkeypatch):
        monkeypatch.setattr(nntp, "XOVER_CHUNK", 2)
        headers = [
            _header("Dune - Frank Herbert yEnc (1/2)", number=1, size=100),
            _header("Dune - Frank Herbert yEnc (2/2)", number=3, size=120),
        ]
        main = _FakeConn(headers, first=1, last=4)
        extras: list[_ClosableFakeConn] = []

        class _XoverFailConn(_ClosableFakeConn):
            def xover(self, *args, **kwargs):
                msg = "xover failed"
                raise nntp.NntpError(msg)

        def factory():
            # First extra is the boundary connection; later ones fetch XOVER chunks.
            cls = _ClosableFakeConn if not extras else _XoverFailConn
            conn = cls(headers, first=1, last=4)
            extras.append(conn)
            return conn

        results = nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert len(results) == 1
        assert [seg["part"] for seg in results[0]["segments"]] == [1, 2]
        assert main.xover_ranges == [(1, 2), (1, 2), (3, 4)]
        assert all(conn.closed for conn in extras)

    def test_parallel_xover_cancellation_closes_extras(self, monkeypatch):
        monkeypatch.setattr(nntp, "XOVER_CHUNK", 2)
        headers = [_header("Dune yEnc (1/1)", number=1)]
        main = _FakeConn(headers, first=1, last=4)
        extras: list[_ClosableFakeConn] = []

        class _CancelledConn(_ClosableFakeConn):
            def xover(self, *args, **kwargs):
                raise nntp.NntpCancelledError("cancelled")

        def factory():
            cls = _ClosableFakeConn if not extras else _CancelledConn
            conn = cls(headers, first=1, last=4)
            extras.append(conn)
            return conn

        with pytest.raises(nntp.NntpCancelledError):
            nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert all(conn.closed for conn in extras)

    def test_parallel_boundaries_match_sequential_on_out_of_order_dates(self, monkeypatch):
        monkeypatch.setattr(nntp, "XOVER_CHUNK", 2)
        dates = {
            1: datetime(2021, 5, 3, 12, 0, tzinfo=UTC),
            2: datetime(2021, 5, 6, 12, 0, tzinfo=UTC),
            3: IN_WINDOW,
            4: datetime(2021, 5, 6, 13, 0, tzinfo=UTC),
            5: IN_WINDOW,
            6: datetime(2021, 5, 3, 13, 0, tzinfo=UTC),
        }
        headers = [
            _header("Dune - Frank Herbert yEnc (1/2)", number=3, size=100),
            _header("Dune - Frank Herbert yEnc (2/2)", number=5, size=120),
        ]
        sequential_conn = _FakeConn(headers, first=1, last=6, dates=_by_date(dates))
        sequential = nntp.search_headers(sequential_conn, "g", START, END, "Dune")

        main = _FakeConn(headers, first=1, last=6, dates=_by_date(dates))
        extras: list[_ClosableFakeConn] = []

        def factory():
            conn = _ClosableFakeConn(headers, first=1, last=6, dates=_by_date(dates))
            extras.append(conn)
            return conn

        parallel = nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert [_file_signature(entry) for entry in parallel] == [
            _file_signature(entry) for entry in sequential
        ]
        assert all(conn.closed for conn in extras)

    def test_empty_parallel_window_closes_boundary_connection(self):
        before_start = datetime(2021, 4, 1, 12, 0, tzinfo=UTC)
        main = _FakeConn([], first=1, last=4, dates=before_start)
        extras: list[_ClosableFakeConn] = []

        def factory():
            conn = _ClosableFakeConn([], first=1, last=4, dates=before_start)
            extras.append(conn)
            return conn

        results = nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert results == []
        assert len(extras) == 1
        assert extras[0].xover_ranges == []
        assert extras[0].closed

    def test_parallel_boundary_cancellation_closes_extra_connection(self):
        headers = [_header("Dune yEnc (1/1)", number=1)]
        main = _FakeConn(headers, first=1, last=4)
        extras: list[_ClosableFakeConn] = []

        class _BoundaryCancelConn(_ClosableFakeConn):
            def first_article_date_in_range(self, *args, **kwargs):
                raise nntp.NntpCancelledError("cancelled")

        def factory():
            conn = _BoundaryCancelConn(headers, first=1, last=4)
            extras.append(conn)
            return conn

        with pytest.raises(nntp.NntpCancelledError):
            nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert len(extras) == 1
        assert extras[0].closed

    def test_partial_extra_connection_failure_uses_remaining_connections(self, monkeypatch):
        monkeypatch.setattr(nntp, "XOVER_CHUNK", 2)
        headers = [
            _header("Dune - Frank Herbert yEnc (1/3)", number=1, size=100),
            _header("Dune - Frank Herbert yEnc (2/3)", number=3, size=100),
            _header("Dune - Frank Herbert yEnc (3/3)", number=5, size=120),
        ]
        main = _FakeConn(headers, first=1, last=6)
        extras: list[_ClosableFakeConn] = []
        calls = 0

        def factory():
            nonlocal calls
            calls += 1
            if calls == 3:
                msg = "too many connections"
                raise nntp.NntpError(msg)
            conn = _ClosableFakeConn(headers, first=1, last=6)
            extras.append(conn)
            return conn

        results = nntp.search_headers(main, "g", START, END, "Dune", connection_factory=factory)
        assert len(results) == 1
        assert [seg["part"] for seg in results[0]["segments"]] == [1, 2, 3]
        assert calls == 3
        assert len(extras) == 2
        assert all(conn.closed for conn in extras)

    def test_cancellation_aborts_before_xover(self):
        conn = _FakeConn([_header("Dune yEnc (1/1)", number=1)])
        with pytest.raises(nntp.NntpCancelledError):
            nntp.search_headers(conn, "g", START, END, "Dune", cancel_check=lambda: True)
        assert conn.xover_ranges == []

    def test_cancellation_between_chunks(self, monkeypatch):
        monkeypatch.setattr(nntp, "XOVER_CHUNK", 1)
        headers = [_header("Dune yEnc (1/1)", number=n) for n in range(1, 5)]
        conn = _FakeConn(headers, first=1, last=5)
        with pytest.raises(nntp.NntpCancelledError):
            # Cancel only once the first XOVER chunk has actually run.
            nntp.search_headers(
                conn, "g", START, END, "Dune", cancel_check=lambda: len(conn.xover_ranges) >= 1
            )
        assert len(conn.xover_ranges) == 1

    def test_xover_checks_cancel_between_response_lines(self):
        class _XoverConn(nntp.NntpConnection):
            def __init__(self, lines):
                self._lines = iter(lines)

            def _cmd(self, command, **kwargs):
                return "224"

            def _read_line(self, **kwargs):
                return next(self._lines)

        conn = _XoverConn(
            [
                "1\tsubj\tposter\tMon, 04 May 2021 08:00:00 +0000\t<m1@news>\t\t100\tref",
                "2\tsubj\tposter\tMon, 04 May 2021 08:00:00 +0000\t<m2@news>\t\t100\tref",
                ".",
            ]
        )
        calls = {"n": 0}

        def cancel_after_first_line():
            calls["n"] += 1
            return calls["n"] > 1

        seen: list[int] = []
        with pytest.raises(nntp.NntpCancelledError):
            for hdr in conn.xover(1, 2, cancel_check=cancel_after_first_line):
                seen.append(hdr["num"])
        assert seen == [1]

    def test_sparse_article_dates_keep_valid_boundaries(self):
        dates = {
            1: datetime(2021, 5, 4, 12, 0, tzinfo=UTC),
            3: datetime(2021, 5, 9, 12, 0, tzinfo=UTC),
        }
        conn = _FakeConn(
            [_header("Dune yEnc (1/1)", number=1)], first=1, last=3, dates=_by_date(dates)
        )
        results = nntp.search_headers(
            conn, "g", datetime(2021, 5, 3, tzinfo=UTC), datetime(2021, 5, 5, tzinfo=UTC), "Dune"
        )
        assert len(results) == 1
        assert conn.xover_ranges == [(1, 2)]

    def test_sparse_dates_boundary_functions_ignore_unreadable_tail(self):
        dates = {
            1: datetime(2021, 5, 4, 12, 0, tzinfo=UTC),
            3: datetime(2021, 5, 9, 12, 0, tzinfo=UTC),
        }
        conn = _FakeConn([], first=1, last=3, dates=_by_date(dates))
        target = datetime(2021, 5, 5, tzinfo=UTC)
        # The unreadable gap at ID 2 is kept inside both conservative bounds.
        assert nntp._first_article_on_or_after(conn, 1, 3, target) == 2
        assert nntp._last_article_on_or_before(conn, 1, 3, target) == 2

    def test_retention_gap_boundary_probe_cost_is_bounded(self):
        # Retained prefix 1..10000, gap 10001..899999, retained tail 900000..1000000.
        # A mid-gap probe must stop conservatively without crawling the retained prefix.
        dates = {
            **dict.fromkeys(range(1, 10_001), IN_WINDOW),
            **dict.fromkeys(range(900_000, 1_000_001), IN_WINDOW),
        }
        calls = {"n": 0}

        def lookup(article_id):
            calls["n"] += 1
            return dates.get(article_id)

        conn = _FakeConn([], first=1, last=1_000_000, dates=lookup)
        assert nntp._first_article_on_or_after(conn, 1, 1_000_000, START) == 1
        assert conn.probe_queries <= 10

    def test_midpoint_gap_does_not_force_whole_group_scan(self):
        # 10M group: mid-gap of 60 articles at ID 5,000,000; in-window headers at 9M-9.05M.
        early = datetime(2021, 5, 3, 12, 0, tzinfo=UTC)
        late = datetime(2021, 5, 6, 12, 0, tzinfo=UTC)

        def dates(article_id):
            if 5_000_000 <= article_id < 5_000_060:
                return None
            if article_id < 9_000_000:
                return early
            if article_id <= 9_050_000:
                return IN_WINDOW
            return late

        headers = [_header("Dune yEnc (1/1)", number=9_000_000)]
        conn = _FakeConn(headers, first=1, last=10_000_000, dates=dates)
        results = nntp.search_headers(conn, "g", START, END, "Dune")
        assert len(results) == 1
        assert len(conn.xover_ranges) <= 4
        assert conn.xover_ranges[0][0] == 9_000_000
        assert conn.xover_ranges[-1][1] == 9_050_000

    def test_article_date_propagates_connection_errors(self):
        class FailingConn(nntp.NntpConnection):
            def _cmd(self, *args, **kwargs):
                raise nntp.NntpError("NNTP read failed: TimeoutError")

        conn = object.__new__(FailingConn)
        with pytest.raises(nntp.NntpError, match="NNTP read failed"):
            conn.article_date(1)

    def test_cmd_rejects_unexpected_success_code(self):
        class FakeSocket:
            def sendall(self, data):
                pass

        conn = object.__new__(nntp.NntpConnection)
        conn.sock = FakeSocket()
        conn._read_line = lambda **kwargs: "224 overview follows"
        with pytest.raises(nntp.NntpError, match="Unexpected NNTP response"):
            conn._cmd("GROUP g", expected_codes=("211",))

    def test_expired_deadline_raises_timeout(self):
        conn = _FakeConn([_header("Dune yEnc (1/1)", number=1)])
        with pytest.raises(nntp.NntpError, match="timed out"):
            nntp.search_headers(conn, "g", START, END, "Dune", deadline=time.monotonic() - 1.0)


class TestFindRelease:
    @staticmethod
    def _patch_conn(monkeypatch, closed: list):
        class DummyConn:
            def __init__(self, *_a, **_k):
                pass

            def close(self):
                closed.append(True)

        monkeypatch.setattr(nntp, "NntpConnection", DummyConn)

    def test_widens_window_when_first_pass_empty(self, monkeypatch):
        calls = []
        closed = []

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append((start_dt, end_dt, query))
            if len(calls) < 2:
                return nntp.HeaderScanResult(complete=[], incomplete=0)
            return nntp.HeaderScanResult(
                complete=[
                    {
                        "expected_parts": 1,
                        "segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}],
                    }
                ],
                incomplete=0,
            )

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        created = datetime(2025, 12, 16, 12, 0, tzinfo=UTC)
        results = nntp.find_release(
            host="news.example", created_at=created, search_string="token123"
        )
        assert len(results.files) == 1
        assert results.incomplete == 0
        assert len(calls) == 2
        # Second window is wider than the first (1 day -> 5 days before).
        assert calls[1][0] < calls[0][0]
        assert closed == [True]

    def test_full_query_completes_wider_window_before_fallback_query(self, monkeypatch):
        calls = []
        closed = []
        full_entry = {
            "expected_parts": 1,
            "segments": [{"part": 1, "bytes": 1, "msg_id": "full@news"}],
        }

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append((query, start_dt))
            if query == "abook.link - token123" and len(calls) == 2:
                return nntp.HeaderScanResult(complete=[full_entry], incomplete=0)
            return nntp.HeaderScanResult(complete=[], incomplete=0)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        results = nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 12, 16, 12, 0, tzinfo=UTC),
            search_string="abook.link - token123",
        )
        assert results.files == [full_entry]
        assert len(calls) == 2
        assert [query for query, _start in calls] == ["abook.link - token123"] * 2
        assert calls[1][1] < calls[0][1]

    def test_fallback_query_runs_only_when_full_query_matches_nothing(self, monkeypatch):
        calls = []
        closed = []
        fallback_entry = {
            "expected_parts": 1,
            "segments": [{"part": 1, "bytes": 1, "msg_id": "tail@news"}],
        }

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append(query)
            if query == "token123":
                return nntp.HeaderScanResult(complete=[fallback_entry], incomplete=0)
            return nntp.HeaderScanResult(complete=[], incomplete=0)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        results = nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 12, 16, 12, 0, tzinfo=UTC),
            search_string="abook.link - token123",
        )
        assert results.files == [fallback_entry]
        assert calls == ["abook.link - token123", "abook.link - token123", "token123"]

    def test_legacy_prefixed_fallback_query_finds_release(self, monkeypatch):
        calls = []
        closed = []
        fallback_entry = {
            "expected_parts": 1,
            "segments": [{"part": 1, "bytes": 1, "msg_id": "legacy@news"}],
        }

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append(query)
            if query == "legacy-token123":
                return nntp.HeaderScanResult(complete=[fallback_entry], incomplete=0)
            return nntp.HeaderScanResult(complete=[], incomplete=0)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        results = nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 12, 16, 12, 0, tzinfo=UTC),
            search_string="abook.ws - legacy-token123",
        )
        assert results.files == [fallback_entry]
        assert results.incomplete == 0
        assert calls == [
            "abook.ws - legacy-token123",
            "abook.ws - legacy-token123",
            "legacy-token123",
        ]

    def test_later_window_failure_returns_saved_complete_files(self, monkeypatch):
        calls = []
        closed = []
        saved = {
            "expected_parts": 1,
            "segments": [{"part": 1, "bytes": 1, "msg_id": "saved@news"}],
        }

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append((start_dt, end_dt, query))
            if len(calls) == 1:
                return nntp.HeaderScanResult(complete=[saved], incomplete=2)
            msg = "Usenet header search timed out"
            raise nntp.NntpError(msg)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        results = nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 12, 16, 12, 0, tzinfo=UTC),
            search_string="token123",
        )
        assert results.files == [saved]
        assert results.incomplete == 2
        assert len(calls) == 2
        assert closed == [True]

    def test_later_window_failure_preserves_incomplete_only_result(self, monkeypatch):
        calls = []
        closed = []

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append(query)
            if len(calls) == 1:
                return nntp.HeaderScanResult(complete=[], incomplete=3)
            msg = "Usenet header search timed out"
            raise nntp.NntpError(msg)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        results = nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 12, 16, 12, 0, tzinfo=UTC),
            search_string="token123",
        )
        assert results.files == []
        assert results.incomplete == 3
        assert len(calls) == 2
        assert closed == [True]

    def test_later_window_failure_without_saved_files_raises(self, monkeypatch):
        calls = []
        closed = []

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append(query)
            msg = "Usenet header search timed out"
            raise nntp.NntpError(msg)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        with pytest.raises(nntp.NntpError, match="timed out"):
            nntp.find_release(
                host="news.example",
                created_at=datetime(2025, 12, 16, 12, 0, tzinfo=UTC),
                search_string="token123",
            )
        assert len(calls) == 1
        assert closed == [True]

    def test_widens_window_when_only_partial_matches_found(self, monkeypatch):
        calls = []
        closed = []
        nfo = {
            "expected_parts": 1,
            "segments": [{"part": 1, "bytes": 1, "msg_id": "nfo@news"}],
        }
        archive = {
            "expected_parts": 2,
            "segments": [
                {"part": 1, "bytes": 1, "msg_id": "a1@news"},
                {"part": 2, "bytes": 1, "msg_id": "a2@news"},
            ],
        }

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append((start_dt, end_dt, query))
            if len(calls) == 1:
                return nntp.HeaderScanResult(complete=[nfo], incomplete=1)
            return nntp.HeaderScanResult(complete=[nfo, archive], incomplete=0)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        results = nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 12, 16, 12, 0, tzinfo=UTC),
            search_string="token123",
        )
        assert len(calls) == 2
        assert results.files == [nfo, archive]
        assert results.incomplete == 0

    def test_returns_best_partial_when_every_window_is_incomplete(self, monkeypatch):
        calls = []
        closed = []
        nfo = {
            "expected_parts": 1,
            "segments": [{"part": 1, "bytes": 1, "msg_id": "nfo@news"}],
        }

        def fake_scan(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append((start_dt, end_dt, query))
            return nntp.HeaderScanResult(complete=[nfo], incomplete=1)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        results = nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 12, 16, 12, 0, tzinfo=UTC),
            search_string="token123",
        )
        assert len(calls) == 2
        assert results.files == [nfo]
        assert results.incomplete == 1

    def test_passes_cancel_check_into_search(self, monkeypatch):
        seen = {}

        def fake_scan(_conn, group, start_dt, end_dt, query, **kwargs):
            seen.update(kwargs)
            return nntp.HeaderScanResult(complete=[], incomplete=0)

        self._patch_conn(monkeypatch, [])

        def cancel_check():
            return False

        monkeypatch.setattr(nntp, "scan_headers", fake_scan)
        nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 1, 1, tzinfo=UTC),
            search_string="token123",
            cancel_check=cancel_check,
        )
        assert seen["cancel_check"] is cancel_check

    def test_empty_search_string_returns_empty(self):
        assert nntp.find_release(
            host="news.example", created_at=datetime(2025, 1, 1, tzinfo=UTC), search_string=" "
        ) == nntp.ReleaseSearch(files=[], incomplete=0)

    def test_connection_is_closed_on_error(self, monkeypatch):
        closed = []

        def boom(*_a, **_k):
            msg = "GROUP failed"
            raise nntp.NntpError(msg)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "scan_headers", boom)
        with pytest.raises(nntp.NntpError):
            nntp.find_release(
                host="news.example",
                created_at=datetime(2025, 1, 1, tzinfo=UTC),
                search_string="token123",
            )
        assert closed == [True]

    def test_cancelled_before_connect(self, monkeypatch):
        def fail_connect(*_a, **_k):
            msg = "should not connect"
            raise AssertionError(msg)

        monkeypatch.setattr(nntp, "NntpConnection", fail_connect)
        with pytest.raises(nntp.NntpCancelledError):
            nntp.find_release(
                host="news.example",
                created_at=datetime(2025, 1, 1, tzinfo=UTC),
                search_string="token123",
                cancel_check=lambda: True,
            )


def _complete_entry(**overrides):
    entry = {
        "poster": "Uploader <u@example.com>",
        "timestamp": 1620115200,
        "sample_subject": "Dune - Frank Herbert yEnc (1/2)",
        "total_bytes": 220,
        "expected_parts": 2,
        "segments": [
            {"part": 1, "bytes": 100, "msg_id": "msg1@news"},
            {"part": 2, "bytes": 120, "msg_id": "msg2@news"},
        ],
    }
    entry.update(overrides)
    return entry


class TestBuildNzb:
    @staticmethod
    def _results():
        return [
            _complete_entry(
                segments=[
                    {"part": 2, "bytes": 120, "msg_id": "msg2@news"},
                    {"part": 1, "bytes": 100, "msg_id": "msg1@news"},
                ]
            ),
            {
                "poster": "Uploader <u@example.com>",
                "timestamp": 1620115201,
                "sample_subject": "Dune - Frank Herbert.par2 yEnc (1/1)",
                "total_bytes": 30,
                "expected_parts": 1,
                "segments": [{"part": 1, "bytes": 30, "msg_id": "par1@news"}],
            },
        ]

    def test_nzb_structure(self):
        nzb = nntp.build_nzb(self._results(), "alt.binaries.mp3.abooks")
        assert nzb.startswith(b"<?xml")
        root = ET.fromstring(nzb)
        files = root.findall("nzb:file", NS)
        assert len(files) == 2
        first = files[0]
        assert first.get("poster") == "Uploader <u@example.com>"
        assert first.get("date") == "1620115200"
        assert first.find("nzb:groups/nzb:group", NS).text == "alt.binaries.mp3.abooks"
        segments = first.findall("nzb:segments/nzb:segment", NS)
        # Segments sorted by part number.
        assert [(seg.get("number"), seg.get("bytes"), seg.text) for seg in segments] == [
            ("1", "100", "msg1@news"),
            ("2", "120", "msg2@news"),
        ]

    def test_control_characters_are_stripped_from_xml(self):
        entry = _complete_entry(
            poster="Uploader\x01 <u@example.com>",
            sample_subject="Dune\x01 - Frank Herbert yEnc (1/1)",
        )
        nzb = nntp.build_nzb([entry], "alt.binaries.mp3.abooks")
        root = ET.fromstring(nzb)
        file_el = root.find("nzb:file", NS)
        assert file_el is not None
        assert "\x01" not in (file_el.get("poster") or "")
        assert "\x01" not in (file_el.get("subject") or "")

    def test_empty_results_raise(self):
        with pytest.raises(nntp.NntpError, match="No complete Usenet segments"):
            nntp.build_nzb([], "alt.binaries.mp3.abooks")

    def test_incomplete_result_is_rejected(self):
        broken = _complete_entry(segments=[{"part": 1, "bytes": 100, "msg_id": "msg1@news"}])
        with pytest.raises(nntp.NntpError):
            nntp.build_nzb([broken], "alt.binaries.mp3.abooks")

    def test_incomplete_results_are_skipped_next_to_valid_ones(self):
        broken = _complete_entry(segments=[{"part": 1, "bytes": 100, "msg_id": "msg1@news"}])
        valid = _complete_entry()
        nzb = nntp.build_nzb([broken, valid], "alt.binaries.mp3.abooks")
        root = ET.fromstring(nzb)
        assert len(root.findall("nzb:file", NS)) == 1
