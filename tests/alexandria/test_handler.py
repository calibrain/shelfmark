"""Tests for AlexandriaHandler: prepare, status polling, streaming, cancel and cleanup."""

import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from shelfmark.core.config import config
from shelfmark.core.models import DownloadTask
from shelfmark.core.queue import AttemptFlag
from shelfmark.release_sources.alexandria import handler as alexandria_handler
from shelfmark.release_sources.alexandria.handler import AlexandriaHandler, _progress_message

_RECORD_ID = "473d40b9629d69b60a48e2fd0dd30b9b"
_TOKEN = "bf62c1b16bf35428cd7a6c335e5c1cc3"
_BASE_URL = "http://192.168.1.7:8473"
_BODY = b"x" * 20480
_STAGED_NAME = "J. R. R. Tolkien - The Hobbit (2012).epub"


def _assert_staged(
    result: object, tmp_path: Path, record_id: str = _RECORD_ID, name: str = _STAGED_NAME
) -> Path:
    """Assert ``result`` is an attempt-private staging path and return it."""
    assert isinstance(result, str)
    path = Path(result)
    assert path.name == name
    assert path.parent.parent == tmp_path
    assert path.parent.name.startswith(f"alexandria_{record_id}_")
    return path


def _staged_files(tmp_path: Path) -> list[Path]:
    return [path for path in tmp_path.rglob("*") if path.is_file()]


def _task(task_id=f"alexandria:{_RECORD_ID}", fmt="epub"):
    return DownloadTask(
        task_id=task_id,
        source="alexandria",
        title="The Hobbit",
        author="J. R. R. Tolkien",
        year="2012",
        format=fmt,
        size="420.1 KB",
    )


def _prepared(**overrides):
    payload = {
        "url": f"/api/downloads/{_TOKEN}",
        "filename": "The Hobbit.epub",
        "bytes": len(_BODY),
    }
    payload.update(overrides)
    return payload


def _snapshot(**overrides):
    payload = {
        "peers": 0,
        "connecting": 0,
        "speed_bps": 0,
        "progress_bytes": 0,
        "total_bytes": 0,
        "finished": False,
    }
    payload.update(overrides)
    return payload


def _response(payload=None, *, status=200, body=b"", text=""):
    response = MagicMock()
    response.status_code = status
    response.headers = {}
    response.text = text
    if payload is not None:
        response.json.return_value = payload
    else:
        response.json.side_effect = ValueError("no json")
    response.iter_content.return_value = (
        [body[i : i + 4096] for i in range(0, len(body), 4096)] if body else []
    )
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    return response


class _FakeSession:
    """Minimal requests-session double routing the three Alexandria calls."""

    def __init__(
        self,
        *,
        prepared=None,
        post_response=None,
        statuses=None,
        stream=None,
        post_error=None,
        status_error=None,
        stream_error=None,
        on_status=None,
    ):
        self.prepared_response = post_response or _response(
            prepared if prepared is not None else _prepared()
        )
        self.statuses = list(statuses or [])
        self.stream = stream if stream is not None else _response(body=_BODY)
        self.post_error = post_error
        self.status_error = status_error
        self.stream_error = stream_error
        self.on_status = on_status
        self.post_calls = []
        self.status_calls = []
        self.stream_calls = []
        self.delete_calls = []
        self.delete_side_effect = None

    def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs))
        if self.post_error is not None:
            raise self.post_error
        return self.prepared_response

    def get(self, url, **kwargs):
        if url.endswith("/status"):
            self.status_calls.append((url, kwargs))
            if self.status_error is not None:
                raise self.status_error
            response = (
                self.statuses.pop(0) if self.statuses else _response(_snapshot(finished=True))
            )
            if isinstance(response, Exception):
                raise response
            if self.on_status is not None:
                self.on_status()
            return response
        self.stream_calls.append((url, kwargs))
        if self.stream_error is not None:
            raise self.stream_error
        return self.stream

    def delete(self, url, **kwargs):
        self.delete_calls.append((url, kwargs))
        if self.delete_side_effect is not None:
            raise self.delete_side_effect
        return _response(status=204)


