"""Tests for queue hook failure handling and cancellation."""

from datetime import timedelta
from unittest.mock import patch

import pytest

from shelfmark.core.models import DownloadTask, QueueStatus
from shelfmark.core.queue import BookQueue


def _make_task(task_id: str = "task-1") -> DownloadTask:
    return DownloadTask(
        task_id=task_id,
        source="direct_download",
        title="Example Title",
        user_id=1,
        username="alice",
    )


def test_add_logs_queue_hook_failures():
    queue = BookQueue()

    def broken_hook(task_id: str, task: DownloadTask) -> None:
        raise RuntimeError("boom")

    queue.set_queue_hook(broken_hook)

    with patch("shelfmark.core.queue.logger.warning") as mock_warning:
        assert queue.add(_make_task()) is True

    mock_warning.assert_called_once()
    args = mock_warning.call_args.args
    assert args[0] == "Queue hook failed while adding task %s: %s"
    assert args[1] == "task-1"
    assert str(args[2]) == "boom"


def test_enqueue_existing_logs_queue_hook_failures():
    queue = BookQueue()
    assert queue.add(_make_task("task-2")) is True

    def broken_hook(task_id: str, task: DownloadTask) -> None:
        raise RuntimeError("boom")

    queue.set_queue_hook(broken_hook)

    with patch("shelfmark.core.queue.logger.warning") as mock_warning:
        assert queue.enqueue_existing("task-2") is True

    mock_warning.assert_called_once()
    args = mock_warning.call_args.args
    assert args[0] == "Queue hook failed while requeueing task %s: %s"
    assert args[1] == "task-2"
    assert str(args[2]) == "boom"


def _downloading_task(queue: BookQueue, task_id: str) -> list[QueueStatus]:
    """Put a task in DOWNLOADING and return the list its terminal hook appends to."""
    assert queue.add(_make_task(task_id)) is True
    assert queue.get_next() is not None
    queue.update_status(task_id, QueueStatus.DOWNLOADING)

    terminal_events: list[QueueStatus] = []
    queue.set_terminal_status_hook(lambda _task_id, status, _task: terminal_events.append(status))
    return terminal_events


def test_cancel_does_not_overwrite_a_download_that_finished_first():
    """A cancel that arrives after the download completed is refused and changes nothing."""
    queue = BookQueue()
    terminal_events = _downloading_task(queue, "race-task")

    queue.update_status("race-task", QueueStatus.COMPLETE)

    assert queue.cancel_download("race-task") is False
    assert queue.get_task_status("race-task") == QueueStatus.COMPLETE
    assert terminal_events == [QueueStatus.COMPLETE]


def test_a_late_complete_does_not_overwrite_a_cancel():
    """The worker checks its cancel flag and then writes COMPLETE; a cancel in between wins."""
    queue = BookQueue()
    terminal_events = _downloading_task(queue, "race-task")

    assert queue.cancel_download("race-task") is True
    queue.update_status("race-task", QueueStatus.COMPLETE)

    assert queue.get_task_status("race-task") == QueueStatus.CANCELLED
    assert terminal_events == [QueueStatus.CANCELLED]


def test_a_late_progress_update_does_not_reopen_a_cancelled_task():
    """A poll that reports DOWNLOADING after the cancel must not reopen the task.

    Without this the next COMPLETE or ERROR is accepted as a first terminal status and
    the terminal hook fires a second time.
    """
    queue = BookQueue()
    terminal_events = _downloading_task(queue, "race-task")

    assert queue.cancel_download("race-task") is True
    queue.update_status("race-task", QueueStatus.DOWNLOADING)
    queue.update_status("race-task", QueueStatus.COMPLETE)

    assert queue.get_task_status("race-task") == QueueStatus.CANCELLED
    assert terminal_events == [QueueStatus.CANCELLED]


def test_a_task_that_ended_in_error_is_not_completed_afterwards():
    queue = BookQueue()
    terminal_events = _downloading_task(queue, "race-task")

    queue.update_status("race-task", QueueStatus.ERROR)
    queue.update_status("race-task", QueueStatus.COMPLETE)

    assert queue.get_task_status("race-task") == QueueStatus.ERROR
    assert terminal_events == [QueueStatus.ERROR]


def test_a_terminal_task_can_still_be_requeued():
    queue = BookQueue()
    _downloading_task(queue, "race-task")
    queue.update_status("race-task", QueueStatus.ERROR)

    assert queue.enqueue_existing("race-task") is True
    assert queue.get_task_status("race-task") == QueueStatus.QUEUED


