"""Persisted retry provenance and request-linked retry restrictions."""

import json

import pytest

from shelfmark.core.models import DownloadTask
from shelfmark.download import orchestrator


def _payload(**extra):
    """A minimal persisted payload for a request-linked download."""
    payload = {
        "task_id": "slskd:aa",
        "source": "slskd",
        "title": "Book",
        "request_id": 7,
    }
    payload.update(extra)
    return payload


def test_the_flag_still_refuses_a_download_with_nothing_to_restart_from():
    """allow_request_linked lifts the retry-from-requests rule, not the no-source rule."""
    ok, message = orchestrator.retry_persisted_download(
        _payload(can_retry_without_staged_source=False),
        final_status="error",
        allow_request_linked=True,
    )

    assert ok is False
    assert message == "Download cannot be retried"


def test_without_the_flag_a_request_linked_failure_goes_back_to_its_request():
    """Without the flag, a failed request download is retried from the request."""
    ok, message = orchestrator.retry_persisted_download(_payload(), final_status="error")

    assert ok is False
    assert message == "Request-linked downloads must be retried from requests"


def test_retry_json_round_trip_preserves_original_and_staged_paths():
    task = DownloadTask(
        task_id="prowlarr:torrent",
        source="prowlarr",
        title="Book",
        original_download_path="/downloads/torrent/Book.epub",
        staged_path="/staging/retry/Book.epub",
        retry_download_protocol="torrent",
    )
    payload = json.loads(json.dumps(orchestrator.serialize_task_for_retry(task)))
    assert payload["original_download_path"] == "/downloads/torrent/Book.epub"

    restored = orchestrator._restore_task_from_retry_payload(payload)
    assert restored is not None
    assert restored.original_download_path == "/downloads/torrent/Book.epub"
    assert restored.staged_path == "/staging/retry/Book.epub"
    assert restored.retry_download_protocol == "torrent"


def test_retry_restores_explicit_original_path_without_inferring_staging_provenance():
    restored = orchestrator._restore_task_from_retry_payload(
        _payload(
            original_download_path=" /downloads/Book.epub ",
            staged_path="/staging/Book.epub",
        )
    )
    assert restored is not None
    assert restored.original_download_path == "/downloads/Book.epub"


@pytest.mark.parametrize("value", [None, "", "  ", 0, True, [], {}])
def test_retry_invalid_original_path_does_not_infer_source_from_staging(value):
    restored = orchestrator._restore_task_from_retry_payload(
        _payload(original_download_path=value, staged_path="/staging/Book.epub")
    )
    assert restored is not None
    assert restored.original_download_path is None
    assert restored.staged_path == "/staging/Book.epub"


def test_retry_legacy_payload_does_not_infer_source_from_staging():
    restored = orchestrator._restore_task_from_retry_payload(
        _payload(staged_path="/staging/Book.epub")
    )
    assert restored is not None
    assert restored.original_download_path is None
    assert restored.staged_path == "/staging/Book.epub"
