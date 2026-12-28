"""The custom script's opt-in run before a folder delivery, using real scripts and files."""

import json
import subprocess
import sys
import zipfile
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

import pytest

from shelfmark.core.models import DownloadTask, SearchMode
from shelfmark.core.queue import AttemptFlag

BLOCK = 'sys.exit("wrong book")'


class Env:
    """A staging folder, a library, and a script that records each run before deciding."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.staging = base / "staging"
        self.library = base / "library"
        self.staging.mkdir()
        self.library.mkdir()
        self.script = base / "check.py"
        self.calls = base / "calls.jsonl"
        self.statuses: list[tuple[str, str | None]] = []
        self.settings: dict[str, object] = {"CUSTOM_SCRIPT_PRE_DELIVERY": True}

    def write_script(self, before_delivery: str = "pass") -> None:
        """``before_delivery`` is the script's code for the pre_transfer phase."""
        self.script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "raw = sys.stdin.read()\n"
            "payload = json.loads(raw) if raw.strip() else None\n"
            f"library = {str(self.library)!r}\n"
            "delivered = [f for _, _, files in os.walk(library) for f in files]\n"
            "call = {'arg': sys.argv[1], 'payload': payload, 'delivered': delivered}\n"
            f"with open({str(self.calls)!r}, 'a') as log:\n"
            "    log.write(json.dumps(call) + '\\n')\n"
            "if payload and payload['phase'] == 'pre_transfer':\n"
            f"    {before_delivery}\n"
        )
        self.script.chmod(0o755)

    def runs(self) -> list[dict]:
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def delivered(self) -> list[str]:
        return sorted(p.name for p in self.library.rglob("*") if p.is_file())

    def patched(self):
        values = {
            "DESTINATION": str(self.library),
            "INGEST_DIR": str(self.library),
            "DESTINATION_AUDIOBOOK": str(self.library),
            "FILE_ORGANIZATION": "rename",
            "FILE_ORGANIZATION_AUDIOBOOK": "rename",
            "TEMPLATE_RENAME": "{Author} - {Title}",
            "TEMPLATE_AUDIOBOOK_RENAME": "{Author} - {Title}{ - PartNumber}",
            "SUPPORTED_FORMATS": ["epub"],
            "SUPPORTED_AUDIOBOOK_FORMATS": ["mp3"],
            **self.settings,
        }
        config = MagicMock()
        config.get = MagicMock(side_effect=lambda key, default=None, **_: values.get(key, default))
        config.CUSTOM_SCRIPT = str(self.script)
        return (
            patch("shelfmark.core.config.config", config),
            patch("shelfmark.config.env.TMP_DIR", self.staging),
        )

    def deliver(self, source: Path, task: DownloadTask, cancel_flag: Event | None = None):
        from shelfmark.download.postprocess.router import post_process_download

        config, tmp_dir = self.patched()
        with config, tmp_dir:
            return post_process_download(
                source,
                task,
                cancel_flag or Event(),
                lambda status, message: self.statuses.append((status, message)),
                # What the orchestrator always passes.
                preserve_source_on_failure=True,
            )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    environment = Env(tmp_path)
    environment.write_script()
    return environment


def _task(**overrides) -> DownloadTask:
    values = {
        "task_id": "pre-1",
        "source": "direct_download",
        "title": "Dune",
        "author": "Frank Herbert",
        "format": "epub",
        "search_mode": SearchMode.DIRECT,
        **overrides,
    }
    return DownloadTask(**values)


def _book(env: Env, name: str = "book.epub") -> Path:
    path = env.staging / name
    path.write_text("content")
    return path


def test_the_script_runs_before_and_after_delivery(env):
    source = _book(env)

    result = env.deliver(source, _task())

    assert result is not None
    assert env.delivered() == ["Frank Herbert - Dune.epub"]
    before, after = env.runs()
    assert before["delivered"] == []
    assert before["arg"] == str(source)
    assert before["payload"]["phase"] == "pre_transfer"
    assert before["payload"]["task"]["title"] == "Dune"
    assert before["payload"]["paths"] == {
        "destination": str(env.library),
        "target": str(source),
        "source_paths": [str(source)],
    }
    assert "transfer" not in before["payload"]
    # The run after delivery is unchanged: the JSON payload option is off here.
    assert after == {"arg": result, "payload": None, "delivered": ["Frank Herbert - Dune.epub"]}
    assert ("resolving", "Running custom script before delivery") in env.statuses


def test_it_is_off_by_default(env):
    env.settings = {}
    env.write_script(BLOCK)

    result = env.deliver(_book(env), _task())

    assert result is not None
    assert [run["arg"] for run in env.runs()] == [result]


def test_the_run_after_delivery_keeps_final_paths_in_its_payload(env):
    env.settings["CUSTOM_SCRIPT_JSON_PAYLOAD"] = True

    result = env.deliver(_book(env), _task())

    payload = env.runs()[1]["payload"]
    assert payload["phase"] == "post_transfer"
    assert payload["paths"]["final_paths"] == [result]
    assert "source_paths" not in payload["paths"]