def test_finishing_a_download_records_the_identity_of_each_delivered_file(tmp_path):
    first = tmp_path / "Part 1.mp3"
    second = tmp_path / "Part 2.mp3"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    queue = BookQueue()
    task = _make_task("delivered-task")
    task.download_paths = [str(first), str(second)]
    queue.add(task)

    queue.update_download_path("delivered-task", str(first))

    recorded = queue.get_task("delivered-task")
    assert recorded.download_path == str(first)
    assert set(recorded.download_identities) == {str(first), str(second)}
    assert all(recorded.download_identities.values())


@pytest.mark.parametrize("how", ["added_again", "retried"])
def test_a_replaced_attempt_does_not_record_its_path_on_the_new_one(tmp_path, how):
    """Cancelled and queued again during the stat, the old path belongs to neither."""
    old = tmp_path / "old.epub"
    old.write_bytes(b"old")
    queue = BookQueue()
    queue.add(_make_task("replaced-task"))
    finished: list[QueueStatus] = []
    queue.set_terminal_status_hook(lambda _id, status, _task: finished.append(status))

    def identity_then_requeue(path):
        """Cancel the task and queue it again while its file is being read."""
        queue.update_status("replaced-task", QueueStatus.CANCELLED)
        if how == "added_again":
            assert queue.add(_make_task("replaced-task")) is True
        else:
            assert queue.enqueue_existing("replaced-task") is True
        return "1:2:3"

    with patch("shelfmark.core.queue.file_identity", side_effect=identity_then_requeue):
        queue.update_download_path("replaced-task", str(old), complete=True)

    recorded = queue.get_task("replaced-task")
    assert recorded.download_path is None
    assert recorded.download_identities == {}
    assert queue.get_task_status("replaced-task") == QueueStatus.QUEUED
    assert finished == [QueueStatus.CANCELLED]


def test_completing_with_the_path_runs_the_hook_once_with_the_path_recorded(tmp_path):
    """The hook that saves history sees the delivered path and its identity."""
    book = tmp_path / "book.epub"
    book.write_bytes(b"epub")
    queue = BookQueue()
    queue.add(_make_task("done-task"))
    seen: list[tuple[QueueStatus, str | None, int]] = []
    queue.set_terminal_status_hook(
        lambda _id, status, task: seen.append(
            (status, task.download_path, len(task.download_identities))
        )
    )

    queue.update_download_path("done-task", str(book), complete=True)

    assert queue.get_task_status("done-task") == QueueStatus.COMPLETE
    assert seen == [(QueueStatus.COMPLETE, str(book), 1)]


def test_a_cancel_during_the_file_read_is_not_overwritten_by_completion(tmp_path):
    """Cancelled without a retry, the task stays cancelled."""
    book = tmp_path / "book.epub"
    book.write_bytes(b"epub")
    queue = BookQueue()
    queue.add(_make_task("cancelled-task"))

    def identity_then_cancel(path):
        """Cancel the task while its file is being read."""
        queue.update_status("cancelled-task", QueueStatus.CANCELLED)
        return "1:2:3"

    with patch("shelfmark.core.queue.file_identity", side_effect=identity_then_cancel):
        queue.update_download_path("cancelled-task", str(book), complete=True)

    assert queue.get_task_status("cancelled-task") == QueueStatus.CANCELLED


def test_no_identity_is_kept_when_the_file_list_changes_while_it_is_taken(tmp_path):
    book = tmp_path / "book.epub"
    book.write_bytes(b"epub")
    queue = BookQueue()
    task = _make_task("changing-task")
    queue.add(task)

    def identity_then_change(path):
        task.download_paths = [str(tmp_path / "other.epub")]
        return "1:2:3"

    with patch("shelfmark.core.queue.file_identity", side_effect=identity_then_change):
        queue.update_download_path("changing-task", str(book))

    recorded = queue.get_task("changing-task")
    assert recorded.download_path == str(book)
    assert recorded.download_identities == {}


def test_transient_false_terminal_hook_stays_blocked_while_failing_then_recovers():
    """Repeated operational failure keeps blocking replacement until retry returns True."""
    queue = BookQueue()
    queue.add(_make_task("task-1"))
    assert queue.get_next() is not None

    results = [False, False, True]
    queue.set_terminal_status_hook(lambda *_args: results.pop(0))
    queue.update_status("task-1", QueueStatus.COMPLETE)

    # Second attempt still fails finalization -> replacement remains blocked.
    assert queue.add(_make_task("task-1"), replace_completed=True) is False
    assert queue.get_task_status("task-1") == QueueStatus.COMPLETE
    # Third attempt succeeds -> marker clears and replacement proceeds.
    assert queue.add(_make_task("task-1"), replace_completed=True) is True
    assert queue.get_task_status("task-1") == QueueStatus.QUEUED


