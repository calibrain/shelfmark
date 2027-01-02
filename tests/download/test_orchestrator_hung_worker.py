"""A worker that ignores its cancel must not keep the download queue stuck.

From a user's log: three downloads through SABnzbd were cancelled as stalled, but their
workers were blocked in a call that never checked the cancel flag, so they never returned.
Each kept its pool slot, and with MAX_CONCURRENT_DOWNLOADS=3 nothing was started again for
five days while every new request sat at "Queued". One of the three was the same release
queued again while its first worker was still blocked: it shared the task id of the stalled
attempt and so was never checked for a stall itself.
"""

from __future__ import annotations

import threading
from concurrent.futures import Future
from threading import Event
from unittest.mock import MagicMock

import pytest

from shelfmark.core.models import DownloadTask, QueueStatus

MAIN_LOOP_SLEEP = 10.0  # a stagger sleep (2-5s) can never be mistaken for the loop's own pause


class _StopLoop(BaseException):
    """Ends the coordinator loop; a BaseException so its `except Exception` lets it through."""


class _HungPool:
    """Stands in for the thread pool: every worker it starts blocks and ignores its cancel.

    Like the workers in the log, each reports one status first ("Sending to sabnzbd") unless
    `reports_first` is off, and is never heard from again.
    """

    reports_first = True

    def __init__(self, *args, **kwargs) -> None:
        self.max_workers = kwargs.get("max_workers")
        self.started: list[tuple[str, Event, Future]] = []
        _HungPool.last = self

    def __enter__(self) -> _HungPool:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def submit(self, fn, task_id, cancel_flag):
        import shelfmark.download.orchestrator as orchestrator

        future: Future = Future()
        if self.reports_first:
            orchestrator.update_download_status(task_id, "resolving", "Sending to sabnzbd")
        self.started.append((task_id, cancel_flag, future))
        return future

    def ids(self) -> list[str]:
        return [task_id for task_id, _flag, _future in self.started]

    def flags(self, task_id: str) -> list[Event]:
        return [flag for tid, flag, _future in self.started if tid == task_id]


def _reset(orchestrator) -> None:
    for tracked in (
        orchestrator._last_activity,
        orchestrator._last_progress_value,
        orchestrator._last_status_event,
        orchestrator._activity_grace,
        orchestrator._activity_grace_seconds,
        orchestrator._progress_last_broadcast,
    ):
        tracked.clear()


def _run(monkeypatch, tasks, *, passes, limit=3, on_pass=None, reports_first=True):
    """Run the coordinator for `passes` loop iterations on a fake clock.

    Each pause of the loop moves the clock on by MAIN_LOOP_SLEEP. `on_pass(n, queue, pool,
    now)` runs after each pass, so a test can act between them as a user would.
    """
    import shelfmark.download.orchestrator as orchestrator
    from shelfmark.core.queue import BookQueue

    _reset(orchestrator)
    queue = BookQueue()
    for task in tasks:
        assert queue.add(task) is True
    clock = [1_000_000.0]
    done = [0]
    failed: list[Exception] = []

    def sleep(delay: float) -> None:
        clock[0] += delay
        if delay != MAIN_LOOP_SLEEP:
            return
        done[0] += 1
        if on_pass is not None:
            try:
                on_pass(done[0], queue, _HungPool.last, clock[0])
            except Exception as exc:
                # The loop logs an Exception and carries on, which would hide a failed assert.
                failed.append(exc)
                raise _StopLoop from exc
        if done[0] >= passes:
            raise _StopLoop

    values = {"MAX_CONCURRENT_DOWNLOADS_PER_SOURCE": 0}
    monkeypatch.setattr(orchestrator, "book_queue", queue)
    monkeypatch.setattr(orchestrator, "ws_manager", None)
    monkeypatch.setattr(orchestrator, "ThreadPoolExecutor", _HungPool)
    monkeypatch.setattr(_HungPool, "reports_first", reports_first)
    monkeypatch.setattr(orchestrator.time, "time", lambda: clock[0])
    monkeypatch.setattr(orchestrator.time, "sleep", sleep)
    monkeypatch.setattr(orchestrator.config, "get", lambda k, d=None: values.get(k, d))
    monkeypatch.setattr(orchestrator.config, "MAX_CONCURRENT_DOWNLOADS", limit, raising=False)
    monkeypatch.setattr(orchestrator.config, "MAIN_LOOP_SLEEP_TIME", MAIN_LOOP_SLEEP, raising=False)
    with pytest.raises(_StopLoop):
        orchestrator.concurrent_download_loop()
    if failed:
        raise failed[0]
    return queue, _HungPool.last


