"""Alexandria download handler - streams one book through Alexandria's download API.

Selected by ``get_handler(task.source)`` for ``source == "alexandria"``. A record's
magnet points into a multi-file Anna's Archive collection torrent, so Shelfmark does
not hand it to a torrent client: Alexandria's own ``POST /api/downloads`` fetches only
the single member (plus covering pieces) into memory and streams it back. This handler
prepares the download, polls its status for progress, then streams the finished file
into ``TMP_DIR`` for the orchestrator to post-process.
"""

import hashlib
import re
import string
import time
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import requests

from shelfmark.config.env import TMP_DIR
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import build_filename, normalize_format, resolve_staged_path
from shelfmark.download import network
from shelfmark.download.activity import release_activity_grace, request_activity_grace
from shelfmark.release_sources import DownloadHandler, register_handler
from shelfmark.release_sources.alexandria.source import get_base_url

if TYPE_CHECKING:
    from collections.abc import Callable
    from threading import Event

    from shelfmark.core.models import DownloadTask
    from shelfmark.release_sources import HandoffResult

logger = setup_logger(__name__)

_MIN_VALID_FILE_SIZE = 10 * 1024
# Small reads: requests.iter_content can wait for the full chunk size before yielding, so
# a large chunk delays both the cancel check and the activity report on slow transfers.
_CHUNK_SIZE = 4 * 1024
# While streaming, report received bytes often enough to keep the orchestrator's stall
# watchdog satisfied on a slow-but-moving transfer.
_ACTIVITY_REPORT_BYTES = 1024 * 1024
_ACTIVITY_REPORT_SECONDS = 5.0
_POLL_INTERVAL = 1.5
_PREPARE_TIMEOUT = (10, 90)
_PREPARE_GRACE_SECONDS = 105.0
_STATUS_TIMEOUT = (5, 10)
_STREAM_TIMEOUT = (10, 60)
_CANCEL_TIMEOUT = (5, 10)
_TOKEN_LENGTH = 32
_HEX_DIGITS = frozenset(string.hexdigits)


class _AlexandriaError(Exception):
    """A download failure with a message fit to show the user."""


def _record_id(task_id: str) -> str:
    """Strip the ``alexandria:`` queue-key prefix back to the bare record id."""
    return task_id.split(":", 1)[-1].strip()


def _token_from_url(url: object) -> str | None:
    """Return the download token from a prepared ``/api/downloads/<token>`` URL."""
    if not isinstance(url, str):
        return None
    token = url.rstrip("/").rsplit("/", 1)[-1]
    if len(token) != _TOKEN_LENGTH or any(ch not in _HEX_DIGITS for ch in token):
        return None
    return token


def _error_text(response: requests.Response) -> str | None:
    """Read Alexandria's JSON ``error`` message from a failed response, if present."""
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:300] or None
    if isinstance(payload, dict):
        detail = payload.get("error")
        if isinstance(detail, str) and detail.strip():
            return detail.strip()
    return None


def _non_negative_int(value: object) -> int | None:
    """Return ``value`` as a non-negative int, or None if it is not a number."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return int(value)


def _format_speed(bytes_per_second: int) -> str:
    """Human-readable transfer speed."""
    size = float(bytes_per_second)
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB/s"
    if size >= 1024:
        return f"{size / 1024:.1f} KB/s"
    return f"{bytes_per_second} B/s"


def _progress_message(percent: float, snapshot: dict[str, Any]) -> str:
    """Short status line shown beside the progress bar while Alexandria fetches.

    A changed status message counts as download activity and resets Shelfmark's stall
    watchdog, so it stays a single static line while no bytes arrive: a fluctuating peer
    count (0 <-> 1) on a 0-byte torrent must not make a stalled fetch immortal. Speed and
    peers appear only once bytes are moving.
    """
    arrived = _non_negative_int(snapshot.get("progress_bytes")) or 0
    peers = _non_negative_int(snapshot.get("peers")) or 0
    if arrived == 0:
        return "Waiting for peers"
    message = f"{percent:.0f}%"
    speed = _non_negative_int(snapshot.get("speed_bps"))
    if speed:
        message += f" ({_format_speed(speed)}"
        if peers:
            peer_label = "peer" if peers == 1 else "peers"
            message += f" · {peers} {peer_label}"
        message += ")"
    return message


def _format_bytes(count: int) -> str:
    """Human-readable byte count for the streaming status line."""
    size = float(count)
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{count} B"


def _stream_activity_callback(
    status_callback: Callable[[str, str | None], None],
) -> Callable[[int], None]:
    """Status reporter whose message changes with the bytes received while streaming."""

    def report(received: int) -> None:
        status_callback("downloading", f"Streaming file ({_format_bytes(received)})")

    return report


def _staging_dir(task: DownloadTask) -> Path:
    """Private staging directory for this attempt, keeping the book basename intact.

    Distinct records can share metadata (and therefore a basename), and an attempt
    replaced mid-flight can overlap its replacement for the same record. Each attempt
    therefore gets its own directory so no two attempts ever open, truncate or clean up
    the same staged file; the basename inside stays exactly what the naming template or
    Alexandria's filename dictates.
    """
    record_id = _record_id(task.task_id)
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", record_id).strip("._")[:64]
    if not safe_id:
        safe_id = hashlib.blake2b(record_id.encode(), digest_size=8).hexdigest()
    staging_dir = TMP_DIR / f"alexandria_{safe_id}_{uuid4().hex[:8]}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    return staging_dir


def _is_owned_staging_path(path: Path) -> bool:
    """Whether ``path`` lives in an Alexandria attempt-private staging directory."""
    try:
        parent = path.parent.resolve()
        return parent.parent == TMP_DIR.resolve() and parent.name.startswith("alexandria_")
    except OSError:
        return False


def _staged_path(task: DownloadTask, prepared: dict[str, Any]) -> Path:
    """Staging path: the naming template, or Alexandria's own file name for "none"."""
    staging_dir = _staging_dir(task)
    if config.get("FILE_ORGANIZATION", "rename") != "none":
        return resolve_staged_path(
            staging_dir, build_filename(task.title, task.author, task.year, task.format)
        )
    filename = prepared.get("filename")
    name = PurePosixPath(filename.replace("\\", "/")).name if isinstance(filename, str) else ""
    if not name or name in {".", ".."}:
        extension = normalize_format(task.format) or "bin"
        name = f"{_record_id(task.task_id) or 'book'}.{extension}"
    return resolve_staged_path(staging_dir, name)


