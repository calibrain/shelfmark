"""Tests for targeted image cache safety and fetch fallbacks."""

import pytest
import requests

from shelfmark.core.image_cache import ImageCacheService, raster_content_type
from shelfmark.download.network import get_public_session as _shared_session


def test_fetch_and_cache_rejects_backslash_authority_bypass_before_request(
    tmp_path, monkeypatch
) -> None:
    cache = ImageCacheService(tmp_path)
    calls = []

    def fake_get(url, **_kwargs):
        calls.append(url)
        raise AssertionError("unsafe URL should not be requested")

    monkeypatch.setattr(_shared_session(), "get", fake_get)

    assert cache.fetch_and_cache("cover-ssrf", "http://127.0.0.1:6666\\@1.1.1.1") is None
    assert calls == []
    assert "cover-ssrf" not in cache._index


def test_is_safe_url_rejects_encoded_separator_in_authority() -> None:
    assert ImageCacheService._is_safe_url("http://127.0.0.1:6666%5c@1.1.1.1") is False
    assert ImageCacheService._is_safe_url("http://127.0.0.1:6666%2f@1.1.1.1") is False


def test_is_safe_url_rejects_invalid_ipv6_url() -> None:
    assert ImageCacheService._is_safe_url("http://[") is False


def test_fetch_and_cache_blocks_unsafe_redirect(tmp_path, monkeypatch) -> None:
    cache = ImageCacheService(tmp_path)

    def fake_getaddrinfo(hostname, *_args, **_kwargs):
        addresses = {
            "example.com": "93.184.216.34",
            "127.0.0.1": "127.0.0.1",
        }
        return [(None, None, None, None, (addresses[hostname], 0))]

    class RedirectResponse:
        is_redirect = True
        headers = {"location": "http://127.0.0.1/cover.jpg"}

        def close(self):
            return None

    calls = []

    def fake_get(url, **_kwargs):
        calls.append(url)
        return RedirectResponse()

    monkeypatch.setattr("shelfmark.download.network.socket.getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(_shared_session(), "get", fake_get)

    assert cache.fetch_and_cache("cover-redirect", "https://example.com/cover.jpg") is None
    assert calls == ["https://example.com/cover.jpg"]
    assert "cover-redirect" not in cache._index


def test_fetch_and_cache_returns_none_on_request_exception(tmp_path, monkeypatch) -> None:
    cache = ImageCacheService(tmp_path)

    def fake_get(*_args, **_kwargs):
        raise requests.exceptions.TooManyRedirects("too many redirects")

    monkeypatch.setattr(_shared_session(), "get", fake_get)

    assert cache.fetch_and_cache("cover-1", "https://example.com/cover.jpg") is None
    assert "cover-1" not in cache._index


class _StreamedImage:
    """A final image response that records whether it was closed."""

    is_redirect = False

    def __init__(self, status=200, content_type="image/png", chunks=(b"x",)):
        self.status_code = status
        self.headers = {"content-type": content_type}
        self._chunks = chunks
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError("bad", response=self)

    def iter_content(self, chunk_size=8192):
        yield from self._chunks

    def close(self):
        self.closed = True


@pytest.mark.parametrize(
    "response",
    [
        _StreamedImage(status=404),
        _StreamedImage(content_type="text/html"),
        _StreamedImage(chunks=(b"",)),
        _StreamedImage(chunks=(b"x" * 8192,)),
        _StreamedImage(),
    ],
    ids=["http-error", "not-an-image", "empty-body", "too-large", "cached"],
)
def test_fetch_and_cache_closes_the_final_response_on_every_exit(
    tmp_path, monkeypatch, response
) -> None:
    cache = ImageCacheService(tmp_path)
    monkeypatch.setattr("shelfmark.core.image_cache.MAX_IMAGE_SIZE", 100)
    monkeypatch.setattr(cache, "_prepare_safe_url", lambda url, _trusted=None: url)
    monkeypatch.setattr(_shared_session(), "get", lambda *_a, **_k: response)

    cache.fetch_and_cache("cover-close", "https://example.com/cover.png")

    assert response.closed is True


def test_cover_cache_key_depends_on_the_url_only() -> None:
    from shelfmark.core.image_cache import cover_cache_key

    key = cover_cache_key("https://example.com/cover.jpg")

    assert key == cover_cache_key("  https://example.com/cover.jpg \n")
    assert key != cover_cache_key("https://example.com/other.jpg")
    assert key != cover_cache_key("https://example.com/cover.jpg?size=large")
    assert key.isalnum() and key == key.lower()
    assert "/" not in key and "." not in key


def test_cache_hits_do_not_rewrite_the_index_each_time(tmp_path, monkeypatch) -> None:
    """A hit only moves the last-access time, so the index is flushed on a timer."""
    cache = ImageCacheService(tmp_path)
    assert cache.put("cover-a", b"\xff\xd8\xff" + b"0" * 64, "image/jpeg")
    saves: list[int] = []
    real_save = cache._save_index
    monkeypatch.setattr(cache, "_save_index", lambda: (saves.append(1), real_save())[1])

    before = cache._index["cover-a"]["accessed_at"]
    for _ in range(5):
        assert cache.get("cover-a") is not None

    assert saves == []
    assert cache._index["cover-a"]["accessed_at"] >= before


def test_cache_hit_flushes_the_index_once_the_window_has_passed(tmp_path, monkeypatch) -> None:
    from shelfmark.core import image_cache

    cache = ImageCacheService(tmp_path)
    assert cache.put("cover-a", b"\xff\xd8\xff" + b"0" * 64, "image/jpeg")
    saves: list[int] = []
    real_save = cache._save_index
    monkeypatch.setattr(cache, "_save_index", lambda: (saves.append(1), real_save())[1])

    now = cache._last_saved
    # One second past the window. Exactly on it, (now + 30) - now can come out a hair under 30
    # for the small monotonic values of a freshly booted runner.
    monkeypatch.setattr(
        image_cache.time, "monotonic", lambda: now + image_cache.ACCESS_FLUSH_SECONDS + 1
    )
    assert cache.get("cover-a") is not None
    assert saves == [1]

    # The flush restarts the window.
    assert cache.get("cover-a") is not None
    assert saves == [1]


def test_a_failed_fetch_is_remembered_until_it_expires(tmp_path, monkeypatch):
    cache = ImageCacheService(tmp_path)
    assert not cache.has_failed("key")

    cache.put_negative("key")
    assert cache.has_failed("key")

    monkeypatch.setattr(ImageCacheService, "_is_negative_expired", lambda _self, _entry: True)
    assert not cache.has_failed("key")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", None),
    ],
)
def test_riff_data_is_an_image_only_when_it_is_webp(data, expected):
    assert raster_content_type(data) == expected


