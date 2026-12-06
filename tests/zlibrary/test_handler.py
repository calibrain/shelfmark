"""Tests for ZLibraryHandler: link resolution, staging, failures and the daily limit."""

import threading
from tempfile import SpooledTemporaryFile
from unittest.mock import MagicMock, patch

import pytest

from shelfmark.core.models import DownloadTask
from shelfmark.release_sources.zlibrary import handler as zlibrary_handler
from shelfmark.release_sources.zlibrary.api import ZLibraryClient, ZLibraryLimitError
from shelfmark.release_sources.zlibrary.handler import ZLibraryHandler

_LINK = "https://cdn.example/books/abc.epub?sig=1"


def _task(task_id="zlibrary:1000001:a1b2c3"):
    return DownloadTask(
        task_id=task_id,
        source="zlibrary",
        title="Example Book",
        author="Jane Example",
        format="epub",
        size="5.00 MB",
    )


def _spooled(nbytes=20000):
    buffer = SpooledTemporaryFile()
    buffer.write(b"x" * nbytes)  # download_url returns the buffer positioned at its end
    return buffer


def _run(tmp_path, *, file_link=None, download_url=None, limit_check=None, task=None, cancel=None):
    status = MagicMock()
    cancel = cancel or threading.Event()
    client = MagicMock(spec=ZLibraryClient)
    client.file_link.side_effect = file_link or (lambda book_id, book_hash: _LINK)
    client.raise_if_limit_reached.side_effect = limit_check
    download = MagicMock(side_effect=download_url or (lambda *a, **k: _spooled()))
    with (
        patch.object(zlibrary_handler, "TMP_DIR", tmp_path),
        patch.object(
            zlibrary_handler.config,
            "get",
            side_effect=lambda k, d=None: "none" if k == "FILE_ORGANIZATION" else d,
        ),
        patch.object(zlibrary_handler, "build_client", return_value=client),
        patch.object(zlibrary_handler.downloader, "download_url", download),
    ):
        result = ZLibraryHandler().download(task or _task(), cancel, MagicMock(), status)
    return result, status, client, download


def test_download_resolves_link_and_stages_file(tmp_path):
    result, status, client, download = _run(tmp_path)

    expected = tmp_path / "zlibrary-1000001.epub"
    assert result == str(expected)
    assert expected.read_bytes() == b"x" * 20000
    client.file_link.assert_called_once_with("1000001", "a1b2c3")
    args, kwargs = download.call_args
    assert args[0] == _LINK
    assert args[1] == "5.00 MB"
    assert kwargs == {"spool_to_disk": True}
    status.assert_any_call("resolving", "Resolving Z-Library link")


@pytest.mark.parametrize(
    "task_id", ["zlibrary:1", "zlibrary:1:a/b", "libgen:1000001:a1b2c3", "1000001:a1b2c3"]
)
def test_malformed_task_id_fails_without_requests(tmp_path, task_id):
    result, status, client, download = _run(tmp_path, task=_task(task_id))

    assert result is None
    status.assert_called_with("error", "Not a Z-Library release")
    client.file_link.assert_not_called()
    download.assert_not_called()


def test_daily_limit_from_link_resolution_is_reported(tmp_path):
    def file_link(book_id, book_hash):
        msg = "Z-Library daily download limit reached (10 of 10 used today)"
        raise ZLibraryLimitError(msg)

    result, status, _, download = _run(tmp_path, file_link=file_link)

    assert result is None
    status.assert_called_with(
        "error", "Z-Library daily download limit reached (10 of 10 used today)"
    )
    download.assert_not_called()


def test_failed_fetch_checks_the_daily_limit(tmp_path):
    def limit_check():
        msg = "Z-Library daily download limit reached (5 of 5 used today)"
        raise ZLibraryLimitError(msg)

    result, status, _, _ = _run(
        tmp_path, download_url=lambda *a, **k: None, limit_check=limit_check
    )

    assert result is None
    status.assert_called_with("error", "Z-Library daily download limit reached (5 of 5 used today)")


def test_failed_fetch_under_the_limit_is_a_plain_failure(tmp_path):
    result, status, client, _ = _run(tmp_path, download_url=lambda *a, **k: None)

    assert result is None
    client.raise_if_limit_reached.assert_called_once()
    status.assert_called_with("error", "Z-Library download failed")


def test_tiny_file_is_rejected(tmp_path):
    result, status, _, _ = _run(tmp_path, download_url=lambda *a, **k: _spooled(500))

    assert result is None
    status.assert_called_with("error", "Z-Library returned an invalid file")
    assert list(tmp_path.iterdir()) == []


def test_cancel_before_start_does_nothing(tmp_path):
    cancel = threading.Event()
    cancel.set()

    result, status, client, _ = _run(tmp_path, cancel=cancel)

    assert result is None
    status.assert_called_with("cancelled", "Cancelled")
    client.file_link.assert_not_called()