def test_a_non_zero_exit_blocks_the_delivery_and_keeps_the_download(env):
    env.write_script(BLOCK)
    source = _book(env)

    assert env.deliver(source, _task()) is None

    assert env.delivered() == []
    assert source.read_text() == "content"
    assert len(env.runs()) == 1
    assert env.statuses[-1] == ("error", "Blocked by custom script: wrong book")


def test_a_missing_script_blocks_the_delivery(env):
    env.script.unlink()
    source = _book(env)

    assert env.deliver(source, _task()) is None

    assert env.delivered() == []
    assert source.exists()
    assert env.statuses[-1] == ("error", f"Custom script not found: {env.script}")


def test_a_script_that_times_out_blocks_the_delivery(env):
    from shelfmark.download.activity import STALL_TIMEOUT_SECONDS

    source = _book(env)

    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("check", 60)) as run:
        assert env.deliver(source, _task()) is None

    assert run.call_args.kwargs["timeout"] == 60
    assert run.call_args.kwargs["timeout"] < STALL_TIMEOUT_SECONDS
    assert env.delivered() == []
    assert source.exists()
    assert env.statuses[-1] == ("error", "Custom script timed out")


def test_relative_path_mode_still_passes_an_absolute_path_before_delivery(env):
    env.settings["CUSTOM_SCRIPT_PATH_MODE"] = "relative"
    source = _book(env)

    env.deliver(source, _task())

    assert [run["arg"] for run in env.runs()] == [str(source), "Frank Herbert - Dune.epub"]


def test_several_files_are_one_run_on_their_folder_without_the_skipped_ones(env):
    release = env.staging / "release"
    release.mkdir()
    for name in ("01.mp3", "02.mp3", "sample.mp3"):
        (release / name).write_text(name)
    task = _task(format="mp3", content_type="audiobook", ignored_files=["sample.mp3"])
    env.write_script(BLOCK)

    assert env.deliver(release, task) is None

    (run,) = env.runs()
    assert run["arg"] == str(release)
    assert sorted(run["payload"]["paths"]["source_paths"]) == [
        str(release / "01.mp3"),
        str(release / "02.mp3"),
    ]
    assert len(list(release.iterdir())) == 3


def test_a_blocked_archive_keeps_the_archive_and_drops_the_extracted_copy(env):
    archive = env.staging / "book.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("inside.epub", "content")
    env.write_script(BLOCK)

    assert env.deliver(archive, _task()) is None

    (extracted,) = env.runs()[0]["payload"]["paths"]["source_paths"]
    assert Path(extracted).name == "inside.epub"
    assert list(env.staging.iterdir()) == [archive]


def test_a_blocked_torrent_leaves_the_seeding_file_alone(env):
    downloads = env.base / "downloads"
    downloads.mkdir()
    seeding = downloads / "book.epub"
    seeding.write_text("content")
    env.write_script(BLOCK)
    task = _task(
        source="prowlarr",
        search_mode=SearchMode.UNIVERSAL,
        original_download_path=str(seeding),
    )

    assert env.deliver(seeding, task) is None

    assert env.delivered() == []
    assert seeding.read_text() == "content"


@pytest.mark.parametrize("decision", ["pass", BLOCK])
@pytest.mark.parametrize("retried", [False, True])
def test_a_cancel_while_the_script_runs_delivers_nothing(env, decision, retried):
    """Once the task is also retried, the newer attempt reuses the file, so it has to stay."""
    env.write_script(decision)
    source = _book(env)
    flag = AttemptFlag()
    real_run = subprocess.run

    def _cancel_during_run(*args, **kwargs):
        flag.replaced = retried
        flag.set()
        return real_run(*args, **kwargs)

    with patch("subprocess.run", side_effect=_cancel_during_run):
        assert env.deliver(source, _task(), flag) is None

    assert env.delivered() == []
    assert len(env.runs()) == 1
    assert source.exists() is retried


def test_a_retry_checks_the_kept_file_again_without_downloading(env, monkeypatch):
    import shelfmark.download.orchestrator as orchestrator

    env.write_script(BLOCK)
    source = _book(env)
    task = _task()
    handler = MagicMock()
    handler.download.return_value = str(source)
    queue = MagicMock()
    queue.get_task.return_value = task
    monkeypatch.setattr(orchestrator, "book_queue", queue)
    monkeypatch.setattr(orchestrator, "get_handler", lambda _source: handler)
    monkeypatch.setattr(orchestrator, "_source_unavailable_message", lambda _source: None)

    config, tmp_dir = env.patched()
    with config, tmp_dir:
        assert orchestrator._download_task(task.task_id, Event()) is None
        assert task.last_error_message == "Blocked by custom script: wrong book"
        handler.post_process_cleanup.assert_called_once_with(task, success=False)
        assert task.staged_path == str(source)

        env.write_script("pass")
        assert orchestrator._download_task(task.task_id, Event()) is not None

    handler.download.assert_called_once()
    assert env.delivered() == ["Frank Herbert - Dune.epub"]