def _run(
    tmp_path,
    session,
    *,
    task=None,
    cancel=None,
    config_values=None,
):
    status = MagicMock()
    progress = MagicMock()
    values = {
        "ALEXANDRIA_URL": _BASE_URL,
        "FILE_ORGANIZATION": "rename",
    }
    values.update(config_values or {})
    with (
        patch.object(alexandria_handler, "TMP_DIR", tmp_path),
        patch.object(alexandria_handler, "_POLL_INTERVAL", 0),
        patch.object(config, "get", side_effect=lambda k, d=None: values.get(k, d)),
        patch("shelfmark.download.network.get_session", return_value=session),
    ):
        result = AlexandriaHandler().download(
            task or _task(), cancel or threading.Event(), progress, status
        )
    return result, status, progress


def test_download_prepares_polls_and_streams_into_tmp_dir(tmp_path):
    session = _FakeSession(
        statuses=[
            _response(
                _snapshot(
                    peers=2,
                    speed_bps=2048,
                    progress_bytes=10240,
                    total_bytes=20480,
                    finished=False,
                )
            ),
            _response(
                _snapshot(
                    progress_bytes=20480,
                    total_bytes=20480,
                    finished=True,
                )
            ),
        ]
    )

    result, status, progress = _run(tmp_path, session)

    expected = _assert_staged(result, tmp_path)
    assert expected.read_bytes() == _BODY
    assert session.post_calls == [
        (f"{_BASE_URL}/api/downloads", {"json": {"id": _RECORD_ID}, "timeout": (10, 90)})
    ]
    assert [url for url, _ in session.status_calls] == [
        f"{_BASE_URL}/api/downloads/{_TOKEN}/status",
        f"{_BASE_URL}/api/downloads/{_TOKEN}/status",
    ]
    assert session.stream_calls == [
        (
            f"{_BASE_URL}/api/downloads/{_TOKEN}",
            {"stream": True, "timeout": (10, 60)},
        )
    ]
    assert session.delete_calls == [(f"{_BASE_URL}/api/downloads/{_TOKEN}", {"timeout": (5, 10)})]
    progress.assert_any_call(50.0)
    progress.assert_called_with(100.0)
    status.assert_any_call("resolving", "Fetching torrent metadata via Alexandria")
    status.assert_any_call("__activity_grace__", "105.0")
    status.assert_any_call("__activity_grace__", "0.0")
    status.assert_any_call("downloading", "")
    status.assert_any_call("downloading", "50% (2.0 KB/s · 2 peers)")
    assert not any(call.args[0] == "error" for call in status.call_args_list)


def test_download_uses_alexandria_filename_when_organization_none(tmp_path):
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))])
    result, _, _ = _run(
        tmp_path,
        session,
        config_values={"FILE_ORGANIZATION": "none"},
    )
    expected = _assert_staged(result, tmp_path, name="The Hobbit.epub")
    assert expected.read_bytes() == _BODY
    assert session.delete_calls


def test_download_sanitizes_alexandria_filename_when_organization_none(tmp_path):
    session = _FakeSession(
        prepared=_prepared(filename="../../evil/The Hobbit.epub"),
        statuses=[_response(_snapshot(finished=True))],
    )
    result, _, _ = _run(tmp_path, session, config_values={"FILE_ORGANIZATION": "none"})
    _assert_staged(result, tmp_path, name="The Hobbit.epub")
    assert not (tmp_path.parent / "evil").exists()


def test_download_falls_back_to_record_id_when_filename_missing(tmp_path):
    session = _FakeSession(
        prepared=_prepared(filename=""),
        statuses=[_response(_snapshot(finished=True))],
    )
    result, _, _ = _run(tmp_path, session, config_values={"FILE_ORGANIZATION": "none"})
    _assert_staged(result, tmp_path, name=f"{_RECORD_ID}.epub")


def test_download_cancel_before_start_releases_nothing(tmp_path):
    cancel = threading.Event()
    cancel.set()
    session = _FakeSession()
    result, status, _ = _run(tmp_path, session, cancel=cancel)

    assert result is None
    assert session.post_calls == []
    assert session.delete_calls == []
    status.assert_called_with("cancelled", "Cancelled")


def test_download_cancel_during_poll_releases_token(tmp_path):
    cancel = threading.Event()
    session = _FakeSession(
        statuses=[_response(_snapshot(progress_bytes=1024, total_bytes=20480))],
        on_status=cancel.set,
    )
    result, status, _ = _run(tmp_path, session, cancel=cancel)

    assert result is None
    assert session.stream_calls == []
    assert session.delete_calls == [(f"{_BASE_URL}/api/downloads/{_TOKEN}", {"timeout": (5, 10)})]
    status.assert_any_call("cancelled", "Cancelled")


