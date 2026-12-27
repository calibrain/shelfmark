"""Destination allowlisting and end-to-end delivery/retry behavior."""

import json
import sys
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, Mock

import pytest

import shelfmark.core.config as core_config
from shelfmark.core import audiobook_destinations as destinations
from shelfmark.core.models import DownloadTask


@pytest.fixture
def destination_config(monkeypatch, tmp_path):
    rows = [
        {"id": "fiction", "name": "Fiction", "path": str(tmp_path / "fiction")},
        {"id": "language", "name": "Languages", "path": str(tmp_path / "languages")},
    ]
    original_get = core_config.config.get
    values = {
        "AUDIOBOOK_DESTINATIONS": rows,
        "DESTINATION_AUDIOBOOK": str(tmp_path / "default"),
        "FILE_ORGANIZATION_AUDIOBOOK": "none",
        "USE_HARDLINKS": False,
    }
    monkeypatch.setattr(
        core_config.config,
        "get",
        lambda key, default=None, **kwargs: values.get(key, original_get(key, default, **kwargs)),
    )
    return rows


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        "[]",
        [None],
        [{}],
        [{"id": "../escape", "name": "Escape", "path": "/library"}],
        [{"id": "valid", "name": "", "path": "/library"}],
        [{"id": "valid", "name": "Relative", "path": "library"}],
        [{"id": "valid", "name": "Null", "path": "/library\0"}],
        [
            {"id": "same", "name": "One", "path": "/one"},
            {"id": "same", "name": "Two", "path": "/two"},
        ],
    ],
)
def test_rejects_invalid_admin_configuration(value):
    with pytest.raises(destinations.AudiobookDestinationError):
        destinations.validate_audiobook_destinations(value)


def test_settings_validate_and_normalize_before_save(monkeypatch):
    from shelfmark.config.settings import _on_save_downloads

    monkeypatch.setattr("shelfmark.config.settings.load_config_file", lambda _tab: {})
    result = _on_save_downloads(
        {
            "AUDIOBOOK_DESTINATIONS": [
                {"id": " fiction ", "name": " Fiction ", "path": " /library/fiction "}
            ]
        }
    )
    assert result["error"] is False
    assert result["values"]["AUDIOBOOK_DESTINATIONS"] == [
        {"id": "fiction", "name": "Fiction", "path": "/library/fiction"}
    ]
    assert _on_save_downloads({"AUDIOBOOK_DESTINATIONS": [{}]})["error"] is True


def test_public_destinations_do_not_expose_paths(destination_config):
    assert destinations.public_audiobook_destinations() == [
        {"id": "fiction", "name": "Fiction"},
        {"id": "language", "name": "Languages"},
    ]


def test_public_destinations_fallback_to_empty_when_saved_config_is_invalid(monkeypatch):
    original_get = core_config.config.get
    monkeypatch.setattr(
        core_config.config,
        "get",
        lambda key, default=None, **kwargs: (
            [{"id": "bad id", "name": "Broken", "path": "relative"}]
            if key == "AUDIOBOOK_DESTINATIONS"
            else original_get(key, default, **kwargs)
        ),
    )
    assert destinations.public_audiobook_destinations() == []


@pytest.mark.parametrize(
    "selection,content_type",
    [
        ("missing", "audiobook"),
        ("/tmp/escape", "audiobook"),
        ({"path": "/tmp/escape"}, "audiobook"),
        (False, "audiobook"),
        ("fiction", "ebook"),
    ],
)
def test_rejects_invalid_selection(destination_config, selection, content_type):
    with pytest.raises(destinations.AudiobookDestinationError):
        destinations.resolve_audiobook_destination(selection, content_type)


def test_queue_and_retry_preserve_library_id(monkeypatch, destination_config):
    from shelfmark.download import orchestrator
    from shelfmark.download.postprocess.destination import get_final_destination

    monkeypatch.setattr(orchestrator, "get_source", lambda _name: Mock(is_available=lambda: True))
    queued = []
    monkeypatch.setattr(orchestrator.book_queue, "add", lambda task: queued.append(task) or True)
    monkeypatch.setattr(orchestrator, "ws_manager", None)
    release = {
        "source": "prowlarr",
        "source_id": "audio-release",
        "title": "An Audiobook",
        "content_type": "audiobook",
        "audiobook_destination_id": "language",
    }
    assert orchestrator.queue_release(release, user_id=7, username="reader") == (True, None)
    restored = orchestrator._restore_task_from_retry_payload(
        orchestrator.serialize_task_for_retry(queued[0])
    )
    assert restored is not None
    assert restored.output_args == {"audiobook_destination_id": "language"}
    assert get_final_destination(restored) == Path(destination_config[1]["path"])
    assert restored.user_id == 7
    success, error = orchestrator.queue_release({**release, "audiobook_destination_id": "missing"})
    assert success is False
    assert "no longer available" in error
    assert len(queued) == 1