def _make_image_bytes(width=800, height=1200, fmt="PNG") -> bytes:
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (width, height), (120, 40, 200)).save(buffer, format=fmt)
    return buffer.getvalue()


def test_normalize_cover_variant_width_allows_only_known_sizes() -> None:
    from shelfmark.core.image_cache import normalize_cover_variant_width

    assert normalize_cover_variant_width("160") == 160
    assert normalize_cover_variant_width(" 240 ") == 240
    assert normalize_cover_variant_width("full") is None
    assert normalize_cover_variant_width("999") is None
    assert normalize_cover_variant_width("abc") is None
    assert normalize_cover_variant_width(None) is None


def test_cover_variant_resizes_the_url_variant_separately_from_original(
    tmp_path, monkeypatch
) -> None:
    from io import BytesIO

    from PIL import Image

    from shelfmark.core.image_cache import cover_cache_key, cover_variant_cache_key

    cache = ImageCacheService(tmp_path)
    url = "https://example.com/cover.png"
    original = _make_image_bytes(800, 1200)
    assert cache.put(cover_cache_key(url), original, "image/png")

    result = cache.get_or_create_variant(url, 160)

    assert result is not None
    data, content_type = result
    assert content_type == "image/webp"
    with Image.open(BytesIO(data)) as resized:
        assert resized.width == 160
        assert resized.height == 240
    assert cover_variant_cache_key(url, 160) in cache._index
    assert cover_cache_key(url) in cache._index
    # A second lookup reuses the cached variant without resizing again.
    import shelfmark.core.image_cache as image_cache

    monkeypatch.setattr(
        image_cache,
        "resize_cover_variant",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("unexpected resize")),
    )
    assert cache.get_or_create_variant(url, 160) == result