def test_completion_retry_retains_delivered_path_after_queue_refresh(tmp_path):
    queue = BookQueue()
    task = _make_task()
    assert queue.add(task)
    assert queue.get_next() is not None

    book = tmp_path / "book.epub"
    book.write_bytes(b"book")
    recorded = []

    def record_terminal(_task_id, _status, finished_task):
        recorded.append((finished_task.download_path, finished_task.download_identities.copy()))
        return len(recorded) == 2

    queue.set_terminal_status_hook(record_terminal)
    queue.update_download_path(task.task_id, str(book), complete=True)
    assert recorded[0][0] == str(book)
    assert str(book) in recorded[0][1]

    book.unlink()
    assert queue.get_status()[QueueStatus.COMPLETE][task.task_id].download_path is None
    assert queue.add(_make_task(), replace_completed=True)

    assert recorded == [recorded[0], recorded[0]]


def test_exception_in_terminal_hook_keeps_task_blocked_until_retry_succeeds():
    """Unhandled terminal hook exceptions retain _completing and retry before allowing reuse."""
    queue = BookQueue()
    queue.add(_make_task("task-1"))
    assert queue.get_next() is not None

    should_raise = True

    def hook(*_args):
        if should_raise:
            raise KeyError("boom")
        return True

    queue.set_terminal_status_hook(hook)
    with pytest.raises(KeyError):
        queue.update_status("task-1", QueueStatus.COMPLETE)

    with pytest.raises(KeyError):
        queue.add(_make_task("task-1"), replace_completed=True)

    should_raise = False
    assert queue.add(_make_task("task-1"), replace_completed=True) is True


def test_worker_passes_over_replacement_until_queue_hook_finishes():
    """get_next skips a queued task while its queue-time recording hook is running."""
    queue = BookQueue()
    queue.add(_make_task("task-1"))
    assert queue.get_next() is not None
    queue.update_status("task-1", QueueStatus.COMPLETE)

    seen_during_hook = []
    queue.set_queue_hook(lambda _id, _task: seen_during_hook.append(queue.get_next()))

    assert queue.add(_make_task("task-1"), replace_completed=True) is True
    assert seen_during_hook == [None]
    next_item = queue.get_next()
    assert next_item is not None and next_item[0] == "task-1"


def test_failed_replacement_history_write_does_not_block_other_tasks():
    queue = BookQueue()
    assert queue.add(_make_task())
    assert queue.get_next() is not None
    queue.update_status("task-1", QueueStatus.COMPLETE)
    queue.set_queue_hook(lambda task_id, _task: task_id != "task-1")
    assert queue.add(_make_task(), replace_completed=True)
    assert queue.add(_make_task("other"))

    next_item = queue.get_next()
    assert next_item is not None and next_item[0] == "other"
    assert queue.get_next() is None


def test_retry_during_replacement_recording_does_not_restore_old_queue_item():
    queue = BookQueue()
    assert queue.add(_make_task())
    assert queue.get_next() is not None
    queue.update_status("task-1", QueueStatus.COMPLETE)

    queue.set_queue_hook(lambda *_: False)
    assert queue.add(_make_task(), replace_completed=True)
    queue.set_queue_hook(lambda *_: True)
    record = queue._record_queued_task

    def record_then_retry(task_id, task, hook):
        # Another request can cancel and retry between successful recording and
        # the polling worker restoring its temporarily held item.
        record(task_id, task, lambda *_: True)
        assert queue.cancel_download(task_id)
        assert queue.enqueue_existing(task_id)

    with patch.object(queue, "_record_queued_task", side_effect=record_then_retry):
        assert queue.get_next()[0] == "task-1"

    queue.update_status("task-1", QueueStatus.COMPLETE)
    assert queue.get_next() is None


def test_a_cancel_reaches_a_worker_that_has_not_reported_yet():
    """get_next leaves a task "queued" until its worker's first status update; cancelling it
    then must still set the worker's flag, or a worker that never reports never stops."""
    queue = BookQueue()
    assert queue.add(_make_task("handed-out")) is True
    handed_out = queue.get_next()
    assert handed_out is not None
    _task_id, cancel_flag = handed_out

    assert queue.cancel_download("handed-out") is True

    assert cancel_flag.is_set()
    assert queue.get_task_status("handed-out") == QueueStatus.CANCELLED