def test_default_keeps_existing_user_and_source_routing(monkeypatch):
    from shelfmark.download.postprocess import destination

    task = DownloadTask(
        task_id="default",
        source="test",
        title="Default",
        content_type="audiobook",
        user_id=7,
        username="reader",
    )
    source = Mock(get_destination_override=lambda _task: None)
    monkeypatch.setattr(destination, "get_source", lambda _name: source)
    get_default = Mock(return_value=Path("/existing/user/path"))
    monkeypatch.setattr(destination, "get_destination", get_default)
    assert destination.get_final_destination(task) == Path("/existing/user/path")
    get_default.assert_called_once_with(is_audiobook=True, user_id=7, username="reader")
    source.get_destination_override = lambda _task: Path("/existing/source/path")
    assert destination.get_final_destination(task) == Path("/existing/source/path")


def test_delivery_uses_selected_library_and_missing_library_preserves_source(
    destination_config, tmp_path
):
    from shelfmark.download.outputs.folder import process_folder_output

    source = tmp_path / "download.m4b"
    source.write_bytes(b"audiobook content")
    task = DownloadTask(
        task_id="delivery",
        source="prowlarr",
        title="Example",
        format="m4b",
        content_type="audiobook",
        output_args={"audiobook_destination_id": "fiction"},
    )
    status = Mock()
    result = process_folder_output(source, task, Event(), status, preserve_source_on_failure=True)
    assert result is not None
    delivered = Path(destination_config[0]["path"]) / source.name
    assert delivered.read_bytes() == b"audiobook content"
    assert not (tmp_path / "default").exists()

    source.write_bytes(b"another download")
    destination_config.clear()
    assert (
        process_folder_output(source, task, Event(), status, preserve_source_on_failure=True)
        is None
    )
    assert source.read_bytes() == b"another download"
    assert status.call_args.args[0] == "error"
    assert "no longer available" in status.call_args.args[1]


def _write_pre_delivery_script(
    script_path: Path,
    calls_path: Path,
    *,
    extra_library: Path,
    default_library: Path,
    before_delivery: str = "pass",
) -> None:
    script_path.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "raw = sys.stdin.read()\n"
        "payload = json.loads(raw) if raw.strip() else None\n"
        "def list_files(root):\n"
        "    if not os.path.isdir(root):\n"
        "        return []\n"
        "    return sorted(f for _, _, files in os.walk(root) for f in files)\n"
        "call = {\n"
        "    'arg': sys.argv[1],\n"
        "    'cwd': os.getcwd(),\n"
        "    'payload': payload,\n"
        f"    'extra_delivered': list_files({str(extra_library)!r}),\n"
        f"    'default_delivered': list_files({str(default_library)!r}),\n"
        "}\n"
        f"with open({str(calls_path)!r}, 'a') as log:\n"
        "    log.write(json.dumps(call) + '\\n')\n"
        "if payload and payload['phase'] == 'pre_transfer':\n"
        f"    {before_delivery}\n"
    )
    script_path.chmod(0o755)


def _read_script_calls(calls_path: Path) -> list[dict]:
    if not calls_path.exists():
        return []
    return [json.loads(line) for line in calls_path.read_text().splitlines()]


def test_pre_delivery_script_allows_and_delivers_to_selected_library(monkeypatch, tmp_path):
    from shelfmark.download.outputs.folder import process_folder_output

    staging = tmp_path / "staging"
    staging.mkdir()
    default_library = tmp_path / "default"
    extra_library = tmp_path / "fiction"
    script_path = tmp_path / "check.py"
    calls_path = tmp_path / "calls.jsonl"
    _write_pre_delivery_script(
        script_path,
        calls_path,
        extra_library=extra_library,
        default_library=default_library,
    )

    values: dict[str, object] = {
        "AUDIOBOOK_DESTINATIONS": [
            {"id": "fiction", "name": "Fiction", "path": str(extra_library)}
        ],
        "DESTINATION_AUDIOBOOK": str(default_library),
        "FILE_ORGANIZATION_AUDIOBOOK": "none",
        "USE_HARDLINKS": False,
        "SUPPORTED_AUDIOBOOK_FORMATS": ["m4b"],
        "CUSTOM_SCRIPT": str(script_path),
        "CUSTOM_SCRIPT_PRE_DELIVERY": True,
        "CUSTOM_SCRIPT_JSON_PAYLOAD": True,
        "CUSTOM_SCRIPT_PATH_MODE": "relative",
    }
    mock_config = MagicMock()
    mock_config.get = MagicMock(side_effect=lambda key, default=None, **_: values.get(key, default))
    mock_config.CUSTOM_SCRIPT = str(script_path)
    monkeypatch.setattr(core_config, "config", mock_config)
    monkeypatch.setattr("shelfmark.config.env.TMP_DIR", staging)

    source = staging / "book.m4b"
    source.write_bytes(b"audiobook content")
    task = DownloadTask(
        task_id="pre-extra-allow",
        source="prowlarr",
        title="Dune",
        format="m4b",
        content_type="audiobook",
        output_args={"audiobook_destination_id": "fiction"},
    )
    statuses: list[tuple[str, str | None]] = []

    result = process_folder_output(
        source,
        task,
        Event(),
        lambda status, message: statuses.append((status, message)),
        preserve_source_on_failure=True,
    )

    assert result == str(extra_library / "book.m4b")
    assert (extra_library / "book.m4b").read_bytes() == b"audiobook content"
    assert not default_library.exists()
    assert ("resolving", "Running custom script before delivery") in statuses

    before, after = _read_script_calls(calls_path)
    assert before["arg"] == str(source)
    assert before["extra_delivered"] == []
    assert before["default_delivered"] == []
    assert before["payload"]["phase"] == "pre_transfer"
    assert before["payload"]["paths"] == {
        "destination": str(extra_library),
        "target": str(source),
        "source_paths": [str(source)],
    }

    assert after["arg"] == "book.m4b"
    assert after["cwd"] == str(extra_library)
    assert after["extra_delivered"] == ["book.m4b"]
    assert after["default_delivered"] == []
    assert after["payload"]["phase"] == "post_transfer"
    assert after["payload"]["paths"] == {
        "destination": str(extra_library),
        "target": str(extra_library / "book.m4b"),
        "final_paths": [str(extra_library / "book.m4b")],
    }


