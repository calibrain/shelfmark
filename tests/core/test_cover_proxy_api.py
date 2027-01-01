"""Cover proxy API security tests."""

from __future__ import annotations

import base64
import importlib
from unittest.mock import patch

import pytest

from shelfmark.core.image_cache import ImageCacheService

JPEG_BYTES = b"\xff\xd8\xff\xe0legit"
PNG_BYTES = b"\x89PNG\r\n\x1a\nevil"


@pytest.fixture(scope="module")
def main_module():
    """Import `shelfmark.main` with background startup disabled."""
    with patch("shelfmark.download.orchestrator.start"):
        import shelfmark.main as main

        importlib.reload(main)
        return main


class _FakeResponse:
    def __init__(self, data: bytes, content_type: str = "image/jpeg") -> None:
        self._data = data
        self.headers = {"content-type": content_type}

    def raise_for_status(self) -> None:
        return None

    def iter_content(self, chunk_size: int = 8192):
        yield self._data

    def close(self) -> None:
        return None


def _encode(url: str) -> str:
    return base64.urlsafe_b64encode(url.encode()).decode()


@pytest.fixture
def cover_client(main_module, tmp_path):
    """A logged-in client whose cover cache lives in tmp_path and fetches from `images`."""
    cache = ImageCacheService(tmp_path)
    images: dict[str, bytes] = {}
    fetched: list[str] = []

    def fake_fetch(_self, url: str, _trusted_url: str | None = None):
        """Answer from ``images``, or with nothing for an unknown URL."""
        fetched.append(url)
        data = images.get(url)
        if data is None:
            return None
        content_type = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
        return _FakeResponse(data, content_type)

    with (
        patch.object(main_module, "get_auth_mode", return_value="none"),
        patch("shelfmark.config.env.is_covers_cache_enabled", return_value=True),
        patch("shelfmark.core.image_cache.get_image_cache", return_value=cache),
        patch.object(ImageCacheService, "_fetch_safe_response", fake_fetch),
    ):
        yield main_module.app.test_client(), images, fetched


def test_cover_proxy_requires_authentication(main_module) -> None:
    client = main_module.app.test_client()

    with patch.object(main_module, "get_auth_mode", return_value="builtin"):
        response = client.get("/api/covers/test-id")

    assert response.status_code == 401
    assert response.get_json() == {"error": "Unauthorized"}


def test_cover_proxy_caches_by_url_and_serves_hits(cover_client) -> None:
    client, images, fetched = cover_client
    legit_url = "https://covers.example.com/book-1.jpg"
    images[legit_url] = JPEG_BYTES

    first = client.get(f"/api/covers/hardcover_1?url={_encode(legit_url)}")
    second = client.get(f"/api/covers/hardcover_1?url={_encode(legit_url)}")

    assert first.status_code == 200
    assert first.data == JPEG_BYTES
    assert first.headers["X-Cache"] == "MISS"
    assert second.status_code == 200
    assert second.data == JPEG_BYTES
    assert second.headers["X-Cache"] == "HIT"
    assert fetched == [legit_url]


def test_cover_proxy_cannot_be_poisoned_through_a_shared_id(cover_client) -> None:
    """A request for another book's id with a different URL must not replace its image."""
    client, images, fetched = cover_client
    legit_url = "https://covers.example.com/book-1.jpg"
    evil_url = "https://attacker.example.net/anything.png"
    images[legit_url] = JPEG_BYTES
    images[evil_url] = PNG_BYTES

    poison = client.get(f"/api/covers/hardcover_1?url={_encode(evil_url)}")
    assert poison.status_code == 200
    assert poison.data == PNG_BYTES

    legit = client.get(f"/api/covers/hardcover_1?url={_encode(legit_url)}")
    assert legit.status_code == 200
    assert legit.data == JPEG_BYTES
    assert legit.headers["X-Cache"] == "MISS"

    # And the other way round: a cached legitimate image is not overwritten.
    again = client.get(f"/api/covers/hardcover_1?url={_encode(evil_url)}")
    assert again.data == PNG_BYTES
    served = client.get(f"/api/covers/hardcover_1?url={_encode(legit_url)}")
    assert served.data == JPEG_BYTES
    assert served.headers["X-Cache"] == "HIT"
    assert fetched == [evil_url, legit_url]


def test_cover_proxy_same_url_is_shared_across_ids(cover_client) -> None:
    """The id in the path does not pick the entry, so a redacted id still hits the cache."""
    client, images, fetched = cover_client
    legit_url = "https://covers.example.com/book-1.jpg"
    images[legit_url] = JPEG_BYTES

    client.get(f"/api/covers/hardcover_1?url={_encode(legit_url)}")
    other = client.get(f"/api/covers/viewer-id-xyz?url={_encode(legit_url)}")

    assert other.status_code == 200
    assert other.data == JPEG_BYTES
    assert other.headers["X-Cache"] == "HIT"
    assert fetched == [legit_url]


