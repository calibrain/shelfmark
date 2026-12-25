"""Browser diagnostics never reuse a previous launch's log."""

import asyncio
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from shelfmark.bypass import internal_bypasser as bypass


@pytest.fixture
def debug_browser(monkeypatch, tmp_path):
    """A browser launch with everything outside the log handling stubbed."""
    monkeypatch.setattr(bypass, "LOG_DIR", tmp_path)
    monkeypatch.setattr(bypass.app_config, "get", lambda key, default=None: key == "DEBUG")
    monkeypatch.setattr(bypass.app_config, "DEFAULT_SLEEP", 0)
    monkeypatch.setattr(bypass, "_load_seleniumbase", lambda: None)
    monkeypatch.setattr(bypass, "_use_browser_sandbox", lambda: False)
    monkeypatch.setattr(bypass, "get_screen_size", lambda: (1280, 800))
    monkeypatch.setattr(bypass.env, "DOCKERMODE", False)
    monkeypatch.setattr(bypass, "_start_ffmpeg_recording", lambda **kwargs: None)

    class Relay:
        async def start(self):
            """Stand in for starting a browser or its relay."""
            return "http://127.0.0.1:12345"

        async def close(self):
            """Stand in for closing the relay."""
            pass

    monkeypatch.setattr(bypass, "BrowserRelay", Relay)
    return tmp_path


def log_path(arguments):
    """The log file named in the browser arguments."""
    return Path(
        next(arg.removeprefix("--log-file=") for arg in arguments if arg.startswith("--log-file="))
    )


def test_failed_then_successful_start_keeps_both_logs(debug_browser, monkeypatch, caplog):
    """A later launch leaves the failed launch's log alone."""
    paths = []
    failure = Exception("Failed to connect to the browser")

    async def start(**kwargs):
        """Stand in for starting a browser or its relay."""
        path = log_path(kwargs["browser_args"])
        paths.append(path)
        path.write_text("private failure evidence" if len(paths) == 1 else "successful launch")
        if len(paths) == 1:
            raise failure
        return SimpleNamespace()

    monkeypatch.setattr(bypass, "cdp_driver", SimpleNamespace(start_async=start))
    with pytest.raises(RuntimeError) as caught:
        asyncio.run(bypass._create_cdp_browser())
    assert caught.value.__cause__ is failure
    asyncio.run(bypass._create_cdp_browser())

    assert paths[0] != paths[1]
    assert paths[0].read_text() == "private failure evidence"
    assert paths[1].read_text() == "successful launch"
    assert "private failure evidence" not in caplog.text


def test_debug_disabled_creates_no_logs(debug_browser, monkeypatch):
    """Without Debug mode nothing is written."""
    monkeypatch.setattr(bypass.app_config, "get", lambda key, default=None: False)
    assert not any(arg.startswith("--log-file=") for arg in bypass._get_browser_args())
    assert list(debug_browser.iterdir()) == []


def test_log_retention_keeps_newest_ten_and_unrelated_files(debug_browser):
    """Only the oldest browser logs are pruned."""
    unrelated = debug_browser / "shelfmark.log"
    unrelated.write_text("application log")
    paths = []
    for index in range(12):
        path = log_path(bypass._get_browser_args())
        path.write_text(str(index))
        os.utime(path, (1_700_000_000 + index, 1_700_000_000 + index))
        paths.append(path)
    assert not paths[0].exists()
    assert not paths[1].exists()
    assert all(path.read_text() == str(index) for index, path in enumerate(paths) if index >= 2)
    assert unrelated.read_text() == "application log"


def test_relative_log_directory_preserves_current_log_with_future_dated_history(
    debug_browser, monkeypatch
):
    """The new log survives even when older ones look newer."""
    monkeypatch.chdir(debug_browser)
    monkeypatch.setattr(bypass, "LOG_DIR", Path("."))
    previous = []
    future = debug_browser.stat().st_mtime + 86400
    for index in range(10):
        path = debug_browser / f"chrome_browser-{index}.log"
        path.write_text(str(index))
        os.utime(path, (future + index, future + index))
        previous.append(path)

    current = log_path(bypass._get_browser_args())

    assert current.is_absolute()
    assert current.is_file()
    assert not previous[0].exists()
    assert all(path.read_text() == str(index) for index, path in enumerate(previous) if index)
    assert len(list(debug_browser.glob("chrome_browser-*.log"))) == 10


@pytest.mark.parametrize("operation", ["create", "prune"])
def test_log_io_failure_does_not_mask_launch_failure(debug_browser, monkeypatch, operation, caplog):
    """A logging error never replaces the startup error."""
    failure = Exception("original startup failure")

    def io_error(*args, **kwargs):
        """Fail the way a read-only or full disk does."""
        raise OSError("private filesystem detail")

    if operation == "create":
        monkeypatch.setattr(bypass.tempfile, "mkstemp", io_error)
    else:
        for index in range(10):
            (debug_browser / f"chrome_browser-{index}.log").write_text("old")
        monkeypatch.setattr(Path, "unlink", io_error)

    async def start(**kwargs):
        """Stand in for starting a browser or its relay."""
        raise failure

    monkeypatch.setattr(bypass, "cdp_driver", SimpleNamespace(start_async=start))
    with pytest.raises(RuntimeError) as caught:
        asyncio.run(bypass._create_cdp_browser())
    assert caught.value.__cause__ is failure
    assert "private filesystem detail" not in caplog.text


def test_log_is_reserved_owner_only(debug_browser):
    """The empty file starts owner-only; Chromium sets its own mode once it writes."""
    path = log_path(bypass._get_browser_args())
    assert path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_log_creation_does_not_follow_symlinks(debug_browser):
    """A symlink named like a log is left alone."""
    target = debug_browser / "unrelated.txt"
    target.write_text("do not change")
    link = debug_browser / "chrome_browser-link.log"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation is not permitted")
    for _ in range(12):
        path = log_path(bypass._get_browser_args())
        assert path != link
    assert link.is_symlink()
    assert target.read_text() == "do not change"


def test_symlinked_log_directory_is_written_through(debug_browser, monkeypatch):
    """A log directory that is a symlink still gets the log."""
    target = debug_browser / "target"
    target.mkdir()
    link = debug_browser / "linked"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is not permitted")
    monkeypatch.setattr(bypass, "LOG_DIR", link)
    path = log_path(bypass._get_browser_args())
    assert (target / path.name).is_file()


def test_log_directory_with_dot_dot_keeps_the_current_log(debug_browser, monkeypatch):
    """A ".." in the path does not get the new log pruned."""
    (debug_browser / "sub").mkdir()
    monkeypatch.setattr(bypass, "LOG_DIR", debug_browser / "sub" / "..")
    future = debug_browser.stat().st_mtime + 86400
    for index in range(10):
        path = debug_browser / f"chrome_browser-{index}.log"
        path.write_text(str(index))
        os.utime(path, (future + index, future + index))

    current = log_path(bypass._get_browser_args())

    assert current.is_file()
    assert len(list(debug_browser.glob("chrome_browser-*.log"))) == 10


def test_log_directory_with_a_symlink_before_dot_dot_is_one_directory(debug_browser, monkeypatch):
    """Normalizing the text and following the link name different directories."""
    (debug_browser / "real" / "child").mkdir(parents=True)
    link = debug_browser / "link"
    try:
        link.symlink_to(debug_browser / "real" / "child", target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is not permitted")
    monkeypatch.setattr(bypass, "LOG_DIR", link / "..")

    path = log_path(bypass._get_browser_args())

    assert path.parent == debug_browser / "real"
    assert path.is_file()
