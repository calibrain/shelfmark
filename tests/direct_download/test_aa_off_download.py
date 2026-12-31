"""Downloading a result kept from Anna's Archive while it is switched off."""

from __future__ import annotations

import pytest
import requests

from shelfmark.core.config import config
from shelfmark.download import network
from shelfmark.release_sources import BrowseRecord
from shelfmark.release_sources.direct_download import annas_archive

AA = "http://aa.test"


@pytest.mark.parametrize("enabled", [True, False])
def test_a_kept_result_reaches_aa_only_while_it_is_on(monkeypatch, tmp_path, enabled):
    values = {
        "DIRECT_DOWNLOAD_ENABLED": True,
        "AA_ENABLED": enabled,
        "AA_BASE_URL": "auto",
        "AA_MIRROR_URLS": [AA],
        "AA_DONATOR_KEY": "fake-key",
        "ZLIB_MIRROR_URLS": ["http://zlib.test"],
        "USE_CF_BYPASS": False,
    }
    original = config.get
    monkeypatch.setattr(
        config,
        "get",
        lambda key, default=None, user_id=None: values.get(key, original(key, default)),
    )
    for key, value in values.items():
        monkeypatch.setattr(config, key, value, raising=False)

    asked: list[str] = []

    def _record(_session, _method, url, **_kwargs):
        asked.append(url)
        raise requests.exceptions.ConnectionError

    monkeypatch.setattr(requests.Session, "request", _record)
    monkeypatch.setattr(network, "_aa_urls", [AA] if enabled else [])
    monkeypatch.setattr(network, "_aa_base_url", AA if enabled else "")
    monkeypatch.setattr(network, "_current_aa_url_index", 0)

    record = BrowseRecord(id="0" * 32, title="Kept", source="direct_download")
    assert annas_archive.download_book(record, tmp_path / "book.epub") is None

    assert any("aa.test" in url for url in asked) is enabled