def test_pre_delivery_script_block_and_retry_keeps_selected_library(monkeypatch, tmp_path):
    import shelfmark.download.orchestrator as orchestrator

    staging = tmp_path / "staging"
    staging.mkdir()
    default_library = tmp_path / "default"
    extra_library = tmp_path / "fiction"
    script_path = tmp_path / "check.py"
    calls_path = tmp_path / "calls.jsonl"
    _write_pre_delivery_script(
        script_path,
        calls_path,
        extra_library=extra_library,
        default_library=default_library,
        before_delivery='sys.exit("wrong narrator")',
    )

    rows = [{"id": "fiction", "name": "Fiction", "path": str(extra_library)}]
    values: dict[str, object] = {
        "AUDIOBOOK_DESTINATIONS": rows,
        "DESTINATION_AUDIOBOOK": str(default_library),
        "FILE_ORGANIZATION_AUDIOBOOK": "none",
        "USE_HARDLINKS": False,
        "SUPPORTED_AUDIOBOOK_FORMATS": ["m4b"],
        "CUSTOM_SCRIPT": str(script_path),
        "CUSTOM_SCRIPT_PRE_DELIVERY": True,
        "CUSTOM_SCRIPT_JSON_PAYLOAD": True,
    }
    mock_config = MagicMock()
    mock_config.get = MagicMock(side_effect=lambda key, default=None, **_: values.get(key, default))
    mock_config.CUSTOM_SCRIPT = str(script_path)
    monkeypatch.setattr(core_config, "config", mock_config)
    monkeypatch.setattr("shelfmark.config.env.TMP_DIR", staging)

    source = staging / "book.m4b"
    source.write_bytes(b"audiobook content")
    task = DownloadTask(
        task_id="pre-extra-retry",
        source="prowlarr",
        title="Dune",
        format="m4b",
        content_type="audiobook",
        output_mode="folder",
        output_args={"audiobook_destination_id": "fiction"},
    )
    handler = MagicMock()
    handler.download.return_value = str(source)
    queue = MagicMock()
    queue.get_task.return_value = task
    monkeypatch.setattr(orchestrator, "book_queue", queue)
    monkeypatch.setattr(orchestrator, "get_handler", lambda _source: handler)
    monkeypatch.setattr(orchestrator, "_source_unavailable_message", lambda _source: None)

    assert orchestrator._download_task(task.task_id, Event()) is None
    assert task.last_error_message == "Blocked by custom script: wrong narrator"
    assert task.staged_path == str(source)
    assert source.exists()
    assert not list(extra_library.glob("*"))
    assert not default_library.exists()
    assert len(_read_script_calls(calls_path)) == 1

    # Removing the extra library before retry fails cleanly without running the script or falling back.
    rows.clear()
    task.last_error_message = None
    assert orchestrator._download_task(task.task_id, Event()) is None
    assert task.last_error_message is not None
    assert "no longer available" in task.last_error_message
    assert source.exists()
    assert not default_library.exists()
    assert len(_read_script_calls(calls_path)) == 1

    # Restoring the library and letting the script allow delivers the kept file without re-downloading.
    rows.append({"id": "fiction", "name": "Fiction", "path": str(extra_library)})
    _write_pre_delivery_script(
        script_path,
        calls_path,
        extra_library=extra_library,
        default_library=default_library,
        before_delivery="pass",
    )
    result = orchestrator._download_task(task.task_id, Event())

    assert result == str(extra_library / "book.m4b")
    handler.download.assert_called_once()
    assert (extra_library / "book.m4b").read_bytes() == b"audiobook content"
    assert not default_library.exists()
    runs = _read_script_calls(calls_path)
    assert [run["payload"]["phase"] for run in runs] == [
        "pre_transfer",
        "pre_transfer",
        "post_transfer",
    ]
    assert all(run["payload"]["paths"]["destination"] == str(extra_library) for run in runs)