def _t(task_id: str) -> DownloadTask:
    return DownloadTask(task_id=task_id, source="prowlarr", title=task_id)


def _passes_until(seconds: float) -> int:
    return int(seconds // MAIN_LOOP_SLEEP) + 1


def test_workers_that_ignore_their_cancel_do_not_hold_the_queue_forever(monkeypatch):
    import shelfmark.download.orchestrator as orchestrator

    stall = orchestrator.STALL_TIMEOUT
    grace = orchestrator.CANCELLED_WORKER_GRACE_SECONDS
    queue, pool = _run(
        monkeypatch,
        [_t("a"), _t("b"), _t("c"), _t("d")],
        passes=_passes_until(stall + grace + 4 * MAIN_LOOP_SLEEP),
    )

    # a, b and c filled the three slots, never reported anything and never returned.
    # They were found stalled and cancelled, and once their workers had ignored the cancel
    # for the grace period they stopped holding slots, so d started.
    assert pool.ids()[:3] == ["a", "b", "c"]
    assert "d" in pool.ids()
    for task_id in ("a", "b", "c"):
        assert queue.get_task_status(task_id) == QueueStatus.CANCELLED
        assert pool.flags(task_id)[0].is_set()


def test_a_cancelled_worker_keeps_its_slot_while_it_may_still_be_winding_down(monkeypatch):
    import shelfmark.download.orchestrator as orchestrator

    _queue, pool = _run(
        monkeypatch,
        [_t("a"), _t("b")],
        passes=_passes_until(orchestrator.STALL_TIMEOUT + MAIN_LOOP_SLEEP),
        limit=1,
    )

    # a was cancelled moments ago; a worker that honours its flag returns within a poll,
    # so b must not start alongside it yet.
    assert pool.flags("a")[0].is_set()
    assert pool.ids() == ["a"]


def test_a_stall_cancel_sets_the_flag_of_a_worker_that_never_reported(monkeypatch):
    """A worker that blocks before its first status update leaves its task "queued", and
    the cancel must still reach it."""
    import shelfmark.download.orchestrator as orchestrator

    queue, pool = _run(
        monkeypatch,
        [_t("a")],
        passes=_passes_until(orchestrator.STALL_TIMEOUT + MAIN_LOOP_SLEEP),
        reports_first=False,
    )

    # Before, a task with no activity recorded was never found stalled at all.
    assert queue.get_task_status("a") == QueueStatus.CANCELLED
    assert pool.flags("a")[0].is_set()


def test_a_task_queued_again_while_its_old_worker_hangs_is_still_checked_for_a_stall(
    monkeypatch,
):
    """The a8af retry in the user's log was never cancelled and never gave its slot back."""
    import shelfmark.download.orchestrator as orchestrator

    stall = orchestrator.STALL_TIMEOUT
    requeued_at: list[float] = []

    def requeue_once_cancelled(_n, queue, _pool, now):
        if not requeued_at and queue.get_task_status("a") == QueueStatus.CANCELLED:
            assert queue.enqueue_existing("a") is True
            requeued_at.append(now)

    _queue, pool = _run(
        monkeypatch,
        [_t("a")],
        passes=_passes_until(2 * stall + 4 * MAIN_LOOP_SLEEP),
        on_pass=requeue_once_cancelled,
    )

    first, second = pool.flags("a")
    assert first is not second
    assert first.is_set()
    assert second.is_set(), "the second attempt was never checked for a stall"


def test_a_new_attempt_does_not_inherit_the_old_attempts_stall_clock(monkeypatch):
    import shelfmark.download.orchestrator as orchestrator

    stall = orchestrator.STALL_TIMEOUT
    checked: list[bool] = []

    def requeue_then_watch(n, queue, pool, _now):
        if queue.get_task_status("a") == QueueStatus.CANCELLED and len(pool.flags("a")) == 1:
            assert queue.enqueue_existing("a") is True
        elif len(pool.flags("a")) == 2:
            checked.append(pool.flags("a")[1].is_set())

    _run(
        monkeypatch,
        [_t("a")],
        passes=_passes_until(stall + 6 * MAIN_LOOP_SLEEP),
        on_pass=requeue_then_watch,
    )

    # The first attempt's last activity is over STALL_TIMEOUT old, but the retry has only
    # just started and must not be cancelled for it.
    assert checked
    assert not any(checked)


def test_without_spare_threads_left_the_queue_waits_and_says_why(monkeypatch):
    import shelfmark.download.orchestrator as orchestrator

    monkeypatch.setattr(orchestrator, "_MAX_ABANDONED_WORKERS", 1)
    error = MagicMock()
    monkeypatch.setattr(orchestrator.logger, "error", error)
    cycle = orchestrator.STALL_TIMEOUT + orchestrator.CANCELLED_WORKER_GRACE_SECONDS

    _queue, pool = _run(
        monkeypatch,
        [_t("a"), _t("b"), _t("c")],
        passes=_passes_until(3 * cycle),
        limit=1,
    )

    # One spare thread: a is given up on and b takes its place; when b is given up on too
    # there is no thread left for c.
    assert pool.max_workers == 2
    assert pool.ids() == ["a", "b"]
    error.assert_called_once()
    assert "restarted" in error.call_args[0][0]


def test_find_stalled_tasks_counts_the_attempt_start_as_activity():
    import shelfmark.download.orchestrator as orchestrator

    _reset(orchestrator)
    stall = orchestrator.STALL_TIMEOUT

    assert orchestrator._find_stalled_tasks(["t"], 5000.0, {"t": 5000.0 - stall - 1}) == ["t"]
    assert orchestrator._find_stalled_tasks(["t"], 5000.0, {"t": 5000.0 - stall + 1}) == []


def test_a_download_cancelled_before_its_first_status_frees_its_slot_for_the_retry(
    monkeypatch,
):
    """A user cancel used to leave the flag of a worker still at "queued" unset, so a hung
    worker was never given up on and its retry never started."""
    import shelfmark.download.orchestrator as orchestrator

    def cancel_then_retry(n, queue, _pool, _now):
        if n == 1:
            assert queue.cancel_download("a") is True
        elif n == 2:
            assert queue.enqueue_existing("a") is True

    _queue, pool = _run(
        monkeypatch,
        [_t("a")],
        passes=_passes_until(orchestrator.CANCELLED_WORKER_GRACE_SECONDS + 4 * MAIN_LOOP_SLEEP),
        limit=1,
        reports_first=False,
        on_pass=cancel_then_retry,
    )

    first, second = pool.flags("a")
    assert first.is_set()
    assert not second.is_set()


def test_an_attempt_replaced_by_a_retry_is_told_to_stop(monkeypatch):
    def retry_while_running(n, queue, _pool, _now):
        if n == 1:
            assert queue.enqueue_existing("a") is True

    _queue, pool = _run(
        monkeypatch,
        [_t("a")],
        passes=3,
        on_pass=retry_while_running,
    )

    first, second = pool.flags("a")
    assert first.is_set(), "the replaced attempt would hold its slot until a restart"
    assert not second.is_set()


def test_a_worker_that_stalls_after_its_final_status_is_still_given_up_on(monkeypatch):
    """The queue refuses to cancel a task that already failed, but the worker that set the
    status has stopped reporting and not returned, for example inside the terminal hook."""
    import shelfmark.download.orchestrator as orchestrator

    def finish_without_returning(n, queue, _pool, _now):
        if n == 1:
            queue.update_status("a", QueueStatus.ERROR)

    queue, pool = _run(
        monkeypatch,
        [_t("a"), _t("b")],
        passes=_passes_until(
            orchestrator.STALL_TIMEOUT
            + orchestrator.CANCELLED_WORKER_GRACE_SECONDS
            + 4 * MAIN_LOOP_SLEEP
        ),
        limit=1,
        on_pass=finish_without_returning,
    )

    assert pool.flags("a")[0].is_set()
    assert pool.ids() == ["a", "b"]
    assert queue.get_task_status("a") == QueueStatus.ERROR
    assert queue.get_task("a").status_message == "Sending to sabnzbd"


def _record_a_long_download(monkeypatch, tmp_path, *, slow: str):
    """Run a download that stays active for longer than STALL_TIMEOUT, then have its worker
    record the result while the coordinator polls once more.

    `slow` picks what holds the worker up meanwhile: the "stat" of the delivered file, or
    the terminal "hook" that runs once the task is complete.
    """
    import shelfmark.core.queue as queue_module
    import shelfmark.download.orchestrator as orchestrator

    book = tmp_path / "book.epub"
    book.write_bytes(b"book")
    entered = threading.Event()
    release = threading.Event()
    workers: list[threading.Thread] = []
    finishing = _passes_until(orchestrator.STALL_TIMEOUT) + 2

    def hold_up(*_args) -> None:
        entered.set()
        assert release.wait(timeout=5)

    if slow == "stat":
        monkeypatch.setattr(queue_module, "file_identity", hold_up)
    monkeypatch.setattr(orchestrator, "_download_task", lambda _task_id, _flag: str(book))

    def download_then_record(n, queue, pool, _now):
        if n == 1:
            orchestrator.update_download_status("a", "downloading", "Downloading")
            if slow == "hook":
                queue.set_terminal_status_hook(hold_up)
        if n < finishing:
            orchestrator.update_download_progress("a", float(n))
        elif n == finishing:
            worker = threading.Thread(
                target=orchestrator._run_single_download,
                args=("a", pool.flags("a")[0]),
                daemon=True,
            )
            worker.start()
            workers.append(worker)
            assert entered.wait(timeout=5)
        elif n == finishing + 1:
            release.set()
            workers[0].join(timeout=5)
            assert not workers[0].is_alive()
            pool.started[0][2].set_result(None)

    queue, pool = _run(monkeypatch, [_t("a")], passes=finishing + 2, on_pass=download_then_record)
    return orchestrator, queue, pool


def test_a_long_download_is_not_called_stalled_while_its_file_is_read(monkeypatch, tmp_path):
    """A poll that lands while the worker reads the delivered file, with the task still
    downloading, used to cancel the book that had just arrived."""
    orchestrator, queue, pool = _record_a_long_download(monkeypatch, tmp_path, slow="stat")

    assert queue.get_task_status("a") == QueueStatus.COMPLETE
    assert not pool.flags("a")[0].is_set()
    assert queue.get_task("a").status_message == "Downloading"
    assert "a" not in orchestrator._last_activity


def test_a_long_download_is_not_called_stalled_while_its_terminal_hook_runs(monkeypatch, tmp_path):
    orchestrator, queue, pool = _record_a_long_download(monkeypatch, tmp_path, slow="hook")

    assert queue.get_task_status("a") == QueueStatus.COMPLETE
    assert not pool.flags("a")[0].is_set()
    assert queue.get_task("a").status_message == "Downloading"
    assert "a" not in orchestrator._last_activity


def test_a_stalled_attempt_does_not_cancel_the_retry_queued_after_it(monkeypatch):
    """a fails but its worker blocks before returning. The user retries, and the retry waits
    for the slot. The old attempt's stall must not cancel the retry."""
    import shelfmark.download.orchestrator as orchestrator

    def fail_then_retry(n, queue, _pool, _now):
        if n == 1:
            queue.update_status("a", QueueStatus.ERROR)
        elif n == 2:
            assert queue.enqueue_existing("a") is True

    queue, pool = _run(
        monkeypatch,
        [_t("a")],
        passes=_passes_until(orchestrator.STALL_TIMEOUT + 2 * MAIN_LOOP_SLEEP),
        limit=1,
        on_pass=fail_then_retry,
    )

    first, second = pool.flags("a")
    assert first.is_set()
    assert not second.is_set()
    assert queue.get_task_status("a") != QueueStatus.CANCELLED


def test_a_replaced_worker_that_returns_leaves_the_running_retry_its_tracking(monkeypatch):
    import shelfmark.download.orchestrator as orchestrator

    def retry_then_release_the_first(n, queue, pool, _now):
        if n == 1:
            assert queue.enqueue_existing("a") is True
        elif n == 3:
            pool.started[0][2].set_result(None)

    _run(monkeypatch, [_t("a")], passes=4, limit=2, on_pass=retry_then_release_the_first)

    assert "a" in orchestrator._last_activity


def test_a_retry_that_returns_while_the_replaced_worker_hangs_releases_its_tracking(
    monkeypatch,
):
    import shelfmark.download.orchestrator as orchestrator

    def retry_then_release_the_retry(n, queue, pool, _now):
        if n == 1:
            assert queue.enqueue_existing("a") is True
        elif n == 3:
            pool.started[1][2].set_result(None)

    _queue, pool = _run(
        monkeypatch, [_t("a")], passes=4, limit=2, on_pass=retry_then_release_the_retry
    )

    assert len(pool.flags("a")) == 2
    assert "a" not in orchestrator._last_activity
    assert "a" not in orchestrator._last_status_event


def test_a_replaced_worker_that_returns_with_no_retry_running_releases_its_tracking(
    monkeypatch,
):
    import shelfmark.download.orchestrator as orchestrator

    def retry_cancel_then_release_the_first(n, queue, pool, _now):
        if n == 1:
            assert queue.enqueue_existing("a") is True
        elif n == 2:
            # With a limit of one the retry is still waiting behind the first attempt.
            assert queue.cancel_download("a") is True
        elif n == 3:
            pool.started[0][2].set_result(None)

    _queue, pool = _run(
        monkeypatch, [_t("a")], passes=4, limit=1, on_pass=retry_cancel_then_release_the_first
    )

    assert pool.ids() == ["a"]
    assert "a" not in orchestrator._last_activity
    assert "a" not in orchestrator._last_status_event


def _late_worker(monkeypatch, *, retired: bool, returns: str | None = None):
    """Run one worker whose handler reports and returns a file, as a blocked one might once
    it is finally released, with the task already on a newer attempt."""
    import shelfmark.download.orchestrator as orchestrator
    from shelfmark.core.queue import AttemptFlag

    _reset(orchestrator)
    task = DownloadTask(task_id="t", source="prowlarr", title="Book")
    queue = MagicMock()
    queue.get_task.return_value = task
    handler = MagicMock()

    def download(_task, _cancel, progress_callback, status_callback):
        progress_callback(42.0)
        status_callback("downloading", "Downloading")
        status_callback("error", "late failure")
        return returns

    handler.download.side_effect = download
    monkeypatch.setattr(orchestrator, "book_queue", queue)
    monkeypatch.setattr(orchestrator, "ws_manager", None)
    monkeypatch.setattr(orchestrator, "get_handler", lambda _source: handler)
    monkeypatch.setattr(orchestrator, "_source_unavailable_message", lambda _source: None)

    # The newer attempt's tracking, which the late worker must leave alone.
    orchestrator._restart_progress_tracking("t", 123.0)
    flag = AttemptFlag()
    flag.replaced = retired
    orchestrator._process_single_download("t", flag)
    return orchestrator, queue, task, flag


def test_a_replaced_worker_that_returns_late_does_not_touch_the_new_attempt(monkeypatch):
    orchestrator, queue, task, _flag = _late_worker(monkeypatch, retired=True)

    assert orchestrator._last_activity["t"] == 123.0
    queue.update_progress.assert_not_called()
    queue.update_status.assert_not_called()
    queue.update_download_path.assert_not_called()
    assert task.last_error_message is None


def test_a_replaced_worker_returning_a_missing_file_records_nothing(monkeypatch, tmp_path):
    _orchestrator, queue, task, _flag = _late_worker(
        monkeypatch, retired=True, returns=str(tmp_path / "gone.epub")
    )

    queue.update_status_message.assert_not_called()
    assert task.last_error_message is None
    assert task.last_error_type is None


def test_a_worker_that_was_not_replaced_still_reports_as_before(monkeypatch):
    orchestrator, queue, task, flag = _late_worker(monkeypatch, retired=False)

    # Its own tracking is gone, and the stall clock runs from when the download ended.
    assert "t" not in orchestrator._last_status_event
    assert orchestrator._last_activity["t"] > 123.0
    queue.update_progress.assert_called_once_with("t", 42.0)
    queue.update_status.assert_called_with("t", QueueStatus.ERROR, attempt=flag)
    assert task.last_error_message == "late failure"


def test_the_log_names_the_call_a_given_up_worker_is_blocked_in(monkeypatch):
    """The user's thread dump was lost on restart, so nobody knows where the workers hung.
    The warning that gives up on a worker records its stack instead."""
    import shelfmark.download.orchestrator as orchestrator

    _reset(orchestrator)
    release = threading.Event()
    entered = threading.Event()

    def _blocked_in_a_call_that_ignores_cancel(_task_id, _cancel_flag):
        entered.set()
        release.wait(timeout=10)

    monkeypatch.setattr(
        orchestrator, "_run_single_download", _blocked_in_a_call_that_ignores_cancel
    )
    flag = Event()
    worker = threading.Thread(target=orchestrator._process_single_download, args=("t", flag))
    worker.start()
    try:
        assert entered.wait(timeout=5)
        warning = MagicMock()
        monkeypatch.setattr(orchestrator.logger, "warning", warning)
        attempt = orchestrator._Attempt("t", flag, 0.0, cancelled_at=0.0)

        orchestrator._abandon_unresponsive_attempts(
            [attempt], orchestrator.CANCELLED_WORKER_GRACE_SECONDS
        )

        assert attempt.abandoned is True
        stack = warning.call_args[0][-1]
        assert "_blocked_in_a_call_that_ignores_cancel" in stack
    finally:
        release.set()
        worker.join(timeout=5)


def _worker_with_real_queue(monkeypatch, download):
    """Hand out task "a" from a real queue and return a runner for its worker."""
    import shelfmark.download.orchestrator as orchestrator
    from shelfmark.core.queue import BookQueue

    _reset(orchestrator)
    queue = BookQueue()
    assert queue.add(_t("a")) is True
    handed_out = queue.get_next()
    assert handed_out is not None
    handler = MagicMock()
    handler.download.side_effect = download
    monkeypatch.setattr(orchestrator, "book_queue", queue)
    monkeypatch.setattr(orchestrator, "ws_manager", None)
    monkeypatch.setattr(orchestrator, "get_handler", lambda _source: handler)
    monkeypatch.setattr(orchestrator, "_source_unavailable_message", lambda _source: None)
    return orchestrator, queue, handler, handed_out[1]


def test_an_old_worker_returning_after_a_retry_is_queued_leaves_the_retry_waiting(monkeypatch):
    def download(_task, _cancel, _progress_callback, status_callback):
        status_callback("downloading", "Downloading")
        return None

    orchestrator, queue, _handler, flag = _worker_with_real_queue(monkeypatch, download)
    assert queue.cancel_download("a") is True
    assert queue.enqueue_existing("a") is True

    orchestrator._process_single_download("a", flag)

    assert queue.get_task_status("a") == QueueStatus.QUEUED
    handed_out = queue.get_next()
    assert handed_out is not None
    assert handed_out[0] == "a"


def test_a_replaced_worker_leaves_the_staged_file_to_the_newer_attempt(monkeypatch, tmp_path):
    """A newer attempt at the same release downloads to the same staging path."""
    staged = tmp_path / "Author - Book.epub"
    staged.write_text("newer attempt's download")

    def download(_task, _cancel, _progress_callback, _status_callback):
        # Cancelled and queued again while it was downloading.
        assert queue.cancel_download("a") is True
        assert queue.enqueue_existing("a") is True
        return str(staged)

    from shelfmark.download.postprocess import workspace

    orchestrator, queue, _handler, flag = _worker_with_real_queue(monkeypatch, download)
    monkeypatch.setattr(orchestrator, "is_torrent_source", lambda _path, _task: False)
    # As if tmp_path were Shelfmark's TMP_DIR, where staging files live.
    monkeypatch.setattr(workspace, "is_managed_workspace_path", lambda _path: True)

    orchestrator._process_single_download("a", flag)

    assert staged.exists()


@pytest.mark.parametrize("replaced", [False, True])
def test_only_an_attempt_that_was_not_replaced_cleans_up_its_client_job(
    monkeypatch, tmp_path, replaced
):
    """A worker given up on that finally finishes its import still cleans up its client job,
    as any download cancelled during its import does. The job of a replaced attempt is the
    newer attempt's: they share it, and the handler keeps its cleanup by task id."""
    staged = tmp_path / "Book.epub"
    staged.write_text("book")

    def download(_task, _cancel, _progress_callback, _status_callback):
        return str(staged)

    orchestrator, queue, handler, flag = _worker_with_real_queue(monkeypatch, download)

    def post_process_cancelled_meanwhile(*_args, **_kwargs):
        assert queue.cancel_download("a") is True
        orchestrator._abandon_unresponsive_attempts(
            [orchestrator._Attempt("a", flag, 0.0, cancelled_at=0.0)],
            orchestrator.CANCELLED_WORKER_GRACE_SECONDS,
        )
        if replaced:
            assert queue.enqueue_existing("a") is True
        return str(tmp_path / "library" / "Book.epub")

    monkeypatch.setattr(orchestrator, "post_process_download", post_process_cancelled_meanwhile)

    orchestrator._process_single_download("a", flag)

    if replaced:
        handler.post_process_cleanup.assert_not_called()
        assert queue.get_task_status("a") == QueueStatus.QUEUED
    else:
        handler.post_process_cleanup.assert_called_once()
        assert handler.post_process_cleanup.call_args.kwargs == {"success": True}
        assert queue.get_task_status("a") == QueueStatus.CANCELLED


def test_a_replaced_worker_leaves_a_staged_file_kept_for_the_retry(monkeypatch, tmp_path):
    from shelfmark.download.postprocess import workspace

    staged = tmp_path / "Book.epub"
    staged.write_text("staged for a retry")
    orchestrator, queue, _handler, flag = _worker_with_real_queue(
        monkeypatch, lambda *_args: pytest.fail("the staged file should be reused")
    )
    task = queue.get_task("a")
    assert task is not None
    task.staged_path = str(staged)

    def replaced_while_checking(fn, *args):
        # Cancelled and queued again while the worker looked for its staged file.
        if queue.get_task_status("a") != QueueStatus.CANCELLED:
            assert queue.cancel_download("a") is True
            assert queue.enqueue_existing("a") is True
        return fn(*args)

    monkeypatch.setattr(orchestrator, "run_blocking_io", replaced_while_checking)
    monkeypatch.setattr(orchestrator, "is_torrent_source", lambda _path, _task: False)
    monkeypatch.setattr(workspace, "is_managed_workspace_path", lambda _path: True)

    orchestrator._process_single_download("a", flag)

    assert staged.exists()
    assert task.staged_path == str(staged)


def test_a_replaced_worker_discards_its_private_staged_file(monkeypatch, tmp_path):
    from shelfmark.release_sources.alexandria import handler as alexandria_handler
    from shelfmark.release_sources.alexandria.handler import AlexandriaHandler

    staged_dir = tmp_path / "alexandria_abc_12345678"
    staged_dir.mkdir()
    staged = staged_dir / "Author - Book.epub"
    staged.write_text("discarded attempt's download")

    def download(_task, _cancel, _progress_callback, _status_callback):
        # Cancelled and queued again while it was finishing.
        assert queue.cancel_download("a") is True
        assert queue.enqueue_existing("a") is True
        return str(staged)

    orchestrator, queue, handler, flag = _worker_with_real_queue(monkeypatch, download)
    monkeypatch.setattr(alexandria_handler, "TMP_DIR", tmp_path)
    handler.discard_staged_download = AlexandriaHandler().discard_staged_download

    orchestrator._process_single_download("a", flag)

    assert not staged.exists()
    assert not staged_dir.exists()


def test_cancel_after_download_discards_private_staged_file(monkeypatch, tmp_path):
    from shelfmark.download.postprocess import workspace
    from shelfmark.release_sources.alexandria import handler as alexandria_handler
    from shelfmark.release_sources.alexandria.handler import AlexandriaHandler

    staged_dir = tmp_path / "alexandria_abc_12345678"
    staged_dir.mkdir()
    staged = staged_dir / "Author - Book.epub"
    staged.write_text("cancelled attempt's download")

    def download(_task, cancel, _progress_callback, _status_callback):
        cancel.set()
        return str(staged)

    orchestrator, _queue, handler, flag = _worker_with_real_queue(monkeypatch, download)
    monkeypatch.setattr(alexandria_handler, "TMP_DIR", tmp_path)
    monkeypatch.setattr(orchestrator, "is_torrent_source", lambda _path, _task: False)
    monkeypatch.setattr(workspace, "is_managed_workspace_path", lambda _path: True)
    handler.discard_staged_download = AlexandriaHandler().discard_staged_download

    orchestrator._process_single_download("a", flag)

    assert not staged.exists()
    assert not staged_dir.exists()
