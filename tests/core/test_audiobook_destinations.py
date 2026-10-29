"""Destination allowlisting and end-to-end delivery/retry behavior."""

from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from shelfmark.core import audiobook_destinations as destinations
from shelfmark.core.models import DownloadTask


@pytest.fixture
def destination_config(monkeypatch, tmp_path):
    rows = [
        {"id": "fiction", "name": "Fiction", "path": str(tmp_path / "fiction")},
        {"id": "language", "name": "Languages", "path": str(tmp_path / "languages")},
    ]
    original_get = destinations.config.get
    values = {
        "AUDIOBOOK_DESTINATIONS": rows,
        "DESTINATION_AUDIOBOOK": str(tmp_path / "default"),
        "FILE_ORGANIZATION_AUDIOBOOK": "none",
        "USE_HARDLINKS": False,
    }
    monkeypatch.setattr(
        destinations.config,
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
    original_get = destinations.config.get
    monkeypatch.setattr(
        destinations.config,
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
