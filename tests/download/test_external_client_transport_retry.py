"""External client read outages preserve the original download."""

from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import pytest
import requests

import shelfmark.release_sources  # noqa: F401 - register sources before importing the shared handler
from shelfmark.core.models import DownloadTask
from shelfmark.download.clients import DownloadClientUnavailableError, DownloadStatus
from shelfmark.download.clients.base_handler import DownloadRequest, ExternalClientHandler
from shelfmark.download.clients.qbittorrent import QBittorrentClient
from shelfmark.download.clients.sabnzbd import SABnzbdClient


class _Handler(ExternalClientHandler):
    def _resolve_download(self, task, status_callback):
        return DownloadRequest("https://example.test/release", "torrent", "Book", None)


@pytest.fixture
def state():
    handler = _Handler()
    client = Mock()
    client.name = "qbittorrent"
    client.add_download.return_value = "original"
    client.find_existing.return_value = None
    cancel = Mock(spec=Event)
    cancel.wait.return_value = False
    cancel.is_set.return_value = False
    progress = Mock()
    status = Mock()
    task = DownloadTask(task_id="book-test", source="prowlarr", title="Book")
    with (
        patch.object(handler, "_get_client", return_value=client),
        patch.object(handler, "_get_category_for_task", return_value="books"),
        patch.object(handler, "_safe_remove_download") as remove,
        patch.object(handler, "_wait_for_completed_path", return_value=(Path("/book"), None)),
        patch.object(handler, "_handle_completed_file", return_value="/book"),
        patch("shelfmark.download.clients.base_handler.torrent_ledger.record"),
    ):
        yield handler, client, task, cancel, progress, status, remove


def _outage():
    return DownloadClientUnavailableError("Client read timed out")


def _offline():
    return DownloadStatus.error("Client read timed out", transport_unavailable=True)


def _complete():
    return DownloadStatus(100, "complete", None, True, "/book")


def test_wait_for_existing_job_lookup_before_submitting(state):
    handler, client, task, cancel, progress, status, _ = state
    client.find_existing.side_effect = [_outage(), None]
    client.get_status.return_value = _complete()
    assert handler.download(task, cancel, progress, status) == "/book"
    assert client.find_existing.call_count == 2
    client.add_download.assert_called_once()
    cancel.wait.assert_called_once()


def test_resume_existing_job_after_lookup_recovers(state):
    handler, client, task, cancel, progress, status, _ = state
    client.find_existing.side_effect = [_outage(), ("existing", _complete())]
    assert handler.download(task, cancel, progress, status) == "/book"
    client.add_download.assert_not_called()


def test_cancellation_during_lookup_backoff_never_submits(state):
    handler, client, task, cancel, progress, status, _ = state
    client.find_existing.side_effect = _outage()
    cancel.wait.return_value = True
    cancel.is_set.side_effect = [False, False, True]
    assert handler.download(task, cancel, progress, status) is None
    client.find_existing.assert_called_once()
    client.add_download.assert_not_called()


def test_lookup_outage_exhaustion_never_submits(state):
    handler, client, task, cancel, progress, status, _ = state
    client.find_existing.side_effect = _outage()
    assert handler.download(task, cancel, progress, status) is None
    assert client.find_existing.call_count == 5
    client.add_download.assert_not_called()
    assert status.call_args.args[0] == "error"


@pytest.mark.parametrize("protocol", ["torrent", "usenet"])
def test_polling_recovers_using_the_same_job(state, protocol):
    handler, client, task, cancel, progress, status, remove = state
    client.get_status.side_effect = [_offline(), _complete()]
    assert (
        handler._poll_and_complete(client, "original", protocol, task, cancel, progress, status)
        == "/book"
    )
    assert [call.args for call in client.get_status.call_args_list] == [("original",)] * 2
    assert [call.args for call in progress.call_args_list] == [(100,)]
    client.add_download.assert_not_called()
    remove.assert_not_called()


