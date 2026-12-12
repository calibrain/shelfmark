"""Thread-safe download queue manager with priority support and cancellation."""

import queue
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from threading import Event, Lock
from typing import TYPE_CHECKING, Any

from shelfmark.core.config import config as app_config
from shelfmark.core.delivered_files import file_identity
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import (
    TERMINAL_QUEUE_STATUSES,
    DownloadTask,
    QueueItem,
    QueueStatus,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = setup_logger(__name__)
_QUEUE_HOOK_ERRORS = (OSError, RuntimeError, TypeError, ValueError)


def _coerce_status_timeout_seconds(value: object, *, default: int) -> int:
    """Normalize STATUS_TIMEOUT into a usable positive integer."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if value > 0 else default
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            parsed = int(stripped)
            return parsed if parsed > 0 else default
    return default


class AttemptFlag(Event):
    """The cancel flag of one attempt at a task, as handed out by ``BookQueue.get_next``.

    When a newer attempt at the same task is queued, the queue sets the flag and ``replaced``.
    The older attempt's worker may still be running, and the task belongs to the newer
    attempt now.
    """

    replaced = False


def is_replaced(attempt: Event | None) -> bool:
    """Whether ``attempt`` is the flag of an attempt that a newer one has replaced."""
    return isinstance(attempt, AttemptFlag) and attempt.replaced


class BookQueue:
    """Thread-safe download queue manager with priority support and cancellation."""

    def __init__(self) -> None:
        """Initialize queue state, locks, and lifecycle hooks."""
        self._queue: queue.PriorityQueue[QueueItem] = queue.PriorityQueue()
        self._lock = Lock()
        self._status: dict[str, QueueStatus] = {}
        self._task_data: dict[str, DownloadTask] = {}
        self._status_timestamps: dict[str, datetime] = {}  # Track when each status was last updated
        self._cancel_flags: dict[str, Event] = {}  # Cancellation flags for active downloads
        self._active_downloads: dict[str, bool] = {}  # Track currently downloading tasks
        # The flag of the attempt each task was last handed out with. Unlike _cancel_flags it
        # is kept after the task finishes, until a newer attempt replaces it.
        self._attempt_flags: dict[str, AttemptFlag] = {}
        # A new number each time a task is queued, so work begun for one attempt can tell
        # that another has replaced it. Never reused.
        self._attempts: dict[str, int] = {}
        self._attempt_numbers = count()
        # Completion hooks persist by task ID outside the lock. Do not let a
        # replacement attempt overwrite that row until the old hook finishes.
        self._completing: set[str] = set()
        self._pending_completion_hooks: dict[
            str,
            tuple[
                QueueStatus,
                Callable[[str, QueueStatus, DownloadTask], bool | None],
                DownloadTask,
            ],
        ] = {}
        # Queue hooks record or reset history rows outside the lock. Keep workers from
        # picking up a queued replacement until that recording step has finished.
        # The value indicates whether this is a replacement that needs the existing
        # history row reset before any worker can complete it.
        self._recording: dict[str, bool] = {}
        self._pending_recording_hooks: dict[
            str, tuple[Callable[[str, DownloadTask], bool | None], DownloadTask]
        ] = {}
        self._terminal_status_hook: (
            Callable[[str, QueueStatus, DownloadTask], bool | None] | None
        ) = None
        self._queue_hook: Callable[[str, DownloadTask], bool | None] | None = None

    @property
    def _status_timeout(self) -> timedelta:
        """Get status timeout from config (allows live updates)."""
        return timedelta(
            seconds=_coerce_status_timeout_seconds(
                app_config.get("STATUS_TIMEOUT", 3600),
                default=3600,
            )
        )

    def _retry_pending_completion(self, task_id: str) -> bool:
        """Retry a previously failed completion hook; returns True once cleared."""
        with self._lock:
            if task_id not in self._completing:
                self._pending_completion_hooks.pop(task_id, None)
                return True
            pending = self._pending_completion_hooks.pop(task_id, None)
        if pending is None:
            return False

        pending_status, pending_hook, pending_task = pending
        finalized = False
        try:
            finalized = pending_hook(task_id, pending_status, pending_task) is not False
        finally:
            with self._lock:
                if finalized:
                    self._completing.discard(task_id)
                elif task_id in self._completing:
                    self._pending_completion_hooks.setdefault(task_id, pending)
        return finalized

    def add(self, task: DownloadTask, *, replace_completed: bool = False) -> bool:
        """Add a task, or explicitly replace this owner's completed direct attempt."""
        self._retry_pending_completion(task.task_id)
        hook: Callable[[str, DownloadTask], bool | None] | None = None
        with self._lock:
            task_id = task.task_id

            status = self._status.get(task_id)
            if task_id in self._completing or task_id in self._recording:
                return False
            if replace_completed:
                previous_task = self._task_data.get(task_id)
                if (
                    status != QueueStatus.COMPLETE
                    or previous_task is None
                    or previous_task.source != task.source
                    or previous_task.user_id != task.user_id
                    or previous_task.request_id is not None
                    or task.request_id is not None
                ):
                    return False
            elif status not in (None, QueueStatus.ERROR, QueueStatus.CANCELLED):
                return False

            # Ensure added_time is set
            if task.added_time == 0:
                task.added_time = time.time()
            task.finished_at = None

            # A task cancelled while queued keeps its entry; without this it would be handed
            # out twice.
            self._remove_queue_entries_locked(task_id)
            self._replace_attempt_locked(task_id)
            queue_item = QueueItem(task_id, task.priority, task.added_time)
            self._queue.put(queue_item)
            self._task_data[task_id] = task
            self._attempts[task_id] = next(self._attempt_numbers)
            self._update_status(task_id, QueueStatus.QUEUED)
            hook = self._queue_hook
            if hook is not None:
                self._recording[task_id] = replace_completed

        if hook is not None:
            self._record_queued_task(task_id, task, hook)
        return True

    def _record_queued_task(
        self,
        task_id: str,
        task: DownloadTask,
        hook: Callable[[str, DownloadTask], bool | None],
    ) -> None:
        recorded = False
        try:
            recorded = hook(task_id, task) is not False
        except _QUEUE_HOOK_ERRORS as exc:
            logger.warning("Queue hook failed while adding task %s: %s", task_id, exc)
        finally:
            with self._lock:
                if not recorded and self._recording.get(task_id):
                    self._pending_recording_hooks[task_id] = (hook, task)
                else:
                    self._recording.pop(task_id, None)

    def get_next(
        self, accept: Callable[[DownloadTask], bool] | None = None
    ) -> tuple[str, Event] | None:
        """Get next task ID from queue with cancellation flag.

        ``accept`` lets the caller pass over tasks it cannot start yet (their source is at its
        limit). A task passed over keeps its place: it goes back with the same priority and
        arrival time, so it is first in line once there is room.
        """
        passed_over: list[tuple[QueueItem, int | None]] = []
        try:
            # Use iterative approach to avoid stack overflow if many items are cancelled
            while True:
                with self._lock:
                    try:
                        queue_item = self._queue.get_nowait()
                    except queue.Empty:
                        return None
                    task_id = queue_item.book_id  # QueueItem uses book_id as the ID field

                    # Check if task was cancelled while in queue
                    if task_id in self._status and self._status[task_id] == QueueStatus.CANCELLED:
                        continue  # Skip cancelled items, try next

                    if task_id in self._recording:
                        passed_over.append((queue_item, self._attempts.get(task_id)))
                        pending = self._pending_recording_hooks.pop(task_id, None)
                    else:
                        task = self._task_data.get(task_id)
                        if accept is not None and task is not None and not accept(task):
                            passed_over.append((queue_item, self._attempts.get(task_id)))
                            continue

                        # Create cancellation flag for this download
                        self._replace_attempt_locked(task_id)
                        cancel_flag = AttemptFlag()
                        self._attempt_flags[task_id] = cancel_flag
                        self._cancel_flags[task_id] = cancel_flag
                        self._active_downloads[task_id] = True
                        return task_id, cancel_flag
                # Only the poll that claimed the pending write can retry it.
                # Keep the work outside the queue lock and try at most once per poll.
                if pending is not None:
                    hook, recording_task = pending
                    self._record_queued_task(task_id, recording_task, hook)
        finally:
            with self._lock:
                for item, number in passed_over:
                    # A cancel/retry may have queued a new attempt while this
                    # item was held out of the priority queue.
                    if self._attempts.get(item.book_id) == number:
                        self._queue.put(item)

    def get_task(self, task_id: str) -> DownloadTask | None:
        """Get a task by its ID."""
        with self._lock:
            return self._task_data.get(task_id)

    def get_task_status(self, task_id: str) -> QueueStatus | None:
        """Get queue status for a task id."""
        with self._lock:
            return self._status.get(task_id)

    def _replace_attempt_locked(self, task_id: str) -> None:
        """Tell the worker of the task's last attempt, if any, that a newer attempt replaces it."""
        attempt = self._attempt_flags.pop(task_id, None)
        if attempt is not None:
            attempt.replaced = True
            attempt.set()

    def _remove_queue_entries_locked(self, task_id: str) -> None:
        kept: list[QueueItem] = []
        while True:
            try:
                # get_next takes entries without holding _lock, so the queue can run out
                # between an empty() check and the get.
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item.book_id != task_id:
                kept.append(item)
        for item in kept:
            self._queue.put(item)

    def _update_status(self, book_id: str, status: QueueStatus) -> None:
        """Update the status and timestamp for a task."""
        self._status[book_id] = status
        self._status_timestamps[book_id] = datetime.now(UTC)

    def set_terminal_status_hook(
        self,
        hook: Callable[[str, QueueStatus, DownloadTask], bool | None] | None,
    ) -> None:
        """Register a callback invoked when a task first enters a terminal status."""
        with self._lock:
            self._terminal_status_hook = hook

    def set_queue_hook(
        self,
        hook: Callable[[str, DownloadTask], bool | None] | None,
    ) -> None:
        """Register a callback invoked when a task is added to the queue."""
        with self._lock:
            self._queue_hook = hook

    def _apply_status_locked(
        self, book_id: str, status: QueueStatus
    ) -> tuple[Callable[[str, QueueStatus, DownloadTask], bool | None] | None, DownloadTask | None]:
        """Apply a status change; returns the terminal hook to run after releasing the lock."""
        hook: Callable[[str, QueueStatus, DownloadTask], bool | None] | None = None
        hook_task: DownloadTask | None = None
        previous_status = self._status.get(book_id)
        if previous_status in TERMINAL_QUEUE_STATUSES and previous_status != status:
            # The first terminal status wins. A worker that checked its cancel flag just before
            # a cancel landed would otherwise overwrite CANCELLED with COMPLETE and fire the
            # terminal hook a second time. A late progress update (DOWNLOADING) is refused for
            # the same reason: it would reopen the task and let the next terminal status
            # through. A retry goes through add() or enqueue_existing(), which reset the
            # status themselves.
            return None, None
        self._update_status(book_id, status)

        if status in TERMINAL_QUEUE_STATUSES and previous_status != status:
            current_task = self._task_data.get(book_id)
            if current_task is not None:
                # Stamped before the hook runs, so a snapshot taken while history is still
                # being finalized already knows when the download ended.
                current_task.finished_at = time.time()
                if self._terminal_status_hook is not None:
                    hook = self._terminal_status_hook
                    hook_task = current_task
                    if status == QueueStatus.COMPLETE:
                        # The live display task may clear a missing path while history
                        # is being finalized or retried. Keep the delivered snapshot.
                        hook_task = replace(
                            current_task,
                            download_paths=list(current_task.download_paths),
                            download_identities=current_task.download_identities.copy(),
                        )
                        self._completing.add(book_id)

        # Clean up active download tracking when finished
        if status in TERMINAL_QUEUE_STATUSES:
            self._active_downloads.pop(book_id, None)
            self._cancel_flags.pop(book_id, None)

        return hook, hook_task

    def _run_terminal_hook(
        self,
        task_id: str,
        status: QueueStatus,
        hook: Callable[[str, QueueStatus, DownloadTask], bool | None] | None,
        task: DownloadTask | None,
    ) -> None:
        if hook is None or task is None:
            return
        finalized = False
        try:
            finalized = hook(task_id, status, task) is not False
        finally:
            if status == QueueStatus.COMPLETE:
                with self._lock:
                    if finalized:
                        self._completing.discard(task_id)
                        self._pending_completion_hooks.pop(task_id, None)
                    elif task_id in self._completing:
                        self._pending_completion_hooks[task_id] = (status, hook, task)

    def update_status(
        self, book_id: str, status: QueueStatus, *, attempt: Event | None = None
    ) -> None:
        """Update status of a book in the queue.

        With ``attempt``, nothing changes once a newer attempt has replaced that one.
        """
        with self._lock:
            if is_replaced(attempt):
                return
            hook, hook_task = self._apply_status_locked(book_id, status)

        self._run_terminal_hook(book_id, status, hook, hook_task)

    def update_download_path(
        self,
        task_id: str,
        download_path: str,
        *,
        complete: bool = False,
        attempt: Event | None = None,
    ) -> None:
        """Record where a finished download was delivered, and the identity of each file.

        ``complete`` also marks the task complete, in the same locked step, so an attempt
        that was replaced while its files were being read gets neither. So does one passed as
        ``attempt`` once a newer attempt has replaced it.
        """
        with self._lock:
            task = self._task_data.get(task_id)
            if task is None or is_replaced(attempt):
                return
            number = self._attempts.get(task_id)
            delivered = list(dict.fromkeys([download_path, *task.download_paths]))

        # Outside the lock: a stat on a slow mount must not hold up every other download.
        identities = {path: identity for path in delivered if (identity := file_identity(path))}

        hook: Callable[[str, QueueStatus, DownloadTask], bool | None] | None = None
        hook_task: DownloadTask | None = None
        with self._lock:
            task = self._task_data.get(task_id)
            if task is None or self._attempts.get(task_id) != number or is_replaced(attempt):
                # Cancelled and queued again meanwhile: this path is the old attempt's.
                return
            task.download_path = download_path
            if list(dict.fromkeys([download_path, *task.download_paths])) == delivered:
                task.download_identities = identities
            else:
                # The file list changed meanwhile, so none of these can be trusted.
                task.download_identities = {}
            if complete:
                hook, hook_task = self._apply_status_locked(task_id, QueueStatus.COMPLETE)

        self._run_terminal_hook(task_id, QueueStatus.COMPLETE, hook, hook_task)

    def update_progress(self, task_id: str, progress: float) -> None:
        """Update download progress for a task."""
        with self._lock:
            if task_id in self._task_data:
                self._task_data[task_id].progress = progress

    def update_status_message(
        self, task_id: str, message: str, *, attempt: Event | None = None
    ) -> None:
        """Update detailed status message for a task, unless ``attempt`` has been replaced."""
        with self._lock:
            if task_id in self._task_data and not is_replaced(attempt):
                self._task_data[task_id].status_message = message

    def get_status(self, user_id: int | None = None) -> dict[QueueStatus, dict[str, DownloadTask]]:
        """Get current queue status grouped by status.

        Args:
            user_id: If provided, only return tasks belonging to this user.
                     If None, return all.

        """
        self.refresh()
        with self._lock:
            result: dict[QueueStatus, dict[str, DownloadTask]] = {
                status: {} for status in QueueStatus
            }
            for task_id, status in self._status.items():
                if task_id in self._task_data:
                    task = self._task_data[task_id]
                    if user_id is not None and task.user_id != user_id:
                        continue
                    result[status][task_id] = task
            return result

    def get_queue_order(self) -> list[dict[str, Any]]:
        """Get current queue order for display."""
        with self._lock:
            queue_items = []

            # Get items from priority queue without removing them
            temp_items = []
            while not self._queue.empty():
                item = self._queue.get_nowait()
                temp_items.append(item)
                task_id = item.book_id  # QueueItem uses book_id as the ID field
                if task_id in self._task_data:
                    task = self._task_data[task_id]
                    queue_items.append(
                        {
                            "id": task_id,
                            "title": task.title,
                            "author": task.author,
                            "priority": item.priority,
                            "added_time": item.added_time,
                            "status": self._status.get(task_id, QueueStatus.QUEUED),
                        }
                    )

            # Put items back in queue
            for item in temp_items:
                self._queue.put(item)

            return sorted(queue_items, key=lambda x: (x["priority"], x["added_time"]))

    def cancel_download(self, task_id: str, *, attempt: Event | None = None) -> bool:
        """Cancel an active or queued download.

        With ``attempt``, a task that a newer attempt has taken over is left alone.
        """
        with self._lock:
            if is_replaced(attempt) or self._recording.get(task_id):
                # A terminal cancellation cannot precede the replacement's initial
                # history write. The caller may retry once recording completes.
                return False
            current_status = self._status.get(task_id)

            if current_status not in (
                QueueStatus.QUEUED,
                QueueStatus.RESOLVING,
                QueueStatus.LOCATING,
                QueueStatus.DOWNLOADING,
            ):
                # Not in a cancellable state
                return False

            # Signal a running download to stop. A task handed to a worker stays "queued"
            # until the worker's first status update, so its flag is set too.
            if task_id in self._cancel_flags:
                self._cancel_flags[task_id].set()

            # Write under the same lock so a download that finishes first is not overwritten
            hook, hook_task = self._apply_status_locked(task_id, QueueStatus.CANCELLED)

        if hook is not None and hook_task is not None:
            hook(task_id, QueueStatus.CANCELLED, hook_task)
        return True

    def set_priority(self, task_id: str, new_priority: int) -> bool:
        """Change the priority of a queued task (lower = higher priority)."""
        with self._lock:
            if task_id not in self._status or self._status[task_id] != QueueStatus.QUEUED:
                return False

            # Remove task from queue and re-add with new priority
            temp_items = []
            found = False

            while not self._queue.empty():
                item = self._queue.get_nowait()
                if item.book_id == task_id:  # QueueItem uses book_id as the ID field
                    # Create new item with updated priority
                    new_item = QueueItem(task_id, new_priority, item.added_time)
                    temp_items.append(new_item)
                    found = True
                    # Update task data priority
                    if task_id in self._task_data:
                        self._task_data[task_id].priority = new_priority
                else:
                    temp_items.append(item)

            # Put all items back
            for item in temp_items:
                self._queue.put(item)

            return found

    def enqueue_existing(self, task_id: str, *, priority: int | None = None) -> bool:
        """Requeue an existing task regardless of current status.

        This is used for retries where task metadata should be preserved.
        """
        hook: Callable[[str, DownloadTask], bool | None] | None = None
        hook_task: DownloadTask | None = None
        with self._lock:
            task = self._task_data.get(task_id)
            if task is None or task_id in self._recording:
                return False

            if priority is not None:
                task.priority = priority
            task.finished_at = None

            # Ensure task doesn't appear active while waiting for retry.
            self._active_downloads.pop(task_id, None)
            self._cancel_flags.pop(task_id, None)
            # A worker still running the last attempt must stop and leave the task alone.
            self._replace_attempt_locked(task_id)

            # De-duplicate queue entries for this task id.
            self._remove_queue_entries_locked(task_id)

            queue_item = QueueItem(task_id, task.priority, time.time())
            self._queue.put(queue_item)
            self._attempts[task_id] = next(self._attempt_numbers)
            self._update_status(task_id, QueueStatus.QUEUED)
            hook = self._queue_hook
            hook_task = task

        if hook is not None and hook_task is not None:
            try:
                hook(task_id, hook_task)
            except _QUEUE_HOOK_ERRORS as exc:
                logger.warning("Queue hook failed while requeueing task %s: %s", task_id, exc)
        return True

    def reorder_queue(self, task_priorities: dict[str, int]) -> bool:
        """Bulk reorder queue by mapping task_id to new priority."""
        with self._lock:
            # Extract all items from queue
            all_items = []
            while not self._queue.empty():
                item = self._queue.get_nowait()
                task_id = item.book_id  # QueueItem uses book_id as the ID field
                # Update priority if specified
                if task_id in task_priorities:
                    new_priority = task_priorities[task_id]
                    item = QueueItem(task_id, new_priority, item.added_time)
                    # Update task data priority
                    if task_id in self._task_data:
                        self._task_data[task_id].priority = new_priority
                all_items.append(item)

            # Put all items back with updated priorities
            for item in all_items:
                self._queue.put(item)

            return True

    def get_active_downloads(self) -> list[str]:
        """Get list of currently active download task IDs."""
        with self._lock:
            return list(self._active_downloads.keys())

    def has_pending_work(self) -> bool:
        """Check if there are any active downloads or queued items."""
        with self._lock:
            if self._active_downloads:
                return True
            return any(status == QueueStatus.QUEUED for status in self._status.values())

    def refresh(self) -> None:
        """Remove any tasks that are done downloading or have stale status."""
        terminal_statuses = TERMINAL_QUEUE_STATUSES
        with self._lock:
            current_time = datetime.now(UTC)
            to_remove = []

            for task_id, status in self._status.items():
                task = self._task_data.get(task_id)
                if not task:
                    continue

                # Clear stale download paths
                if task.download_path and not Path(task.download_path).exists():
                    task.download_path = None

                # Check for stale status entries
                last_update = self._status_timestamps.get(task_id)
                if (
                    last_update
                    and (current_time - last_update) > self._status_timeout
                    and status in terminal_statuses
                    and task_id not in self._completing
                ):
                    to_remove.append(task_id)

            # Remove stale entries
            for task_id in to_remove:
                self._status.pop(task_id, None)
                self._status_timestamps.pop(task_id, None)
                self._task_data.pop(task_id, None)
                self._attempts.pop(task_id, None)
                # A worker still blocked must not touch the task if the release is added again.
                self._replace_attempt_locked(task_id)


# Global instance of BookQueue
book_queue = BookQueue()
