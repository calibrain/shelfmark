"""Per-user download client categories (#903).

On a shared instance each user can have their own library, and a remote seedbox client routes
downloads by category alone. A user's own category must reach the client for their downloads,
and everyone else keeps the global one.

The tests drive the AudiobookBay handler, the simplest ``ExternalClientHandler``: the category
is chosen in the shared base handler, and the client is a mock that records what it was sent.
"""

from __future__ import annotations

from threading import Event
from unittest.mock import MagicMock, patch

import pytest

from shelfmark.core.config import config
from shelfmark.core.models import DownloadTask
from shelfmark.release_sources.audiobookbay.handler import AudiobookBayHandler

NOT_YET_PER_USER = pytest.mark.xfail(
    strict=True, reason="#903: download client categories are not per-user yet"
)

GLOBAL_CATEGORIES = {
    "QBITTORRENT_CATEGORY": "books",
    "QBITTORRENT_CATEGORY_AUDIOBOOK": "Shelfmark Audio Books",
}
SAM = 2
SAM_CATEGORIES = {
    "QBITTORRENT_CATEGORY": "sam-books",
    "QBITTORRENT_CATEGORY_AUDIOBOOK": "sam-audiobooks",
}


@pytest.fixture
def per_user_config(monkeypatch):
    """Real config lookups over the global values, with Sam's own saved as user overrides.

    Returns the two dicts. Sam's is read on every lookup, so a test can change his overrides
    through it; the global values are copied into the config cache, so a test changes one there.
    """
    config._ensure_loaded()
    global_values = dict(GLOBAL_CATEGORIES)
    sam_values = dict(SAM_CATEGORIES)
    for key, value in global_values.items():
        monkeypatch.setitem(config._cache, key, value)

    def user_override(user_id, key):
        return sam_values.get(key) if user_id == SAM else None

    monkeypatch.setattr(config, "_get_user_override", user_override)
    return global_values, sam_values


def _send(client_name: str, *, user_id: int | None, content_type: str) -> dict:
    """Download one task through the handler and return what ``add_download`` was given."""
    client = MagicMock()
    client.name = client_name
    client.find_existing.return_value = None
    client.add_download.return_value = "download_id"

    task = DownloadTask(
        task_id="https://audiobookbay.lu/abss/test-book/",
        source="audiobookbay",
        title="Test Book",
        content_type=content_type,
        user_id=user_id,
    )
    with (
        patch(
            "shelfmark.release_sources.audiobookbay.handler.scraper.extract_magnet_link",
            return_value="magnet:?xt=urn:btih:abc123",
        ),
        patch("shelfmark.release_sources.audiobookbay.handler.get_client", return_value=client),
        patch.object(AudiobookBayHandler, "_poll_and_complete", return_value=None),
    ):
        AudiobookBayHandler().download(
            task=task,
            cancel_flag=Event(),
            progress_callback=lambda _progress: None,
            status_callback=lambda _status, _message=None: None,
        )
    return client.add_download.call_args.kwargs


def _category_used(client_name: str, *, user_id: int | None, content_type: str) -> str | None:
    """The category the client ends up using.

    A client given no category uses its own global book category, read when it was created
    (``category or self._category``), so that is what None means here.
    """
    sent = _send(client_name, user_id=user_id, content_type=content_type)["category"]
    return sent or config.get(f"{client_name.upper()}_CATEGORY")


@NOT_YET_PER_USER
@pytest.mark.usefixtures("per_user_config")
def test_a_users_own_audiobook_category_reaches_qbittorrent():
    assert _category_used("qbittorrent", user_id=SAM, content_type="audiobook") == "sam-audiobooks"


@NOT_YET_PER_USER
@pytest.mark.usefixtures("per_user_config")
def test_a_users_own_book_category_reaches_qbittorrent():
    assert _category_used("qbittorrent", user_id=SAM, content_type="ebook") == "sam-books"


@pytest.mark.usefixtures("per_user_config")
@pytest.mark.parametrize(
    ("content_type", "expected"), [("audiobook", "Shelfmark Audio Books"), ("ebook", "books")]
)
@pytest.mark.parametrize("user_id", [1, None], ids=["user-without-override", "no-user"])
def test_everyone_else_keeps_the_global_qbittorrent_category(user_id, content_type, expected):
    assert _category_used("qbittorrent", user_id=user_id, content_type=content_type) == expected