def test_cover_variant_reuses_cached_original_without_fetching(tmp_path, monkeypatch) -> None:
    from shelfmark.core.image_cache import cover_cache_key

    cache = ImageCacheService(tmp_path)
    url = "https://example.com/cover.png"
    assert cache.put(cover_cache_key(url), _make_image_bytes(), "image/png")

    def fail_fetch(*_args, **_kwargs):
        raise AssertionError("cached original should not be fetched again")

    monkeypatch.setattr(cache, "fetch_and_cache", fail_fetch)
    assert cache.get_or_create_variant(url, 96) is not None


def test_cover_variant_falls_back_to_original_for_corrupt_image(tmp_path) -> None:
    from shelfmark.core.image_cache import cover_cache_key

    cache = ImageCacheService(tmp_path)
    url = "https://example.com/broken.jpg"
    original = b"\xff\xd8\xffnot-a-real-jpeg"
    assert cache.put(cover_cache_key(url), original, "image/jpeg")

    result = cache.get_or_create_variant(url, 160)

    assert result == (original, "image/jpeg")


def test_cover_variant_returns_original_when_image_is_smaller_than_requested(tmp_path) -> None:
    from shelfmark.core.image_cache import cover_cache_key

    cache = ImageCacheService(tmp_path)
    url = "https://example.com/small.png"
    original = _make_image_bytes(100, 150)
    assert cache.put(cover_cache_key(url), original, "image/png")

    result = cache.get_or_create_variant(url, 320)

    assert result == (original, "image/png")


def test_cover_variant_negative_caches_corrupt_resize(tmp_path) -> None:
    from shelfmark.core.image_cache import cover_cache_key, cover_variant_cache_key

    cache = ImageCacheService(tmp_path)
    url = "https://example.com/broken2.jpg"
    original = b"\xff\xd8\xffstill-not-a-jpeg"
    assert cache.put(cover_cache_key(url), original, "image/jpeg")

    assert cache.get_or_create_variant(url, 160) == (original, "image/jpeg")
    assert cache.has_failed(cover_variant_cache_key(url, 160))


def test_cover_variant_rejects_oversized_pixel_dimensions(tmp_path, monkeypatch) -> None:
    from shelfmark.core import image_cache
    from shelfmark.core.image_cache import cover_cache_key, cover_variant_cache_key

    monkeypatch.setattr(image_cache, "MAX_COVER_PIXELS", 100)
    cache = ImageCacheService(tmp_path)
    url = "https://example.com/huge.png"
    original = _make_image_bytes(100, 150)
    assert cache.put(cover_cache_key(url), original, "image/png")

    assert cache.get_or_create_variant(url, 96) == (original, "image/png")
    assert cache.has_failed(cover_variant_cache_key(url, 96))


def test_cover_variant_preserves_palette_transparency(tmp_path) -> None:
    from io import BytesIO

    from PIL import Image

    from shelfmark.core.image_cache import cover_cache_key

    cache = ImageCacheService(tmp_path)
    url = "https://example.com/transparent.png"
    buffer = BytesIO()
    image = Image.new("P", (800, 1200), 0)
    image.putpalette([255, 0, 0, 0, 255, 0] + [0, 0, 0] * 254)
    image.info["transparency"] = 0
    image.save(buffer, format="PNG", transparency=0)
    original = buffer.getvalue()
    assert cache.put(cover_cache_key(url), original, "image/png")

    result = cache.get_or_create_variant(url, 160)

    assert result is not None
    data, content_type = result
    assert content_type == "image/webp"
    with Image.open(BytesIO(data)) as resized:
        assert resized.mode == "RGBA"
        assert resized.getpixel((0, 0))[3] == 0


def _insert_png_chunk_before_iend(data: bytes, chunk_type: bytes, payload: bytes) -> bytes:
    import struct
    import zlib

    iend = data.rindex(b"IEND") - 4
    chunk = (
        struct.pack(">I", len(payload))
        + chunk_type
        + payload
        + struct.pack(">I", zlib.crc32(chunk_type + payload) & 0xFFFFFFFF)
    )
    return data[:iend] + chunk + data[iend:]