def _hand_out_then_retry(queue: BookQueue, task_id: str):
    assert queue.add(_make_task(task_id)) is True
    handed_out = queue.get_next()
    assert handed_out is not None
    assert queue.cancel_download(task_id) is True
    assert queue.enqueue_existing(task_id) is True
    return handed_out[1]


def test_a_replaced_attempt_cannot_change_the_retry_that_replaced_it():
    """A worker that returns after its task was queued again used to set its final status on
    the retry, which then never started."""
    queue = BookQueue()
    old_flag = _hand_out_then_retry(queue, "retried")

    queue.update_status_message("retried", "Download failed", attempt=old_flag)
    queue.update_status("retried", QueueStatus.ERROR, attempt=old_flag)

    assert old_flag.is_set()
    assert queue.get_task_status("retried") == QueueStatus.QUEUED
    task = queue.get_task("retried")
    assert task is not None
    assert task.status_message != "Download failed"
    handed_out = queue.get_next()
    assert handed_out is not None
    assert handed_out[0] == "retried"


def test_a_stall_of_a_replaced_attempt_does_not_cancel_the_retry():
    queue = BookQueue()
    old_flag = _hand_out_then_retry(queue, "retried")

    assert queue.cancel_download("retried", attempt=old_flag) is False
    assert queue.get_task_status("retried") == QueueStatus.QUEUED


def test_handing_out_a_task_again_replaces_its_last_attempt():
    queue = BookQueue()
    old_flag = _hand_out_then_retry(queue, "retried")
    handed_out = queue.get_next()
    assert handed_out is not None
    new_flag = handed_out[1]

    queue.update_status("retried", QueueStatus.DOWNLOADING, attempt=new_flag)

    assert old_flag.is_set()
    assert not new_flag.is_set()
    assert queue.get_task_status("retried") == QueueStatus.DOWNLOADING


def test_a_task_cancelled_while_queued_and_added_again_is_handed_out_once():
    """Its first queue entry stayed behind, so the task used to start twice at once."""
    queue = BookQueue()
    assert queue.add(_make_task("again")) is True
    assert queue.cancel_download("again") is True
    assert queue.add(_make_task("again")) is True

    handed_out = queue.get_next()
    assert handed_out is not None
    assert handed_out[0] == "again"
    assert queue.get_next() is None


def test_a_worker_whose_task_was_cleared_cannot_cancel_the_task_added_again():
    """A cancelled worker that stays blocked past STATUS_TIMEOUT outlives its task's entry."""
    queue = BookQueue()
    assert queue.add(_make_task("again")) is True
    handed_out = queue.get_next()
    assert handed_out is not None
    old_flag = handed_out[1]
    assert queue.cancel_download("again") is True
    with patch.object(BookQueue, "_status_timeout", timedelta(seconds=0)):
        queue.refresh()
    assert queue.get_task("again") is None

    assert queue.add(_make_task("again")) is True
    assert queue.get_next() is not None
    queue.update_status("again", QueueStatus.CANCELLED, attempt=old_flag)

    assert queue.get_task_status("again") == QueueStatus.QUEUED


def test_a_replaced_attempt_cannot_record_a_download_path_on_the_retry(tmp_path):
    queue = BookQueue()
    old_flag = _hand_out_then_retry(queue, "retried")
    delivered = tmp_path / "Book.epub"
    delivered.write_text("book")

    queue.update_download_path("retried", str(delivered), complete=True, attempt=old_flag)

    assert queue.get_task_status("retried") == QueueStatus.QUEUED
    task = queue.get_task("retried")
    assert task is not None
    assert task.download_path is None


def test_adding_a_task_keeps_the_others_when_a_worker_takes_the_last_entry_meanwhile():
    """get_next takes entries without the queue lock, so the queue can run out mid-drain."""
    import queue as queue_module

    queue = BookQueue()
    assert queue.add(_make_task("waiting")) is True
    assert queue.add(_make_task("taken")) is True
    real_get = queue._queue.get_nowait
    calls = [0]

    def get_nowait():
        calls[0] += 1
        if calls[0] == 1:
            return real_get()
        # Another thread took "taken" between empty() and this call.
        real_get()
        raise queue_module.Empty

    with patch.object(queue._queue, "get_nowait", side_effect=get_nowait):
        assert queue.add(_make_task("new")) is True

    handed_out = [queue.get_next(), queue.get_next(), queue.get_next()]
    assert [item[0] for item in handed_out if item is not None] == ["waiting", "new"]
