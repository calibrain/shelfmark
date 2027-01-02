from threading import Event

from shelfmark.core.config import config
from shelfmark.core.models import DownloadTask, with_task_suffix
from shelfmark.release_sources.direct_download import DirectDownloadHandler


def test_direct_download_handler_builds_staging_filename_from_browse_record(monkeypatch):
    captured = {}

    def fake_download_book(book_info, book_path, progress_callback, cancel_flag, status_callback):
        captured["title"] = book_info.title
        captured["year"] = book_info.year
        captured["path"] = book_path
        return "https://example.com/file.epub"

    from shelfmark.release_sources.direct_download import handler as dd

    monkeypatch.setattr(dd, "_download_book", fake_download_book)
    monkeypatch.setattr(
        config,
        "get",
        lambda key, default=None: "rename" if key == "FILE_ORGANIZATION" else default,
    )

    task = DownloadTask(
        task_id="92c7879138d18678b763118250228955",
        source="direct_download",
        title="Project Hail Mary: A Novel",
        author="Andy Weir",
        year="2021",
        format="epub",
    )

    handler = DirectDownloadHandler()
    result = handler.download(task, Event(), lambda _progress: None, lambda _status, _message: None)

    assert result is not None
    assert captured["title"] == "Project Hail Mary: A Novel"
    assert captured["year"] == "2021"
    expected_name = with_task_suffix(
        "Andy Weir - Project Hail Mary_ A Novel (2021).epub",
        task.task_id,
    )
    assert captured["path"].name == expected_name


def test_direct_download_handler_uses_source_id_filename_when_organization_disabled(monkeypatch):
    captured = {}

    def fake_download_book(book_info, book_path, progress_callback, cancel_flag, status_callback):
        captured["path"] = book_path
        return "https://example.com/file.epub"

    from shelfmark.release_sources.direct_download import handler as dd

    monkeypatch.setattr(dd, "_download_book", fake_download_book)
    monkeypatch.setattr(
        config,
        "get",
        lambda key, default=None: "none" if key == "FILE_ORGANIZATION" else default,
    )

    task = DownloadTask(
        task_id="aa-md5-hash",
        source="direct_download",
        title="Ignored Human Title",
        author="Ignored Author",
        year="2024",
        format="epub",
    )

    handler = DirectDownloadHandler()
    result = handler.download(task, Event(), lambda _progress: None, lambda _status, _message: None)

    assert result is not None
    assert captured["path"].name == with_task_suffix("aa-md5-hash.epub", task.task_id)


def test_direct_download_handler_skips_download_when_cancelled_before_start(monkeypatch):
    status_updates: list[tuple[str, str | None]] = []

    def unexpected_download(*_args, **_kwargs):
        raise AssertionError("_download_book should not run when the task is already cancelled")

    from shelfmark.release_sources.direct_download import handler as dd

    monkeypatch.setattr(dd, "_download_book", unexpected_download)

    task = DownloadTask(
        task_id="cancel-me",
        source="direct_download",
        title="Cancelled Book",
        format="epub",
    )
    cancel_flag = Event()
    cancel_flag.set()

    handler = DirectDownloadHandler()
    result = handler.download(
        task,
        cancel_flag,
        lambda _progress: None,
        lambda status, message: status_updates.append((status, message)),
    )

    assert result is None
    assert status_updates == [("cancelled", "Cancelled")]


