"""Tests for WebshareHandler: link resolution, streaming, cleanup on failure."""

import threading
from unittest.mock import MagicMock, patch

from shelfmark.core.models import DownloadTask
from shelfmark.download.network import get_session as _shared_session
from shelfmark.release_sources.webshare import handler as webshare_handler
from shelfmark.release_sources.webshare.api import WebshareError
from shelfmark.release_sources.webshare.handler import WebshareHandler


def _task(task_id="webshare:abc123", fmt="epub"):
    return DownloadTask(task_id=task_id, source="webshare", title="Krysar", format=fmt)


def _http_response(body: bytes, *, content_length=True):
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.headers = {"Content-Length": str(len(body))} if content_length else {}
    response.raise_for_status.return_value = None
    response.iter_content.return_value = [body[i : i + 4096] for i in range(0, len(body), 4096)]
    return response


def _run(
    tmp_path,
    *,
    file_link,
    body=b"x" * 20000,
    cancel=None,
    task=None,
    content_length=True,
    file_org="none",
):
    """Run one Webshare download into tmp_path and return its result with the status and progress mocks."""
    status = MagicMock()
    progress = MagicMock()
    cancel = cancel or threading.Event()
    with (
        patch.object(webshare_handler, "TMP_DIR", tmp_path),
        patch.object(
            webshare_handler.config,
            "get",
            side_effect=lambda k, d=None: file_org if k == "FILE_ORGANIZATION" else d,
        ),
        patch.object(webshare_handler, "get_credentials", return_value=("user", "pw")),
        patch.object(webshare_handler.WebshareClient, "file_link", side_effect=file_link),
        patch.object(
            _shared_session(),
            "get",
            return_value=_http_response(body, content_length=content_length),
        ),
    ):
        result = WebshareHandler().download(task or _task(), cancel, progress, status)
    return result, status, progress


def test_download_streams_file_named_after_link(tmp_path):
    idents = []

    def file_link(ident):
        idents.append(ident)
        return "https://dl.webshare.cz/abc/Krysar%20%28CZ%29.epub"

    result, _, progress = _run(tmp_path, file_link=file_link)

    expected = tmp_path / "Krysar (CZ).epub"
    assert result == str(expected)
    assert expected.read_bytes() == b"x" * 20000
    assert idents == ["abc123"]
    progress.assert_called_with(100.0)


def test_downloading_status_clears_resolving_message(tmp_path):
    _, status, _ = _run(tmp_path, file_link=lambda ident: "https://dl.webshare.cz/f.epub")

    # None would keep "Resolving Webshare link" on screen for the whole download.
    status.assert_any_call("downloading", "")


def test_progress_uses_release_size_without_content_length(tmp_path):
    task = _task()
    task.size = "40 KB"
    _, _, progress = _run(
        tmp_path,
        file_link=lambda ident: "https://dl.webshare.cz/f.epub",
        body=b"x" * 20480,
        task=task,
        content_length=False,
    )

    progress.assert_any_call(50.0)


def test_too_small_file_is_rejected_and_removed(tmp_path):
    result, status, _ = _run(
        tmp_path, file_link=lambda ident: "https://dl.webshare.cz/f.epub", body=b"tiny"
    )
    assert result is None
    assert not (tmp_path / "f.epub").exists()
    status.assert_called_with("error", "Webshare returned an invalid file")


def test_link_error_reports_message(tmp_path):
    def file_link(ident):
        msg = "File not found."
        raise WebshareError(msg, "FILE_LINK_FATAL_1")

    result, status, _ = _run(tmp_path, file_link=file_link)
    assert result is None
    status.assert_called_with("error", "File not found.")


def test_cancel_before_start(tmp_path):
    cancel = threading.Event()
    cancel.set()
    file_link = MagicMock()
    result, status, _ = _run(tmp_path, file_link=file_link, cancel=cancel)
    assert result is None
    file_link.assert_not_called()
    status.assert_called_with("cancelled", "Cancelled")


def test_a_replaced_attempt_leaves_the_file_at_the_shared_path(tmp_path):
    from shelfmark.core.queue import AttemptFlag

    cancel = AttemptFlag()
    retry_file = tmp_path / "Krysar (CZ).epub"
    retry_file.write_bytes(b"r" * 5000)

    def file_link(_ident):
        # Cancelled and queued again while the link was being resolved; the retry is already
        # downloading to the same path.
        cancel.replaced = True
        cancel.set()
        return "https://dl.webshare.cz/abc/Krysar%20%28CZ%29.epub"

    result, _, _ = _run(tmp_path, file_link=file_link, cancel=cancel)

    assert result is None
    assert retry_file.read_bytes() == b"r" * 5000


def test_rename_mode_isolates_two_releases_and_failure_keeps_other_file(tmp_path):
    from pathlib import Path

    task_a = DownloadTask(
        task_id="webshare:rel-a",
        source="webshare",
        title="Same Book",
        author="A. Author",
        year="2024",
        format="epub",
    )
    task_b = DownloadTask(
        task_id="webshare:rel-b",
        source="webshare",
        title="Same Book",
        author="A. Author",
        year="2024",
        format="epub",
    )

    res_a, _, _ = _run(
        tmp_path,
        file_link=lambda _i: "https://dl.webshare.cz/a.epub",
        body=b"a" * 20000,
        task=task_a,
        file_org="rename",
    )
    res_b, _, _ = _run(
        tmp_path,
        file_link=lambda _i: "https://dl.webshare.cz/b.epub",
        body=b"tiny",
        task=task_b,
        file_org="rename",
    )

    assert res_a is not None
    assert res_b is None
    path_a = Path(res_a)
    assert path_a.name == "A. Author - Same Book (2024).epub"
    assert path_a.read_bytes() == b"a" * 20000
    assert path_a.resolve().is_relative_to(tmp_path.resolve())
    # Only release A's subdirectory should remain in tmp_path.
    assert list(tmp_path.iterdir()) == [path_a.parent]
