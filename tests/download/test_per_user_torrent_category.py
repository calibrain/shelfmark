"""Per-user download client categories, labels and tags (#903).

On a shared instance each user can have their own library, and a remote seedbox client routes
downloads by category, label or tag alone. A user's own must reach the client for their
downloads, and everyone else keeps the global one.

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
from shelfmark.release_sources.prowlarr.handler import ProwlarrHandler
from tests.core.fakes import capture_log

GLOBAL_CATEGORIES = {
    "QBITTORRENT_CATEGORY": "books",
    "QBITTORRENT_CATEGORY_AUDIOBOOK": "Shelfmark Audio Books",
    "QBITTORRENT_TAG": ["shelfmark"],
    "RTORRENT_LABEL": "cwabd",
    "RTORRENT_AUDIOBOOK_LABEL": "audiobooks",
}
OTHER_CLIENTS = ["transmission", "deluge", "nzbget", "sabnzbd"]
for _name in OTHER_CLIENTS:
    GLOBAL_CATEGORIES[f"{_name.upper()}_CATEGORY"] = f"{_name}-books"
    GLOBAL_CATEGORIES[f"{_name.upper()}_CATEGORY_AUDIOBOOK"] = f"{_name}-audiobooks"
SAM = 2
SAM_CATEGORIES = {
    "QBITTORRENT_CATEGORY": "sam-books",
    "QBITTORRENT_CATEGORY_AUDIOBOOK": "sam-audiobooks",
    "QBITTORRENT_TAG": ["sam"],
    "RTORRENT_LABEL": "sam-books",
    "RTORRENT_AUDIOBOOK_LABEL": "sam-audiobooks",
}
for _name in OTHER_CLIENTS:
    SAM_CATEGORIES[f"{_name.upper()}_CATEGORY"] = f"sam-{_name}-books"
    SAM_CATEGORIES[f"{_name.upper()}_CATEGORY_AUDIOBOOK"] = f"sam-{_name}-audiobooks"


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

    monkeypatch.setattr(
        config, "_get_user_settings", lambda user_id: sam_values if user_id == SAM else {}
    )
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


def _client_default(client_name: str, content_type: str) -> str | None:
    """What a client given no category falls back to: its own global value, read at creation.

    Most clients use their book category (``category or self._category``). rTorrent has no
    category, only a label, and picks its audiobook label for audiobooks when one is set.
    """
    if client_name == "rtorrent":
        audiobook_label = config.get("RTORRENT_AUDIOBOOK_LABEL")
        if content_type == "audiobook" and audiobook_label:
            return audiobook_label
        return config.get("RTORRENT_LABEL")
    return config.get(f"{client_name.upper()}_CATEGORY")


def _category_used(client_name: str, *, user_id: int | None, content_type: str) -> str | None:
    """The category (rTorrent: label) the client ends up using."""
    sent = _send(client_name, user_id=user_id, content_type=content_type)["category"]
    return sent or _client_default(client_name, content_type)


def _qbittorrent_tags_used(*, user_id: int | None) -> list[str]:
    """The tags qBittorrent ends up using: those sent, else its own global tags."""
    sent = _send("qbittorrent", user_id=user_id, content_type="ebook")
    return sent["tags"] if "tags" in sent else config.get("QBITTORRENT_TAG")


@pytest.mark.usefixtures("per_user_config")
def test_a_users_own_audiobook_category_reaches_qbittorrent():
    assert _category_used("qbittorrent", user_id=SAM, content_type="audiobook") == "sam-audiobooks"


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


@pytest.mark.usefixtures("per_user_config")
def test_a_users_own_qbittorrent_tags_reach_the_client():
    assert _qbittorrent_tags_used(user_id=SAM) == ["sam"]


@pytest.mark.usefixtures("per_user_config")
@pytest.mark.parametrize("user_id", [1, None], ids=["user-without-override", "no-user"])
def test_everyone_else_keeps_the_global_qbittorrent_tags(user_id):
    assert _qbittorrent_tags_used(user_id=user_id) == ["shelfmark"]


@pytest.mark.usefixtures("per_user_config")
@pytest.mark.parametrize(
    ("content_type", "expected"), [("audiobook", "sam-audiobooks"), ("ebook", "sam-books")]
)
def test_a_users_own_rtorrent_label_reaches_the_client(content_type, expected):
    assert _category_used("rtorrent", user_id=SAM, content_type=content_type) == expected


@pytest.mark.usefixtures("per_user_config")
@pytest.mark.parametrize(
    ("content_type", "expected"), [("audiobook", "audiobooks"), ("ebook", "cwabd")]
)
@pytest.mark.parametrize("user_id", [1, None], ids=["user-without-override", "no-user"])
def test_everyone_else_keeps_the_global_rtorrent_label(user_id, content_type, expected):
    assert _category_used("rtorrent", user_id=user_id, content_type=content_type) == expected


@pytest.mark.usefixtures("per_user_config")
@pytest.mark.parametrize("content_type", ["audiobook", "ebook"])
@pytest.mark.parametrize("client_name", OTHER_CLIENTS)
def test_a_users_own_category_reaches_the_other_clients(client_name, content_type):
    kind = "audiobooks" if content_type == "audiobook" else "books"
    assert _category_used(client_name, user_id=SAM, content_type=content_type) == (
        f"sam-{client_name}-{kind}"
    )


@pytest.mark.usefixtures("per_user_config")
@pytest.mark.parametrize("content_type", ["audiobook", "ebook"])
@pytest.mark.parametrize("user_id", [1, None], ids=["user-without-override", "no-user"])
@pytest.mark.parametrize("client_name", OTHER_CLIENTS)
def test_everyone_else_keeps_the_other_clients_global_category(client_name, user_id, content_type):
    kind = "audiobooks" if content_type == "audiobook" else "books"
    assert _category_used(client_name, user_id=user_id, content_type=content_type) == (
        f"{client_name}-{kind}"
    )


ALL_CLIENTS = ["qbittorrent", *OTHER_CLIENTS, "rtorrent"]


def _book_and_audiobook_keys(client_name: str) -> tuple[str, str]:
    if client_name == "rtorrent":
        return "RTORRENT_LABEL", "RTORRENT_AUDIOBOOK_LABEL"
    prefix = client_name.upper()
    return f"{prefix}_CATEGORY", f"{prefix}_CATEGORY_AUDIOBOOK"


@pytest.fixture
def no_audiobook_category(monkeypatch, per_user_config, client_name):
    """No audiobook category for this client, globally or for Sam: only book ones are set."""
    _, sam_values = per_user_config
    _, audiobook_key = _book_and_audiobook_keys(client_name)
    monkeypatch.setitem(config._cache, audiobook_key, "")
    sam_values.pop(audiobook_key)


@pytest.mark.usefixtures("no_audiobook_category")
@pytest.mark.parametrize(
    "client_name",
    ALL_CLIENTS,
)
def test_with_no_audiobook_category_a_users_audiobook_uses_their_own_book_category(client_name):
    book_key, _ = _book_and_audiobook_keys(client_name)
    assert (
        _category_used(client_name, user_id=SAM, content_type="audiobook")
        == (SAM_CATEGORIES[book_key])
    )


@pytest.mark.usefixtures("no_audiobook_category")
@pytest.mark.parametrize("user_id", [1, None], ids=["user-without-override", "no-user"])
@pytest.mark.parametrize("client_name", ALL_CLIENTS)
def test_with_no_audiobook_category_everyone_elses_audiobook_uses_the_global_book_category(
    client_name, user_id
):
    book_key, _ = _book_and_audiobook_keys(client_name)
    assert (
        _category_used(client_name, user_id=user_id, content_type="audiobook")
        == (GLOBAL_CATEGORIES[book_key])
    )


@pytest.mark.parametrize("client_name", ALL_CLIENTS)
def test_a_user_with_only_an_audiobook_override_keeps_the_global_book_category(
    per_user_config, client_name
):
    _, sam_values = per_user_config
    book_key, _ = _book_and_audiobook_keys(client_name)
    sam_values.pop(book_key)
    assert (
        _category_used(client_name, user_id=SAM, content_type="ebook")
        == (GLOBAL_CATEGORIES[book_key])
    )


@pytest.fixture
def saved_overrides(monkeypatch, tmp_path):
    """The real per-user store: a user DB on disk, read through config's own lookup.

    Returns a function that saves a user's own settings, as the users API does.
    """
    from shelfmark.core.user_db import UserDB

    config._ensure_loaded()
    for key, value in GLOBAL_CATEGORIES.items():
        monkeypatch.setitem(config._cache, key, value)
    user_db = UserDB(str(tmp_path / "users.db"))
    user_db.initialize()
    monkeypatch.setattr(config, "_user_db", user_db)
    monkeypatch.setattr(config, "_user_settings_cache", {})

    def save(settings: dict) -> int:
        user = user_db.create_user(username="sam", role="user")
        user_db.set_user_settings(user["id"], settings)
        return user["id"]

    return save


def test_an_override_saved_in_the_user_db_reaches_the_client(saved_overrides):
    sam = saved_overrides({"QBITTORRENT_CATEGORY_AUDIOBOOK": "sam-audiobooks"})
    assert _category_used("qbittorrent", user_id=sam, content_type="audiobook") == (
        "sam-audiobooks"
    )


def test_a_category_set_in_the_environment_beats_a_users_override(saved_overrides, monkeypatch):
    sam = saved_overrides({"QBITTORRENT_CATEGORY_AUDIOBOOK": "sam-audiobooks"})
    monkeypatch.setenv("QBITTORRENT_CATEGORY_AUDIOBOOK", "env-audiobooks")
    monkeypatch.setitem(config._cache, "QBITTORRENT_CATEGORY_AUDIOBOOK", "env-audiobooks")
    assert _category_used("qbittorrent", user_id=sam, content_type="audiobook") == (
        "env-audiobooks"
    )


def test_a_user_who_saves_no_tags_is_sent_an_empty_list(saved_overrides):
    sam = saved_overrides({"QBITTORRENT_TAG": []})
    assert _send("qbittorrent", user_id=sam, content_type="ebook")["tags"] == []


@pytest.mark.parametrize("client_name", ALL_CLIENTS)
def test_a_users_own_book_category_beats_the_global_audiobook_category(
    per_user_config, client_name
):
    """Sam set only his book category: his audiobooks go there, not to the shared audiobook one."""
    _, sam_values = per_user_config
    book_key, audiobook_key = _book_and_audiobook_keys(client_name)
    sam_values.pop(audiobook_key)
    assert (
        _category_used(client_name, user_id=SAM, content_type="audiobook")
        == (SAM_CATEGORIES[book_key])
    )


def test_a_reused_download_keeps_its_category_and_tags_and_the_log_says_so(
    per_user_config, monkeypatch
):
    """A torrent the client already has is joined as it is: Sam's category is not applied to it."""
    from shelfmark.download.clients import base_handler

    logged = capture_log(monkeypatch, base_handler.logger, "info")
    client = MagicMock()
    client.name = "qbittorrent"
    client.find_existing.return_value = ("existing_id", MagicMock(complete=False))
    task = DownloadTask(
        task_id="https://audiobookbay.lu/abss/test-book/",
        source="audiobookbay",
        title="Test Book",
        content_type="audiobook",
        user_id=SAM,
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
    client.add_download.assert_not_called()
    client.set_category.assert_not_called()
    assert any("keeps the category and tags it already has" in line for line in logged)


@pytest.mark.parametrize("client_name", ALL_CLIENTS)
def test_a_blank_audiobook_override_is_unset(per_user_config, client_name):
    """Sam saved a blank audiobook category and has no book one: the global audiobook one is used."""
    global_values, sam_values = per_user_config
    book_key, audiobook_key = _book_and_audiobook_keys(client_name)
    sam_values[audiobook_key] = "   "
    sam_values.pop(book_key)
    assert (
        _category_used(client_name, user_id=SAM, content_type="audiobook")
        == (global_values[audiobook_key])
    )


@pytest.mark.parametrize("client_name", ALL_CLIENTS)
def test_a_blank_book_override_is_unset(per_user_config, client_name):
    """Sam saved a blank book category: his ebooks go to the global one, not to no category."""
    global_values, sam_values = per_user_config
    book_key, _ = _book_and_audiobook_keys(client_name)
    sam_values[book_key] = "   "
    # What the handler sends, not the client's own default, which would hide a missing category.
    sent = _send(client_name, user_id=SAM, content_type="ebook")
    assert sent["category"] == global_values[book_key]


@pytest.mark.parametrize(
    ("before", "after", "allowed"),
    [
        pytest.param(
            {},
            {"QBITTORRENT_CATEGORY": "sam-books"},
            {"Shelfmark Audio Books", "sam-books"},
            id="adds-a-book-category",
        ),
        pytest.param(
            {"QBITTORRENT_CATEGORY": "sam-books"},
            {"QBITTORRENT_CATEGORY_AUDIOBOOK": "sam-audiobooks"},
            {"sam-books", "sam-audiobooks"},
            id="moves-from-book-to-audiobook",
        ),
    ],
)
def test_a_save_mid_lookup_gives_the_old_or_the_new_category(
    per_user_config, monkeypatch, before, after, allowed
):
    """Sam's settings change between two reads while his audiobook's category is being picked.

    Whichever read the change lands after, the answer is what the old settings or the new ones
    give, never a mix of the two. The reads are stubbed: this checks the lookup, not saving or
    the settings cache.
    """
    for reads_before_the_save in range(1, 7):
        reads = {"count": 0}

        def user_settings(_user_id, reads=reads, limit=reads_before_the_save):
            reads["count"] += 1
            return before if reads["count"] <= limit else after

        monkeypatch.setattr(config, "_get_user_settings", user_settings)
        used = _category_used("qbittorrent", user_id=SAM, content_type="audiobook")
        assert used in allowed, f"saved after read {reads_before_the_save}"


@pytest.mark.usefixtures("per_user_config")
def test_cancelling_keeps_a_sabnzbd_job_someone_else_put_in_the_users_category(monkeypatch):
    """Sam's task finds the job by category and name and joins it, but never added it."""
    from shelfmark.download.clients.sabnzbd import SABnzbdClient

    monkeypatch.setitem(config._cache, "SABNZBD_URL", "http://sabnzbd:8080")
    monkeypatch.setitem(config._cache, "SABNZBD_API_KEY", "key")
    cancel = Event()
    calls: list[tuple[str, dict]] = []
    job = {
        "nzo_id": "SABnzbd_nzo_external",
        "cat": SAM_CATEGORIES["SABNZBD_CATEGORY"],
        "filename": "Test Book",
        "status": "Downloading",
        "percentage": "40",
    }

    def api_call(_self, mode, params=None):
        calls.append((mode, params or {}))
        return {"queue": {"slots": [job]}} if mode == "queue" else {"history": {"slots": []}}

    monkeypatch.setattr(SABnzbdClient, "_api_call", api_call)
    task = DownloadTask(
        task_id="nzb", source="prowlarr", title="Test Book", content_type="ebook", user_id=SAM
    )
    release = {"protocol": "usenet", "downloadUrl": "https://indexer.example/Test%20Book.nzb"}
    with (
        patch("shelfmark.release_sources.prowlarr.handler.get_release", return_value=release),
        patch(
            "shelfmark.release_sources.prowlarr.handler.get_client", return_value=SABnzbdClient()
        ),
    ):
        ProwlarrHandler().download(
            task=task,
            cancel_flag=cancel,
            # Sam cancels once his task is following the job.
            progress_callback=lambda _progress: cancel.set(),
            status_callback=lambda _status, _message=None: None,
        )

    assert cancel.is_set()
    assert task.reattached
    assert [params for _mode, params in calls if params.get("name") == "delete"] == []