def test_download_cancel_mid_stream_removes_partial_file(tmp_path):
    cancel = threading.Event()

    def chunks():
        yield b"x" * 4096
        cancel.set()
        yield b"y" * 4096

    stream = _response(body=_BODY)
    stream.iter_content.return_value = chunks()
    session = _FakeSession(
        statuses=[_response(_snapshot(finished=True))],
        stream=stream,
    )
    result, status, _ = _run(tmp_path, session, cancel=cancel)

    assert result is None
    assert not _staged_files(tmp_path)
    assert not list(tmp_path.iterdir())
    assert session.delete_calls
    status.assert_any_call("cancelled", "Cancelled")


def test_download_replaced_attempt_does_not_touch_replacement_staging(tmp_path):
    replacement_dir = tmp_path / f"alexandria_{_RECORD_ID}_replacement"
    replacement_dir.mkdir()
    replacement = replacement_dir / _STAGED_NAME
    replacement.write_bytes(b"retry" * 2000)
    cancel = AttemptFlag()

    def enter(_response_self=None):
        # The retry was queued while the finished status was being polled.
        cancel.replaced = True
        cancel.set()
        return stream

    stream = _response(body=_BODY)
    stream.__enter__.side_effect = enter
    session = _FakeSession(
        statuses=[_response(_snapshot(finished=True))],
        stream=stream,
    )
    result, _, _ = _run(tmp_path, session, cancel=cancel)

    assert result is None
    assert replacement.read_bytes() == b"retry" * 2000
    assert list(tmp_path.iterdir()) == [replacement_dir]


def test_download_prepare_error_reports_and_skips_status(tmp_path):
    session = _FakeSession(
        post_response=_response({"error": "This requires 308.36 GiB to be downloaded."}, status=400)
    )
    result, status, _ = _run(tmp_path, session)

    assert result is None
    assert session.status_calls == []
    assert session.delete_calls == []
    status.assert_called_with("error", "This requires 308.36 GiB to be downloaded.")


def test_download_prepare_connection_error_reports(tmp_path):
    session = _FakeSession(post_error=requests.ConnectionError("connection refused"))
    result, status, _ = _run(tmp_path, session)

    assert result is None
    assert session.delete_calls == []
    assert status.call_args.args[0] == "error"
    assert "Alexandria download failed: connection refused" in status.call_args.args[1]


def test_download_invalid_prepare_link_is_rejected(tmp_path):
    session = _FakeSession(prepared=_prepared(url="/api/downloads/not-a-token"))
    result, status, _ = _run(tmp_path, session)

    assert result is None
    assert session.status_calls == []
    assert session.delete_calls == []
    status.assert_called_with("error", "Alexandria returned an invalid download link")


def test_download_invalid_record_id_is_rejected(tmp_path):
    session = _FakeSession()
    result, status, _ = _run(tmp_path, session, task=_task(task_id="alexandria:"))

    assert result is None
    assert session.post_calls == []
    status.assert_called_with("error", "Invalid Alexandria release id")


def test_download_status_error_reports_and_releases_token(tmp_path):
    session = _FakeSession(
        statuses=[
            _response(
                _snapshot(
                    progress_bytes=1024,
                    total_bytes=20480,
                    error="torrent entered an error state",
                )
            )
        ]
    )
    result, status, _ = _run(tmp_path, session)

    assert result is None
    assert session.stream_calls == []
    assert session.delete_calls == [(f"{_BASE_URL}/api/downloads/{_TOKEN}", {"timeout": (5, 10)})]
    status.assert_called_with("error", "torrent entered an error state")


def test_download_status_http_error_reports_and_releases_token(tmp_path):
    session = _FakeSession(statuses=[_response({"error": "download link expired"}, status=404)])
    result, status, _ = _run(tmp_path, session)

    assert result is None
    status.assert_called_with("error", "download link expired")
    assert session.delete_calls


def test_download_stream_http_error_cleans_up(tmp_path):
    session = _FakeSession(
        statuses=[_response(_snapshot(finished=True))],
        stream=_response({"error": "this file is not downloaded yet"}, status=500),
    )
    result, status, _ = _run(tmp_path, session)

    assert result is None
    assert status.call_args.args == ("error", "this file is not downloaded yet")
    assert not list(tmp_path.iterdir())
    assert session.delete_calls