def test_cover_proxy_without_url_is_not_found(cover_client) -> None:
    client, images, _fetched = cover_client
    images["https://covers.example.com/book-1.jpg"] = JPEG_BYTES
    client.get(f"/api/covers/hardcover_1?url={_encode('https://covers.example.com/book-1.jpg')}")

    response = client.get("/api/covers/hardcover_1")

    assert response.status_code == 404
    assert response.get_json() == {"error": "Cover URL not provided"}


def test_cover_proxy_rejects_bad_encoding(cover_client) -> None:
    client, _images, fetched = cover_client

    response = client.get("/api/covers/hardcover_1?url=abc")

    assert response.status_code == 400
    assert fetched == []


def _valid_png_bytes(width: int = 800, height: int = 1200) -> bytes:
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (width, height), (90, 120, 180)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_cover_proxy_returns_etag_and_honors_if_none_match(cover_client) -> None:
    client, images, fetched = cover_client
    legit_url = "https://covers.example.com/etag.jpg"
    images[legit_url] = JPEG_BYTES

    first = client.get(f"/api/covers/hardcover_1?url={_encode(legit_url)}")
    assert first.status_code == 200
    etag = first.headers["ETag"]
    assert etag
    assert first.headers["Cache-Control"] == "public, max-age=86400"

    cached = client.get(
        f"/api/covers/hardcover_1?url={_encode(legit_url)}",
        headers={"If-None-Match": etag},
    )
    assert cached.status_code == 304
    assert cached.data == b""
    assert cached.headers["ETag"] == etag
    assert cached.headers["Cache-Control"] == "public, max-age=86400"
    assert cached.headers["X-Cache"] == "HIT"

    stale = client.get(
        f"/api/covers/hardcover_1?url={_encode(legit_url)}",
        headers={"If-None-Match": '"not-the-etag"'},
    )
    assert stale.status_code == 200
    assert stale.data == JPEG_BYTES
    assert fetched == [legit_url]


def test_cover_proxy_variant_etags_differ_and_support_304(cover_client) -> None:
    client, images, _fetched = cover_client
    url = "https://covers.example.com/variant.png"
    images[url] = _valid_png_bytes()

    original = client.get(f"/api/covers/hardcover_1?url={_encode(url)}")
    variant_160 = client.get(f"/api/covers/hardcover_1?url={_encode(url)}&w=160")
    variant_240 = client.get(f"/api/covers/hardcover_1?url={_encode(url)}&w=240")

    assert original.status_code == 200
    assert variant_160.status_code == 200
    assert variant_160.mimetype == "image/webp"
    assert variant_240.status_code == 200
    assert (
        len({original.headers["ETag"], variant_160.headers["ETag"], variant_240.headers["ETag"]})
        == 3
    )

    cached = client.get(
        f"/api/covers/hardcover_1?url={_encode(url)}&w=160",
        headers={"If-None-Match": variant_160.headers["ETag"]},
    )
    assert cached.status_code == 304
    assert cached.data == b""

    stale = client.get(
        f"/api/covers/hardcover_1?url={_encode(url)}&w=160",
        headers={"If-None-Match": '"not-the-variant-etag"'},
    )
    assert stale.status_code == 200
    assert stale.data == variant_160.data


def test_cover_proxy_variant_fallback_keeps_original_etag(cover_client) -> None:
    client, images, _fetched = cover_client
    url = "https://covers.example.com/corrupt.jpg"
    images[url] = JPEG_BYTES

    original = client.get(f"/api/covers/hardcover_1?url={_encode(url)}")
    fallback = client.get(f"/api/covers/hardcover_1?url={_encode(url)}&w=160")

    assert fallback.status_code == 200
    assert fallback.data == JPEG_BYTES
    assert fallback.headers["ETag"] == original.headers["ETag"]


def test_if_none_match_matches_weak_list_and_wildcard() -> None:
    from shelfmark.core.queue_routes import _if_none_match_matches

    etag = '"key-digest"'
    assert _if_none_match_matches(None, etag) is False
    assert _if_none_match_matches("*", etag) is True
    assert _if_none_match_matches(f"W/{etag}", etag) is True
    assert _if_none_match_matches(f'"other", {etag}', etag) is True
    assert _if_none_match_matches('W/"other", W/' + etag, etag) is True
    assert _if_none_match_matches('"other"', etag) is False
    assert _if_none_match_matches('"a,*,b"', etag) is False
    assert _if_none_match_matches('"a,*,b"', '"a,*,b"') is True
    assert _if_none_match_matches('"a,*,b", *', etag) is True