def test_cover_variant_falls_back_on_malformed_png_icc_chunks(tmp_path) -> None:
    from shelfmark.core.image_cache import cover_cache_key

    cache = ImageCacheService(tmp_path)
    for payload, name in ((b"", "empty"), (b"\x01", "compression")):
        url = f"https://example.com/malformed-{name}.png"
        original = _insert_png_chunk_before_iend(_make_image_bytes(), b"iCCP", payload)
        assert cache.put(cover_cache_key(url), original, "image/png")
        assert cache.get_or_create_variant(url, 160) == (original, "image/png")


def test_cover_etag_uses_file_metadata_and_changes_with_content(tmp_path) -> None:
    from shelfmark.core.image_cache import cover_cache_key, cover_etag

    cache = ImageCacheService(tmp_path)
    key = cover_cache_key("https://example.com/etag.jpg")
    first_data = b"\xff\xd8\xff" + b"a" * 64
    second_data = b"\xff\xd8\xff" + b"b" * 64

    assert cache.put(key, first_data, "image/jpeg")
    first_etag = cover_etag(cache, key, first_data)
    assert first_etag == cover_etag(cache, key, first_data)

    assert cache.put(key, second_data, "image/jpeg")
    assert cover_etag(cache, key, second_data) != first_etag

    image_path = cache._get_image_path(key, "jpg")
    image_path.unlink()
    assert cover_etag(cache, key, second_data) != first_etag

    cache._index[key].pop("digest")
    assert cover_etag(cache, key, second_data) == cover_etag(cache, key, second_data)
    assert "digest" in cache._index[key]

    other_data = b"\xff\xd8\xff" + b"c" * 64
    assert cover_etag(cache, key, other_data, trust_stored=False) != cover_etag(
        cache, key, second_data
    )


def test_stats_treats_non_cover_cache_entries_as_other(tmp_path) -> None:
    cache = ImageCacheService(tmp_path)
    assert cache.put("avatar-" + "a" * 32, b"\xff\xd8\xff" + b"x" * 20, "image/jpeg")

    stats = cache.stats()

    assert stats["original_count"] == 0
    assert stats["other_count"] == 1
    assert stats["other_bytes"] == stats["total_size_bytes"]


def test_variant_key_parser_rejects_non_ascii_digits() -> None:
    from shelfmark.core.image_cache import _cover_variant_width_from_key

    assert _cover_variant_width_from_key(f"{'a' * 32}_w²") is None
    assert _cover_variant_width_from_key(f"{'a' * 32}_w160") == 160


def test_settings_cover_cache_actions_report_and_clear(tmp_path, monkeypatch) -> None:
    import shelfmark.config.settings as settings
    import shelfmark.core.image_cache as image_cache
    from shelfmark.core.image_cache import cover_cache_key, cover_variant_cache_key

    cache = ImageCacheService(tmp_path)
    url = "https://example.com/settings.jpg"
    original_key = cover_cache_key(url)
    variant_key = cover_variant_cache_key(url, 160)
    cache.put(original_key, b"\xff\xd8\xff" + b"o" * 100, "image/jpeg")
    cache.put(variant_key, b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"v" * 20, "image/webp")
    cache.put_negative("negative-entry")
    monkeypatch.setattr(image_cache, "get_image_cache", lambda: cache)
    monkeypatch.setattr(image_cache, "reset_image_cache", lambda: None)

    usage = settings._show_cover_cache_usage({})
    assert usage["success"] is True
    assert "1 originals" in usage["message"]
    assert "1 thumbnails" in usage["message"]
    assert "160px: 1" in usage["message"]

    cleared_thumbnails = settings._clear_cover_thumbnails({})
    assert cleared_thumbnails["success"] is True
    assert "Cleared 1 cached cover thumbnails" in cleared_thumbnails["message"]
    assert "Kept 1 cached originals" in cleared_thumbnails["message"]
    assert cache.get(original_key) is not None

    cleared_all = settings._clear_covers_cache({})
    assert cleared_all["success"] is True
    assert "1 originals" in cleared_all["message"]
    assert cache.stats()["entry_count"] == 0


