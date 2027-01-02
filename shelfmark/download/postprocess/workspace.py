"""Workspace helpers for managing mutable post-processing directories."""

from __future__ import annotations

import shutil
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from shelfmark.config import env as env_config
from shelfmark.core.logger import setup_logger
from shelfmark.download.fs import run_blocking_io
from shelfmark.download.staging import STAGE_NONE

if TYPE_CHECKING:
    from shelfmark.core.models import DownloadTask

    from .types import OutputPlan

logger = setup_logger("shelfmark.download.postprocess.pipeline")


def _tmp_dir() -> Path:
    return env_config.TMP_DIR


def is_within_tmp_dir(path: Path) -> bool:
    """Legacy helper: True if path is inside TMP_DIR."""
    # Fast path: avoid `resolve()` (can block on NFS) for obviously-non-TMP paths.
    # This is a *negative* check only; for potential TMP paths we still resolve to
    # prevent symlink escapes from being treated as managed.
    tmp_dir = _tmp_dir()
    with suppress(Exception):
        if (
            path.is_absolute()
            and tmp_dir.is_absolute()
            and path != tmp_dir
            and tmp_dir not in path.parents
        ):
            return False

    try:
        run_blocking_io(path.resolve).relative_to(run_blocking_io(tmp_dir.resolve))
    except OSError, ValueError:
        return False
    else:
        return True


def is_managed_workspace_path(path: Path) -> bool:
    """Return whether Shelfmark should treat this path as mutable.

    The managed workspace is `TMP_DIR`. Anything outside it should be treated as
    read-only for safety (e.g. torrent seeding directories).
    """
    return is_within_tmp_dir(path)


def _is_original_download(path: Path | None, task: DownloadTask) -> bool:
    if not path or not task.original_download_path:
        return False
    try:
        original = Path(task.original_download_path)
        return run_blocking_io(path.resolve) == run_blocking_io(original.resolve)
    except OSError, ValueError:
        return False


def safe_cleanup_path(path: Path | None, task: DownloadTask) -> None:
    """Remove a temp path only if it is safe and in our managed workspace."""
    if not path or _is_original_download(path, task):
        return

    if not is_managed_workspace_path(path):
        logger.debug("Skip cleanup (outside TMP_DIR) for task %s: %s", task.task_id, path)
        return

    try:
        if path.is_dir():
            run_blocking_io(shutil.rmtree, path, ignore_errors=True)
        elif path.exists():
            path.unlink(missing_ok=True)
            with suppress(OSError):
                if path.parent.resolve() != _tmp_dir().resolve():
                    path.parent.rmdir()
    except (OSError, PermissionError) as exc:
        logger.warning("Cleanup failed for task %s (%s): %s", task.task_id, path, exc)


def cleanup_output_staging(
    output_plan: OutputPlan,
    working_path: Path,
    task: DownloadTask,
    cleanup_paths: list[Path] | None = None,
) -> None:
    """Clean up staging paths created for output processing."""
    if output_plan.stage_action != STAGE_NONE:
        cleanup_target = output_plan.staging_dir
        if output_plan.staging_dir == _tmp_dir():
            cleanup_target = working_path
        safe_cleanup_path(cleanup_target, task)

    if cleanup_paths:
        for path in cleanup_paths:
            safe_cleanup_path(path, task)
