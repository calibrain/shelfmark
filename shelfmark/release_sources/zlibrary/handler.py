"""Z-Library download handler - resolves a book to a link through the account, then fetches it.

Selected by ``get_handler(task.source)`` for ``source == "zlibrary"``. Download links are
tied to the account and expire, so one is resolved per attempt rather than at search time.
The link points at a CDN host that needs no account, so the file is fetched through the
shared downloader (retries, resume, destination checks) without the session cookies.
"""

import shutil
import uuid
from typing import TYPE_CHECKING

import requests

from shelfmark.config.env import TMP_DIR
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import build_filename, normalize_format, resolve_staged_path
from shelfmark.download import http as downloader
from shelfmark.release_sources import DownloadHandler, register_handler
from shelfmark.release_sources.zlibrary.api import ZLibraryError, is_valid_book_ref
from shelfmark.release_sources.zlibrary.source import build_client

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from threading import Event

    from shelfmark.core.models import DownloadTask

logger = setup_logger(__name__)

# Files under this size are almost certainly an error page, not a book.
_MIN_VALID_FILE_SIZE = 10 * 1024
# Longest file name, in bytes, that common filesystems accept.
_MAX_NAME_BYTES = 255


def _is_html_page(start: bytes) -> bool:
    """Whether a file starts like a web page, which the CDN may send instead of the book."""
    return start.lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith((b"<!doctype html", b"<html"))


def _book_ref(task_id: str) -> tuple[str, str] | None:
    """Split ``zlibrary:<id>:<hash>`` into ``(id, hash)``, or None if it is not one."""
    parts = task_id.split(":")
    if len(parts) != 3 or parts[0] != "zlibrary" or not is_valid_book_ref(parts[1], parts[2]):
        return None
    return parts[1], parts[2]


def _target_path(task: DownloadTask, book_id: str) -> Path:
    """Staging path, unique per Z-Library book.

    Two copies of one book share title, author and year, and both may be downloading at
    once, so the Z-Library id is part of the name in every mode. In the rename modes the
    orchestrator names the file from the template afterwards, so the id stays out of it.
    """
    extension = normalize_format(task.format) or "bin"
    if config.get("FILE_ORGANIZATION", "rename") == "none":
        return resolve_staged_path(TMP_DIR, f"zlibrary-{book_id}.{extension}")
    suffix = f" [zlibrary-{book_id}].{extension}"
    stem = build_filename(task.title, task.author, task.year).encode()
    stem = stem[: _MAX_NAME_BYTES - len(suffix.encode())].decode(errors="ignore")
    return resolve_staged_path(TMP_DIR, stem + suffix)


@register_handler("zlibrary")
class ZLibraryHandler(DownloadHandler):
    """Download handler for Z-Library releases."""

    def download(
        self,
        task: DownloadTask,
        cancel_flag: Event,
        progress_callback: Callable[[float], None],
        status_callback: Callable[[str, str | None], None],
    ) -> str | None:
        """Resolve a download link for the book and fetch it into TMP_DIR."""
        ref = _book_ref(task.task_id)
        if ref is None:
            status_callback("error", "Not a Z-Library release")
            return None
        book_id, book_hash = ref

        try:
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
                return None

            client = build_client()
            status_callback("resolving", "Resolving Z-Library link")
            link = client.file_link(book_id, book_hash)

            data = downloader.download_url(
                link,
                task.size or "",
                progress_callback,
                cancel_flag,
                None,
                status_callback,
                spool_to_disk=True,
            )
            if cancel_flag.is_set():
                if data is not None:
                    data.close()
                status_callback("cancelled", "Cancelled")
                return None
            if data is None:
                # The CDN may answer a spent allowance with a web page instead of the file.
                client.raise_if_limit_reached()
                status_callback("error", "Z-Library download failed")
                return None

            with data:
                size = data.tell()
                data.seek(0)
                web_page = normalize_format(task.format) not in ("html", "htm") and _is_html_page(
                    data.read(512)
                )
                if size < _MIN_VALID_FILE_SIZE or web_page:
                    logger.warning("Z-Library file %s is not a book, treating as failure", book_id)
                    client.raise_if_limit_reached()
                    status_callback("error", "Z-Library returned an invalid file")
                    return None
                book_path = _target_path(task, book_id)
                # A retry may be writing the same book: each attempt fills its own file.
                part_path = book_path.with_name(f"{uuid.uuid4().hex}.part")
                data.seek(0)
                try:
                    with part_path.open("wb") as file:
                        shutil.copyfileobj(data, file)
                    part_path.replace(book_path)
                except OSError:
                    part_path.unlink(missing_ok=True)
                    raise
            return str(book_path)
        except (ZLibraryError, requests.exceptions.RequestException, OSError, ValueError) as exc:
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
            else:
                logger.warning("Z-Library download failed for %s: %s", book_id, exc)
                status_callback("error", str(exc))
            return None

    def cancel(self, task_id: str) -> bool:
        """Cancellation is handled by the orchestrator via the cancel_flag."""
        return False