def test_stats_splits_originals_and_variants_and_excludes_negatives(tmp_path) -> None:
    from shelfmark.core.image_cache import cover_cache_key, cover_variant_cache_key

    cache = ImageCacheService(tmp_path)
    original_key = cover_cache_key("https://example.com/book.jpg")
    variant_key = cover_variant_cache_key("https://example.com/book.jpg", 160)
    original_data = b"\xff\xd8\xff" + b"o" * 100
    variant_data = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"v" * 20
    assert cache.put(original_key, original_data, "image/jpeg")
    assert cache.put(variant_key, variant_data, "image/webp")
    cache.put_negative("failed-key")

    stats = cache.stats()

    assert stats["original_count"] == 1
    assert stats["variant_count"] == 1
    assert stats["original_bytes"] == len(original_data)
    assert stats["variant_bytes"] == len(variant_data)
    assert stats["file_count"] == 2
    assert stats["negative_count"] == 1
    assert stats["variant_widths"] == {"160": 1}
    assert stats["total_size_bytes"] == len(original_data) + len(variant_data)


def test_clear_variants_keeps_originals_and_removes_orphans(tmp_path) -> None:
    from shelfmark.core.image_cache import cover_cache_key, cover_variant_cache_key

    cache = ImageCacheService(tmp_path)
    original_url = "https://example.com/book.jpg"
    original_key = cover_cache_key(original_url)
    variant_key = cover_variant_cache_key(original_url, 160)
    original_data = b"\xff\xd8\xff" + b"o" * 100
    variant_data = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"v" * 20
    assert cache.put(original_key, original_data, "image/jpeg")
    assert cache.put(variant_key, variant_data, "image/webp")
    cache.put_negative(cover_variant_cache_key(original_url, 240))
    orphan_variant = tmp_path / f"{cover_variant_cache_key(original_url, 320)}.webp"
    orphan_variant.write_bytes(variant_data)
    orphan_original = tmp_path / f"{cover_cache_key('https://example.com/orphan.jpg')}.jpg"
    orphan_original.write_bytes(original_data)
    non_image = tmp_path / f"{cover_variant_cache_key(original_url, 480)}.txt"
    non_image.write_text("keep me", encoding="utf-8")

    result = cache.clear_variants()

    assert result["count"] == 2
    assert result["bytes"] == len(variant_data) * 2
    assert cache.get(original_key) == (original_data, "image/jpeg")
    assert cache.get(variant_key) is None
    assert not orphan_variant.exists()
    assert orphan_original.exists()
    assert non_image.exists()
    assert cache.stats()["variant_count"] == 0
    assert cache.stats()["original_count"] == 1


def test_clear_removes_orphaned_images(tmp_path) -> None:
    cache = ImageCacheService(tmp_path)
    orphan = tmp_path / "orphan.jpg"
    orphan.write_bytes(b"\xff\xd8\xff" + b"x" * 30)
    notes = tmp_path / "notes.txt"
    notes.write_text("keep me", encoding="utf-8")

    cache.clear()

    assert not orphan.exists()
    assert notes.exists()
    assert cache.index_path.exists()


def test_clear_does_not_count_failed_unlinks(tmp_path, monkeypatch) -> None:
    from pathlib import Path

    from shelfmark.core.image_cache import cover_cache_key, cover_variant_cache_key

    def fail_unlink(self, *args, **kwargs):
        raise PermissionError("locked")

    url = "https://example.com/locked.jpg"
    for method in ("clear_with_details", "clear_variants"):
        cache = ImageCacheService(tmp_path / method)
        cache.put(cover_cache_key(url), b"\xff\xd8\xff" + b"o" * 60, "image/jpeg")
        cache.put(
            cover_variant_cache_key(url, 160),
            b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"v" * 20,
            "image/webp",
        )
        monkeypatch.setattr(Path, "unlink", fail_unlink)
        result = getattr(cache, method)()
        assert result["bytes"] == 0
        monkeypatch.undo()


def test_variant_entries_are_included_in_size_eviction(tmp_path) -> None:
    from shelfmark.core.image_cache import cover_cache_key, cover_variant_cache_key

    cache = ImageCacheService(tmp_path)
    cache.max_size_bytes = 300
    original_key = cover_cache_key("https://example.com/book.jpg")
    variant_key = cover_variant_cache_key("https://example.com/book.jpg", 160)
    original_data = b"\xff\xd8\xff" + b"o" * 247
    variant_data = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"v" * 247

    assert cache.put(original_key, original_data, "image/jpeg")
    assert cache.put(variant_key, variant_data, "image/webp")

    stats = cache.stats()
    assert stats["original_count"] == 0
    assert stats["variant_count"] == 1
    assert cache.get(variant_key) == (variant_data, "image/webp")