@register_handler("alexandria")
class AlexandriaHandler(DownloadHandler):
    """Download handler for Alexandria search releases."""

    def download(
        self,
        task: DownloadTask,
        cancel_flag: Event,
        progress_callback: Callable[[float], None],
        status_callback: Callable[[str, str | None], None],
    ) -> str | None:
        """Fetch the record's single file through Alexandria and stage it in TMP_DIR."""
        base_url = get_base_url()
        record_id = _record_id(task.task_id)
        token: str | None = None
        book_path: Path | None = None
        try:
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
                return None
            if not record_id:
                status_callback("error", "Invalid Alexandria release id")
                return None
            if not base_url:
                status_callback("error", "Alexandria URL is not configured")
                return None

            status_callback("resolving", "Fetching torrent metadata via Alexandria")
            request_activity_grace(status_callback, _PREPARE_GRACE_SECONDS)
            try:
                prepared = self._prepare(base_url, record_id)
            finally:
                release_activity_grace(status_callback)
            token = _token_from_url(prepared.get("url"))
            if token is None:
                status_callback("error", "Alexandria returned an invalid download link")
                return None
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
                return None

            status_callback("downloading", "")
            if not self._wait_for_download(
                base_url, token, cancel_flag, progress_callback, status_callback
            ):
                return None

            book_path = _staged_path(task, prepared)
            if not self._stream(
                base_url,
                token,
                book_path,
                cancel_flag,
                _stream_activity_callback(status_callback),
            ):
                self._remove_staged(book_path)
                status_callback("cancelled", "Cancelled")
                return None
            if book_path.stat().st_size < _MIN_VALID_FILE_SIZE:
                self._remove_staged(book_path)
                status_callback("error", "Alexandria returned an invalid file")
                return None
            progress_callback(100.0)
            return str(book_path)
        except _AlexandriaError as exc:
            self._remove_staged(book_path)
            status_callback("error", str(exc))
            return None
        except (requests.exceptions.RequestException, OSError, ValueError) as exc:
            self._remove_staged(book_path)
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
            else:
                logger.warning("Alexandria download failed for %s: %s", record_id, exc)
                status_callback("error", f"Alexandria download failed: {exc}")
            return None
        finally:
            if token is not None:
                self._release_token(base_url, token)

    def discard_staged_download(self, task: DownloadTask, temp_path: str | HandoffResult) -> None:
        """Remove this attempt's private staging file when the orchestrator discards it.

        Used for replaced and cancelled attempts; the path lives in this attempt's own
        directory, so cleanup never touches another attempt's workspace.
        """
        if not isinstance(temp_path, str):
            return
        path = Path(temp_path)
        if _is_owned_staging_path(path):
            self._remove_staged(path)

    def post_process_cleanup(self, task: DownloadTask, *, success: bool) -> None:
        """Remove the attempt's private staging dir once its file is no longer needed.

        Runs after a successful import or a cancellation during post-processing. Only an
        empty directory is removed: a failed import keeps the staged file for a retry, and
        ``rmdir`` leaves any nonempty directory (with those files) intact.
        """
        staged = task.staged_path
        if not isinstance(staged, str) or not staged:
            return
        path = Path(staged)
        if not _is_owned_staging_path(path):
            return
        with suppress(OSError):
            path.parent.rmdir()

    @staticmethod
    def _remove_staged(book_path: Path | None) -> None:
        """Remove this attempt's partial staged file and its private staging directory.

        Safe even for a replaced attempt: the path lives in this attempt's own directory,
        so cleanup can never touch the replacement's file.
        """
        if book_path is None:
            return
        book_path.unlink(missing_ok=True)
        with suppress(OSError):
            book_path.parent.rmdir()

    def _prepare(self, base_url: str, record_id: str) -> dict[str, Any]:
        """Ask Alexandria to fetch the record's single file and return its token payload."""
        response = network.get_session().post(
            f"{base_url}/api/downloads",
            json={"id": record_id},
            timeout=_PREPARE_TIMEOUT,
        )
        if response.status_code >= 400:
            detail = _error_text(response) or f"Alexandria returned HTTP {response.status_code}"
            raise _AlexandriaError(detail)
        payload: Any = response.json()
        if not isinstance(payload, dict):
            raise _AlexandriaError("Alexandria returned an invalid download response")
        return payload

    def _wait_for_download(
        self,
        base_url: str,
        token: str,
        cancel_flag: Event,
        progress_callback: Callable[[float], None],
        status_callback: Callable[[str, str | None], None],
    ) -> bool:
        """Poll the status endpoint until Alexandria has the file; False when cancelled."""
        while True:
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
                return False
            snapshot = self._status(base_url, token)
            error = snapshot.get("error")
            if isinstance(error, str) and error.strip():
                raise _AlexandriaError(error.strip())
            total = _non_negative_int(snapshot.get("total_bytes")) or 0
            arrived = _non_negative_int(snapshot.get("progress_bytes")) or 0
            percent = min(100.0, arrived * 100.0 / total) if total else 0.0
            finished = snapshot.get("finished") is True
            if finished:
                percent = 100.0
            progress_callback(percent)
            if finished:
                return True
            status_callback("downloading", _progress_message(percent, snapshot))
            if cancel_flag.wait(timeout=_POLL_INTERVAL):
                status_callback("cancelled", "Cancelled")
                return False

    def _status(self, base_url: str, token: str) -> dict[str, Any]:
        """Read the download's progress snapshot from Alexandria."""
        response = network.get_session().get(
            f"{base_url}/api/downloads/{token}/status", timeout=_STATUS_TIMEOUT
        )
        if response.status_code >= 400:
            detail = _error_text(response) or f"Alexandria returned HTTP {response.status_code}"
            raise _AlexandriaError(detail)
        payload: Any = response.json()
        if not isinstance(payload, dict):
            raise _AlexandriaError("Alexandria returned an invalid download status")
        return payload

    def _stream(
        self,
        base_url: str,
        token: str,
        book_path: Path,
        cancel_flag: Event,
        activity_callback: Callable[[int], None] | None = None,
    ) -> bool:
        """Stream the finished file into ``book_path``; False if cancelled midway.

        ``activity_callback`` receives the cumulative byte count as the file arrives so
        the orchestrator's stall watchdog resets on a slow but moving transfer; repeating
        the already-completed 100% progress value would not count as activity.
        """
        received = 0
        reported_bytes = 0
        reported_at = time.monotonic()
        with network.get_session().get(
            f"{base_url}/api/downloads/{token}",
            stream=True,
            timeout=_STREAM_TIMEOUT,
        ) as response:
            if response.status_code >= 400:
                detail = _error_text(response) or f"Alexandria returned HTTP {response.status_code}"
                raise _AlexandriaError(detail)
            if cancel_flag.is_set():
                return False
            with book_path.open("wb") as file:
                for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                    if cancel_flag.is_set():
                        return False
                    if chunk:
                        file.write(chunk)
                        received += len(chunk)
                        now = time.monotonic()
                        if activity_callback is not None and (
                            received - reported_bytes >= _ACTIVITY_REPORT_BYTES
                            or now - reported_at >= _ACTIVITY_REPORT_SECONDS
                        ):
                            reported_bytes = received
                            reported_at = now
                            activity_callback(received)
        return True

    @staticmethod
    def _release_token(base_url: str, token: str) -> None:
        """Tell Alexandria to drop the token and free its in-memory piece buffer."""
        try:
            network.get_session().delete(
                f"{base_url}/api/downloads/{token}", timeout=_CANCEL_TIMEOUT
            )
        except requests.exceptions.RequestException as exc:
            logger.debug("Could not release Alexandria download token: %s", exc)

    def cancel(self, task_id: str) -> bool:
        """Cancellation is handled by the orchestrator via the cancel_flag."""
        return False