def test_download_stream_connection_error_cleans_up(tmp_path):
    session = _FakeSession(
        statuses=[_response(_snapshot(finished=True))],
        stream_error=requests.ConnectionError("reset by peer"),
    )
    result, status, _ = _run(tmp_path, session)

    assert result is None
    assert status.call_args.args[0] == "error"
    assert "Alexandria download failed: reset by peer" in status.call_args.args[1]
    assert not list(tmp_path.iterdir())
    assert session.delete_calls


def test_download_too_small_file_is_rejected_and_removed(tmp_path):
    session = _FakeSession(
        statuses=[_response(_snapshot(finished=True))],
        stream=_response(body=b"tiny"),
    )
    result, status, _ = _run(tmp_path, session)

    assert result is None
    assert status.call_args.args == ("error", "Alexandria returned an invalid file")
    assert not list(tmp_path.iterdir())
    assert session.delete_calls


def test_download_hostile_format_cannot_escape_tmp_dir(tmp_path):
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    (tmp_path / "config").mkdir()
    task = _task(fmt="/../config/x")
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))])
    result, _, _ = _run(tmp_dir, session, task=task)

    assert not (tmp_path / "config" / "x").exists()
    assert isinstance(result, str)
    assert result.startswith(str(tmp_dir))


def test_release_token_failure_is_ignored(tmp_path):
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))])
    session.delete_side_effect = requests.ConnectionError("gone")
    result, _, _ = _run(tmp_path, session)
    assert isinstance(result, str)


def test_progress_message_is_static_while_nothing_arrives():
    assert _progress_message(0.0, _snapshot(peers=0, connecting=4)) == "Waiting for peers"
    # A peer 0 <-> 1 churn on a 0-byte fetch must produce the same message, otherwise the
    # changed status counts as activity and resets the stall watchdog forever.
    assert _progress_message(0.0, _snapshot(peers=1, connecting=2, speed_bps=0)) == (
        "Waiting for peers"
    )
    assert _progress_message(0.0, _snapshot(peers=3, connecting=2, speed_bps=0)) == (
        "Waiting for peers"
    )


def test_progress_message_keeps_stall_readable_without_speed_or_peer_churn():
    assert _progress_message(37.0, _snapshot(progress_bytes=1024, total_bytes=4096)) == "37%"


def test_progress_message_includes_speed_and_peers_while_moving():
    snapshot = _snapshot(progress_bytes=10240, total_bytes=20480, peers=4, speed_bps=1258291)
    assert _progress_message(50.0, snapshot) == "50% (1.2 MB/s · 4 peers)"


def test_progress_message_uses_singular_peer_label():
    snapshot = _snapshot(progress_bytes=10240, total_bytes=20480, peers=1, speed_bps=1258291)
    assert _progress_message(50.0, snapshot) == "50% (1.2 MB/s · 1 peer)"


def test_distinct_records_with_identical_metadata_stage_separately(tmp_path):
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))])
    first, _, _ = _run(tmp_path, session, task=_task(task_id=f"alexandria:{_RECORD_ID}"))
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))])
    second, _, _ = _run(tmp_path, session, task=_task(task_id="alexandria:otherrecord"))

    first_path = _assert_staged(first, tmp_path)
    second_path = _assert_staged(second, tmp_path, record_id="otherrecord")
    assert first_path.parent != second_path.parent
    assert first_path.read_bytes() == _BODY
    assert second_path.read_bytes() == _BODY


def test_overlapping_attempts_for_same_record_stage_separately(tmp_path):
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))])
    first, _, _ = _run(tmp_path, session)
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))])
    second, _, _ = _run(tmp_path, session)

    first_path = _assert_staged(first, tmp_path)
    second_path = _assert_staged(second, tmp_path)
    assert first_path.parent != second_path.parent
    assert first_path.read_bytes() == _BODY
    assert second_path.read_bytes() == _BODY


def test_download_reports_stream_activity_as_bytes_arrive(tmp_path):
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))])
    with patch.object(alexandria_handler, "_ACTIVITY_REPORT_BYTES", 4096):
        result, status, _ = _run(tmp_path, session)

    assert result is not None
    messages = [call.args for call in status.call_args_list]
    assert ("downloading", "Streaming file (4.0 KB)") in messages
    assert ("downloading", "Streaming file (20.0 KB)") in messages