def test_polling_outage_exhaustion_keeps_existing_job(state):
    handler, client, task, cancel, progress, status, remove = state
    client.get_status.return_value = _offline()
    assert (
        handler._poll_and_complete(client, "original", "torrent", task, cancel, progress, status)
        is None
    )
    assert client.get_status.call_count == 5
    assert status.call_args.args[0] == "error"
    progress.assert_not_called()
    client.add_download.assert_not_called()
    remove.assert_not_called()


def test_flapping_client_without_progress_does_not_renew_retry_budget(state):
    handler, client, task, cancel, progress, status, remove = state
    stalled = DownloadStatus(10, "downloading", None, False, None)
    client.get_status.side_effect = [stalled] + [_offline(), stalled] * 4 + [_offline()]
    assert (
        handler._poll_and_complete(client, "original", "torrent", task, cancel, progress, status)
        is None
    )
    assert client.get_status.call_count == 10
    assert status.call_args.args[0] == "error"
    remove.assert_not_called()


def test_real_progress_renews_the_polling_retry_budget(state):
    handler, client, task, cancel, progress, status, remove = state
    progressed = DownloadStatus(10, "downloading", None, False, None)
    client.get_status.side_effect = (
        [_offline()] * 4 + [progressed] + [_offline()] * 4 + [_complete()]
    )
    assert (
        handler._poll_and_complete(client, "original", "torrent", task, cancel, progress, status)
        == "/book"
    )
    assert client.get_status.call_count == 10
    remove.assert_not_called()


@pytest.mark.parametrize("message", ["Authentication failed", "News server connection refused"])
def test_permanent_job_errors_do_not_retry(state, message):
    handler, client, task, cancel, progress, status, _ = state
    client.get_status.return_value = DownloadStatus.error(message)
    assert (
        handler._poll_and_complete(client, "original", "torrent", task, cancel, progress, status)
        is None
    )
    client.get_status.assert_called_once()
    cancel.wait.assert_not_called()


def test_failed_submission_is_not_replayed(state):
    handler, client, task, cancel, progress, status, _ = state
    client.add_download.side_effect = TimeoutError("Response lost after submitting the job")
    assert handler.download(task, cancel, progress, status) is None
    client.add_download.assert_called_once()


@pytest.fixture
def qbit():
    client = QBittorrentClient.__new__(QBittorrentClient)
    client._base_url = "https://qbittorrent.example.test"
    client._api_key = "test-key"
    client._primary_hashes = {}
    client._client = Mock()
    return client


@pytest.mark.parametrize("status_code", [401, 403, 503])
def test_qbittorrent_marks_transport_http_errors_only(qbit, status_code):
    response = requests.Response()
    response.status_code = status_code
    qbit._client._session.get.return_value = response
    status = qbit.get_status("a" * 40)
    assert status.transport_unavailable is (status_code == 503)


def test_qbittorrent_timeout_is_not_reported_as_a_missing_job(qbit):
    qbit._client._session.get.side_effect = requests.exceptions.ReadTimeout()
    magnet = "magnet:?xt=urn:btih:" + "a" * 40
    with pytest.raises(DownloadClientUnavailableError):
        qbit.find_existing(magnet)
    assert qbit.get_status("a" * 40).transport_unavailable


@pytest.mark.parametrize(
    ("failure", "unavailable"),
    [
        (requests.exceptions.ReadTimeout(), True),
        (requests.exceptions.ConnectionError(), True),
        (requests.exceptions.SSLError(), False),
        (RuntimeError("SABnzbd error: invalid API key"), False),
    ],
)
def test_sabnzbd_distinguishes_transport_failures_from_request_errors(failure, unavailable):
    client = SABnzbdClient.__new__(SABnzbdClient)
    client._category = "books"
    with patch.object(client, "_api_call", side_effect=failure):
        assert client.get_status("nzo-id").transport_unavailable is unavailable
        if unavailable:
            with pytest.raises(DownloadClientUnavailableError):
                client.find_existing("https://example.test/book.nzb")
        else:
            assert client.find_existing("https://example.test/book.nzb") is None
