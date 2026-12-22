"""Unit tests for the abook.link NNTP header search and NZB builder."""

from __future__ import annotations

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


def _header(subject: str, *, poster="Uploader <u@example.com>", number=1, size=100, msg=None):
    return {
        "num": number,
        "subject": subject,
        "poster": poster,
        "date": "Mon, 04 May 2021 08:00:00 +0000",
        "msg_id": msg or f"msg{number}@news",
        "bytes": size,
    }


class _FakeConn:
    def __init__(self, headers, *, first=100, last=200):
        self.headers = headers
        self.first = first
        self.last = last
        self.group = None

    def select_group(self, group):
        self.group = group
        return len(self.headers), self.first, self.last

    def xover(self, start_id, end_id):
        yield from self.headers


class TestSearchHeaders:
    def test_groups_segments_by_subject_and_poster(self, monkeypatch):
        monkeypatch.setattr(nntp, "_find_id_for_date", lambda *_a, **_k: 100)
        headers = [
            _header("Dune - Frank Herbert yEnc (1/2)", number=1, size=100),
            _header("Dune - Frank Herbert yEnc (2/2)", number=2, size=120),
            _header("Unrelated Post yEnc (1/1)", number=3, size=99),
        ]
        results = nntp.search_headers(
            _FakeConn(headers),
            "alt.binaries.mp3.abooks",
            datetime(2021, 5, 4, tzinfo=UTC),
            datetime(2021, 5, 5, tzinfo=UTC),
            "Dune",
        )
        assert len(results) == 1
        entry = results[0]
        assert entry["total_bytes"] == 220
        assert entry["expected_parts"] == 2
        assert [seg["part"] for seg in entry["segments"]] == [1, 2]
        assert [seg["msg_id"] for seg in entry["segments"]] == ["msg1@news", "msg2@news"]

    def test_match_is_case_insensitive_literal(self, monkeypatch):
        monkeypatch.setattr(nntp, "_find_id_for_date", lambda *_a, **_k: 100)
        headers = [_header("dune - frank herbert yEnc (1/1)", number=1)]
        results = nntp.search_headers(
            _FakeConn(headers),
            "g",
            datetime(2021, 5, 4, tzinfo=UTC),
            datetime(2021, 5, 5, tzinfo=UTC),
            "Dune",
        )
        assert len(results) == 1

    def test_regex_special_chars_are_literal(self, monkeypatch):
        monkeypatch.setattr(nntp, "_find_id_for_date", lambda *_a, **_k: 100)
        headers = [
            _header("C++ Primer yEnc (1/1)", number=1),
            _header("C Primer yEnc (1/1)", number=2),
        ]
        results = nntp.search_headers(
            _FakeConn(headers),
            "g",
            datetime(2021, 5, 4, tzinfo=UTC),
            datetime(2021, 5, 5, tzinfo=UTC),
            "C++",
        )
        assert len(results) == 1
        assert "C++" in results[0]["sample_subject"]


class TestFindRelease:
    def test_widens_window_when_first_pass_empty(self, monkeypatch):
        calls = []
        closed = []

        class DummyConn:
            def __init__(self, *_a, **_k):
                pass

            def close(self):
                closed.append(True)

        def fake_search(_conn, group, start_dt, end_dt, query):
            calls.append((start_dt, end_dt, query))
            if len(calls) < 2:
                return []
            return [{"segments": [{"part": 1, "bytes": 1, "msg_id": "m1@news"}]}]

        monkeypatch.setattr(nntp, "NntpConnection", DummyConn)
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

    def test_empty_search_string_returns_empty(self):
        assert (
            nntp.find_release(
                host="news.example", created_at=datetime(2025, 1, 1, tzinfo=UTC), search_string=" "
            )
            == []
        )

    def test_connection_is_closed_on_error(self, monkeypatch):
        closed = []

        class DummyConn:
            def __init__(self, *_a, **_k):
                pass

            def close(self):
                closed.append(True)

        def boom(*_a, **_k):
            msg = "GROUP failed"
            raise nntp.NntpError(msg)

        monkeypatch.setattr(nntp, "NntpConnection", DummyConn)
        monkeypatch.setattr(nntp, "search_headers", boom)
        with pytest.raises(nntp.NntpError):
            nntp.find_release(
                host="news.example",
                created_at=datetime(2025, 1, 1, tzinfo=UTC),
                search_string="token123",
            )
        assert closed == [True]


class TestBuildNzb:
    @staticmethod
    def _results():
        return [
            {
                "poster": "Uploader <u@example.com>",
                "timestamp": 1620115200,
                "sample_subject": "Dune - Frank Herbert yEnc (1/2)",
                "total_bytes": 220,
                "expected_parts": 2,
                "segments": [
                    {"part": 2, "bytes": 120, "msg_id": "msg2@news"},
                    {"part": 1, "bytes": 100, "msg_id": "msg1@news"},
                ],
            },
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

    def test_empty_results_still_valid_xml(self):
        root = ET.fromstring(nntp.build_nzb([], "alt.binaries.mp3.abooks"))
        assert root.tag == "{http://www.newzbin.com/DTD/2003/nzb}nzb"