def test_download_replaced_attempt_cleans_up_its_own_staging(tmp_path):
    replacement_dir = tmp_path / f"alexandria_{_RECORD_ID}_replacement"
    replacement_dir.mkdir()
    replacement = replacement_dir / _STAGED_NAME
    replacement.write_bytes(b"retry" * 2000)
    cancel = AttemptFlag()
    stream = _response(body=b"tiny")

    def replaced(_self, *args):
        cancel.replaced = True
        cancel.set()
        return False

    stream.__exit__.side_effect = replaced
    session = _FakeSession(
        statuses=[_response(_snapshot(finished=True))],
        stream=stream,
    )
    result, status, _ = _run(tmp_path, session, cancel=cancel)

    assert result is None
    assert status.call_args.args == ("error", "Alexandria returned an invalid file")
    assert replacement.read_bytes() == b"retry" * 2000
    assert list(tmp_path.iterdir()) == [replacement_dir]


def test_discard_staged_download_removes_only_private_staged_files(tmp_path):
    private_dir = tmp_path / f"alexandria_{_RECORD_ID}_12345678"
    private_dir.mkdir()
    private = private_dir / _STAGED_NAME
    private.write_bytes(_BODY)
    shared = tmp_path / _STAGED_NAME
    shared.write_bytes(_BODY)
    foreign_dir = tmp_path / "other_12345678"
    foreign_dir.mkdir()
    foreign = foreign_dir / _STAGED_NAME
    foreign.write_bytes(_BODY)

    with patch.object(alexandria_handler, "TMP_DIR", tmp_path):
        handler = AlexandriaHandler()
        handler.discard_staged_download(_task(), str(shared))
        handler.discard_staged_download(_task(), str(foreign))
        assert shared.exists()
        assert foreign.exists()
        assert private.exists()
        handler.discard_staged_download(_task(), str(private))

    assert not private.exists()
    assert not private_dir.exists()
    assert shared.exists()
    assert foreign.exists()


@pytest.mark.parametrize("success", [True, False])
def test_post_process_cleanup_removes_empty_private_staging_dir(tmp_path, success):
    staging_dir = tmp_path / f"alexandria_{_RECORD_ID}_12345678"
    staging_dir.mkdir()
    staged = staging_dir / _STAGED_NAME
    task = _task()
    task.staged_path = str(staged)

    with patch.object(alexandria_handler, "TMP_DIR", tmp_path):
        AlexandriaHandler().post_process_cleanup(task, success=success)

    assert not staging_dir.exists()


def test_post_process_cleanup_keeps_unimported_file_for_retry(tmp_path):
    staging_dir = tmp_path / f"alexandria_{_RECORD_ID}_12345678"
    staging_dir.mkdir()
    staged = staging_dir / _STAGED_NAME
    staged.write_bytes(_BODY)
    task = _task()
    task.staged_path = str(staged)

    with patch.object(alexandria_handler, "TMP_DIR", tmp_path):
        handler = AlexandriaHandler()
        handler.post_process_cleanup(task, success=True)
        handler.post_process_cleanup(task, success=False)

    assert staged.read_bytes() == _BODY
    assert staging_dir.exists()


def test_post_process_cleanup_ignores_shared_and_foreign_dirs(tmp_path):
    shared = tmp_path / _STAGED_NAME
    shared.write_bytes(_BODY)
    foreign_dir = tmp_path / "other_12345678"
    foreign_dir.mkdir()
    foreign = foreign_dir / _STAGED_NAME
    foreign.write_bytes(_BODY)

    with patch.object(alexandria_handler, "TMP_DIR", tmp_path):
        handler = AlexandriaHandler()
        for staged in (shared, foreign):
            task = _task()
            task.staged_path = str(staged)
            handler.post_process_cleanup(task, success=True)

    assert foreign_dir.exists()
    assert tmp_path.exists()


def test_stream_reads_small_chunks_so_slow_transfers_report_activity(tmp_path):
    stream = _response(body=b"x" * 20480)
    session = _FakeSession(statuses=[_response(_snapshot(finished=True))], stream=stream)

    result, _, _ = _run(tmp_path, session)

    assert result is not None
    chunk_size = stream.iter_content.call_args.kwargs["chunk_size"]
    assert 0 < chunk_size <= 4096