def test_booklore_runs_script_before_upload_and_blocks_on_nonzero(env):
    from shelfmark.download.outputs.booklore import process_booklore_output

    source = _book(env)
    task = _task(task_id="pre-booklore-1")
    config_values = {
        "BOOKLORE_HOST": "http://booklore:6060",
        "BOOKLORE_USERNAME": "admin",
        "BOOKLORE_PASSWORD": "secret",
        "BOOKLORE_DESTINATION": "library",
        "BOOKLORE_LIBRARY_ID": "1",
        "BOOKLORE_PATH_ID": "1",
        "SUPPORTED_FORMATS": ["epub"],
        "CUSTOM_SCRIPT_PRE_DELIVERY": True,
    }
    cfg = MagicMock()
    cfg.get = MagicMock(side_effect=lambda key, default=None, **_: config_values.get(key, default))
    cfg.CUSTOM_SCRIPT = str(env.script)

    env.write_script(BLOCK)
    with (
        patch("shelfmark.core.config.config", cfg),
        patch("shelfmark.config.env.TMP_DIR", env.staging),
        patch("shelfmark.download.outputs.booklore.booklore_login") as mock_login,
        patch("shelfmark.download.outputs.booklore.booklore_upload_file") as mock_upload,
    ):
        result = process_booklore_output(
            source,
            task,
            Event(),
            lambda status, message: env.statuses.append((status, message)),
            preserve_source_on_failure=True,
        )

    assert result is None
    mock_login.assert_not_called()
    mock_upload.assert_not_called()
    assert env.runs()[0]["payload"]["phase"] == "pre_transfer"
    assert env.runs()[0]["payload"]["output"]["mode"] == "booklore"

    env.statuses.clear()
    env.calls.unlink()
    env.write_script("pass")
    with (
        patch("shelfmark.core.config.config", cfg),
        patch("shelfmark.config.env.TMP_DIR", env.staging),
        patch("shelfmark.download.outputs.booklore.booklore_login", return_value="tok") as mock_login,
        patch("shelfmark.download.outputs.booklore.booklore_upload_file") as mock_upload,
        patch("shelfmark.download.outputs.booklore.booklore_refresh_library"),
    ):
        result = process_booklore_output(
            source,
            task,
            Event(),
            lambda status, message: env.statuses.append((status, message)),
            preserve_source_on_failure=True,
        )

    assert result == "booklore://pre-booklore-1"
    mock_login.assert_called_once()
    mock_upload.assert_called_once()
    before, after = env.runs()
    assert before["payload"]["phase"] == "pre_transfer"
    assert after["payload"] is None


def test_email_runs_script_before_send_and_blocks_on_nonzero(env):
    from shelfmark.download.outputs.email import process_email_output

    source = _book(env)
    task = _task(task_id="pre-email-1", output_args={"to": "kindle@example.com"})
    config_values = {
        "EMAIL_SMTP_HOST": "smtp.example.com",
        "EMAIL_SMTP_PORT": 587,
        "EMAIL_SMTP_SECURITY": "starttls",
        "EMAIL_FROM": "sender@example.com",
        "EMAIL_ATTACHMENT_SIZE_LIMIT_MB": 25,
        "SUPPORTED_FORMATS": ["epub"],
        "CUSTOM_SCRIPT_PRE_DELIVERY": True,
    }
    cfg = MagicMock()
    cfg.get = MagicMock(side_effect=lambda key, default=None, **_: config_values.get(key, default))
    cfg.CUSTOM_SCRIPT = str(env.script)

    env.write_script(BLOCK)
    with (
        patch("shelfmark.core.config.config", cfg),
        patch("shelfmark.config.env.TMP_DIR", env.staging),
        patch("shelfmark.download.outputs.email.compose_email_message") as mock_compose,
        patch("shelfmark.download.outputs.email.send_email_message") as mock_send,
    ):
        result = process_email_output(
            source,
            task,
            Event(),
            lambda status, message: env.statuses.append((status, message)),
            preserve_source_on_failure=True,
        )

    assert result is None
    mock_compose.assert_not_called()
    mock_send.assert_not_called()
    assert env.runs()[0]["payload"]["phase"] == "pre_transfer"
    assert env.runs()[0]["payload"]["output"]["mode"] == "email"

    env.statuses.clear()
    env.calls.unlink()
    env.write_script("pass")
    with (
        patch("shelfmark.core.config.config", cfg),
        patch("shelfmark.config.env.TMP_DIR", env.staging),
        patch("shelfmark.download.outputs.email.compose_email_message", return_value=MagicMock()) as mock_compose,
        patch("shelfmark.download.outputs.email.send_email_message") as mock_send,
    ):
        result = process_email_output(
            source,
            task,
            Event(),
            lambda status, message: env.statuses.append((status, message)),
            preserve_source_on_failure=True,
        )

    assert result == "email://pre-email-1"
    mock_compose.assert_called_once()
    mock_send.assert_called_once()
    before, after = env.runs()
    assert before["payload"]["phase"] == "pre_transfer"
    assert after["payload"] is None