def test_direct_download_handler_removes_partial_file_when_cancelled_after_download(
    monkeypatch, tmp_path
):
    status_updates: list[tuple[str, str | None]] = []

    def fake_download_book(book_info, book_path, progress_callback, cancel_flag, status_callback):
        book_path.write_text("partial")
        cancel_flag.set()
        return "https://example.com/file.epub"

    from shelfmark.release_sources.direct_download import handler as dd

    monkeypatch.setattr(dd, "_download_book", fake_download_book)
    monkeypatch.setattr(dd, "TMP_DIR", tmp_path)
    monkeypatch.setattr(
        config,
        "get",
        lambda key, default=None: "rename" if key == "FILE_ORGANIZATION" else default,
    )

    task = DownloadTask(
        task_id="cancel-after-download",
        source="direct_download",
        title="Partial Book",
        author="A. Author",
        year="2024",
        format="epub",
    )
    cancel_flag = Event()

    handler = DirectDownloadHandler()
    result = handler.download(
        task,
        cancel_flag,
        lambda _progress: None,
        lambda status, message: status_updates.append((status, message)),
    )

    expected_path = tmp_path / with_task_suffix(
        "A. Author - Partial Book (2024).epub",
        task.task_id,
    )

    assert result is None
    assert not expected_path.exists()
    assert status_updates[-1] == ("cancelled", "Cancelled")


def _hostile_run(monkeypatch, tmp_path, *, file_org, task, cancel_after=False):
    from shelfmark.release_sources.direct_download import handler as dd

    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    seen: list = []

    def fake_download_book(book_info, book_path, progress_callback, cancel_flag, status_callback):
        seen.append(book_path)
        if cancel_after:
            cancel_flag.set()
        return None

    monkeypatch.setattr(dd, "_download_book", fake_download_book)
    monkeypatch.setattr(dd, "TMP_DIR", tmp_dir)
    monkeypatch.setattr(
        config,
        "get",
        lambda key, default=None: file_org if key == "FILE_ORGANIZATION" else default,
    )
    cancel_flag = Event()
    result = DirectDownloadHandler().download(
        task, cancel_flag, lambda _p: None, lambda _s, _m: None
    )
    return tmp_dir, seen, result


def test_direct_download_handler_never_stages_outside_tmp_dir_via_format(monkeypatch, tmp_path):
    (tmp_path / "config").mkdir()
    victim = tmp_path / "config" / "x"
    victim.write_text("keep")
    task = DownloadTask(
        task_id="id",
        source="direct_download",
        title=".",
        format="/../config/x",
    )
    tmp_dir, seen, _ = _hostile_run(
        monkeypatch, tmp_path, file_org="rename", task=task, cancel_after=True
    )
    for path in seen:
        assert path.resolve().parent == tmp_dir.resolve()
    assert victim.read_text() == "keep"


def test_direct_download_handler_refuses_hostile_source_id(monkeypatch, tmp_path):
    (tmp_path / "config").mkdir()
    victim = tmp_path / "config" / "x.bin"
    victim.write_text("keep")
    task = DownloadTask(
        task_id="../config/x",
        source="direct_download",
        title="t",
        format="bin",
    )
    _tmp_dir, seen, result = _hostile_run(
        monkeypatch, tmp_path, file_org="none", task=task, cancel_after=True
    )
    assert result is None
    assert seen == []
    assert victim.read_text() == "keep"


def test_a_replaced_attempt_leaves_the_file_the_retry_downloads_to_the_same_path(
    monkeypatch, tmp_path
):
    from shelfmark.core.queue import AttemptFlag
    from shelfmark.release_sources.direct_download import handler as dd

    def fake_download_book(book_info, book_path, progress_callback, cancel_flag, status_callback):
        book_path.write_text("the retry's download")
        # The task was cancelled and queued again while this attempt was downloading.
        cancel_flag.replaced = True
        cancel_flag.set()
        return "https://example.com/file.epub"

    monkeypatch.setattr(dd, "_download_book", fake_download_book)
    monkeypatch.setattr(dd, "TMP_DIR", tmp_path)
    monkeypatch.setattr(
        config,
        "get",
        lambda key, default=None: "rename" if key == "FILE_ORGANIZATION" else default,
    )
    task = DownloadTask(
        task_id="replaced",
        source="direct_download",
        title="Shared Book",
        author="A. Author",
        year="2024",
        format="epub",
    )

    result = DirectDownloadHandler().download(
        task, AttemptFlag(), lambda _progress: None, lambda _status, _message: None
    )

    assert result is None
    assert (tmp_path / "A. Author - Shared Book (2024).epub").exists()
