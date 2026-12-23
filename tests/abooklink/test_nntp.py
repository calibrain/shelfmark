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

    def test_plain_search_string(self):
        assert nntp.derive_queries("  plainstring99 ") == ["plainstring99"]

    def test_empty(self):
        assert nntp.derive_queries("   ") == []

    def test_tail_too_short_is_not_added(self):
        assert nntp.derive_queries("abook.link - abc") == ["abook.link - abc"]


class TestNntpConnectionValidation:
    def test_username_line_break_rejected(self):
        with pytest.raises(nntp.NntpError, match="username contains a line break"):
            nntp.NntpConnection("news.example", username="user\nQUIT")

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

    def select_group(self, group):
        self.group = group
        return len(self.headers), self.first, self.last

    def article_date(self, article_id):
        if callable(self.dates):
            return self.dates(article_id)
        if isinstance(self.dates, dict):
            return self.dates.get(article_id)
        return self.dates

    def xover(self, start_id, end_id, *, cancel_check=None, deadline=None):
        self.xover_ranges.append((start_id, end_id))
        for hdr in self.headers:
            if start_id <= hdr["num"] <= end_id:
                yield hdr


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
            [_header("Dune yEnc (1/1)", number=1)],
            first=1,
            last=1,
            dates=datetime(2022, 1, 1, tzinfo=UTC),
        )
        assert nntp.search_headers(conn, "g", START, END, "Dune") == []
        assert conn.xover_ranges == []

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
        assert len(conn.xover_ranges) == (last_id - 1) // chunk + 1
        assert conn.xover_ranges[0] == (1, chunk)
        assert conn.xover_ranges[-1] == (last_id, last_id)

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

            def _cmd(self, command):
                return "224"

            def _read_line(self):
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
        assert conn.xover_ranges == [(1, 1)]

    def test_sparse_dates_boundary_functions_ignore_unreadable_tail(self):
        dates = {
            1: datetime(2021, 5, 4, 12, 0, tzinfo=UTC),
            3: datetime(2021, 5, 9, 12, 0, tzinfo=UTC),
        }
        conn = _FakeConn([], first=1, last=3, dates=_by_date(dates))
        target = datetime(2021, 5, 5, tzinfo=UTC)
        assert nntp._first_article_on_or_after(conn, 1, 3, target) == 3
        assert nntp._last_article_on_or_before(conn, 1, 3, target) == 1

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

        def fake_search(_conn, group, start_dt, end_dt, query, **_kwargs):
            calls.append((start_dt, end_dt, query))
            if len(calls) < 2:
                return []
            return [
                {
                    "expected_parts": 1,
                    "segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}],
                }
            ]

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "search_headers", fake_search)
        created = datetime(2025, 12, 16, 12, 0, tzinfo=UTC)
        results = nntp.find_release(
            host="news.example", created_at=created, search_string="token123"
        )
        assert len(results) == 1
        assert len(calls) == 2
        # Second window is wider than the first (1 day -> 5 days before).
        assert calls[1][0] < calls[0][0]
        assert closed == [True]

    def test_passes_cancel_check_into_search(self, monkeypatch):
        seen = {}

        def fake_search(_conn, group, start_dt, end_dt, query, **kwargs):
            seen.update(kwargs)
            return []

        self._patch_conn(monkeypatch, [])

        def cancel_check():
            return False

        monkeypatch.setattr(nntp, "search_headers", fake_search)
        nntp.find_release(
            host="news.example",
            created_at=datetime(2025, 1, 1, tzinfo=UTC),
            search_string="token123",
            cancel_check=cancel_check,
        )
        assert seen["cancel_check"] is cancel_check

    def test_empty_search_string_returns_empty(self):
        assert (
            nntp.find_release(
                host="news.example", created_at=datetime(2025, 1, 1, tzinfo=UTC), search_string=" "
            )
            == []
        )

    def test_connection_is_closed_on_error(self, monkeypatch):
        closed = []

        def boom(*_a, **_k):
            msg = "GROUP failed"
            raise nntp.NntpError(msg)

        self._patch_conn(monkeypatch, closed)
        monkeypatch.setattr(nntp, "search_headers", boom)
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
