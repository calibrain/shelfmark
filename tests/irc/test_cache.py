from shelfmark.release_sources import Release
from shelfmark.release_sources.irc import cache


def test_cache_results_round_trip_by_query_identity(monkeypatch):
    """The whole answer (all content types) is cached under one query identity."""
    state = {"entries": {}, "version": 1}

    monkeypatch.setattr(cache, "_load_cache", lambda: state)
    monkeypatch.setattr(cache, "_save_cache", lambda _cache: None)

    ebook_release = Release(
        source="irc", source_id="ebook", title="Shared Title", format="epub", content_type="ebook"
    )
    audiobook_release = Release(
        source="irc",
        source_id="audio",
        title="Shared Title",
        format="mp3",
        content_type="audiobook",
    )

    key = "irc.example.net:ebooks:words of radiance"
    cache.cache_results(key, "words of radiance", [ebook_release, audiobook_release])

    cached = cache.get_cached_results(key, ttl_seconds=60)
    assert {release.source_id for release in cached["releases"]} == {"ebook", "audio"}

    # A different query identity is isolated.
    assert cache.get_cached_results("irc.example.net:ebooks:other query", ttl_seconds=60) is None


def test_an_entry_with_its_own_short_ttl_expires_before_the_setting(monkeypatch):
    """An unanswered search is cached briefly, without changing how long real answers last."""
    state = {"entries": {}, "version": 1}
    monkeypatch.setattr(cache, "_load_cache", lambda: state)
    monkeypatch.setattr(cache, "_save_cache", lambda _cache: None)

    cache.cache_results("k:unanswered", "unanswered", [], ttl_seconds=60)
    cache.cache_results("k:answered", "answered", [])
    for entry in state["entries"].values():
        entry["cached_at"] -= 120  # two minutes old

    month = 30 * 24 * 60 * 60
    assert cache.get_cached_results("k:unanswered", ttl_seconds=month) is None
    assert cache.get_cached_results("k:answered", ttl_seconds=month) is not None
    # "Forever" keeps real answers, not unanswered searches.
    assert cache.get_cached_results("k:unanswered", ttl_seconds=0) is None
    assert cache.get_cached_results("k:answered", ttl_seconds=0) is not None
    # The setting still wins when it is the shorter of the two.
    assert cache.get_cached_results("k:answered", ttl_seconds=60) is None


def test_cleanup_and_stats_honour_an_entry_ttl(monkeypatch):
    state = {"entries": {}, "version": 1}
    monkeypatch.setattr(cache, "_load_cache", lambda: state)
    monkeypatch.setattr(cache, "_save_cache", lambda _cache: None)
    monkeypatch.setattr("shelfmark.core.config.config.get", lambda _key, default=None: default)

    cache.cache_results("k:unanswered", "unanswered", [], ttl_seconds=60)
    cache.cache_results("k:answered", "answered", [])
    for entry in state["entries"].values():
        entry["cached_at"] -= 120

    assert cache.get_cache_stats()["expired_entries"] == 1
    assert cache.cleanup_expired() == 1
    assert set(state["entries"]) == {"k:answered"}
