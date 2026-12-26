"""Tests for Torznab XML parsing helpers."""

import requests

from shelfmark.release_sources.prowlarr.api import ProwlarrClient
from shelfmark.release_sources.prowlarr.torznab import parse_torznab_xml


def test_parse_torznab_xml_parses_basic_item():
    xml_text = """<?xml version="1.0"?>
<rss>
  <channel>
    <item>
      <title>Example Release</title>
      <guid>abc-123</guid>
      <link>https://example.com/download</link>
      <size>12345</size>
      <enclosure type="application/x-bittorrent" url="https://example.com/file.torrent" />
      <prowlarrindexer id="42">Test Indexer</prowlarrindexer>
      <newznab:attr xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/"
                    name="seeders" value="10" />
      <newznab:attr xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/"
                    name="peers" value="15" />
    </item>
  </channel>
</rss>
"""
    results = parse_torznab_xml(xml_text)

    assert len(results) == 1
    result = results[0]
    assert result["title"] == "Example Release"
    assert result["guid"] == "abc-123"
    assert result["indexerId"] == 42
    assert result["indexer"] == "Test Indexer"
    assert result["protocol"] == "torrent"
    assert result["seeders"] == 10
    assert result["leechers"] == 5


def test_parse_torznab_xml_rejects_entity_expansion_payload():
    xml_text = """<?xml version="1.0"?>
<!DOCTYPE foo [
  <!ENTITY xxe SYSTEM "file:///etc/passwd">
]>
<rss>
  <channel>
    <item>
      <title>&xxe;</title>
    </item>
  </channel>
</rss>
"""
    assert parse_torznab_xml(xml_text) == []


def test_torznab_search_reads_the_encoding_from_the_xml(sent_requests):
    """Prowlarr names no charset, and the one requests guesses for ``.text`` can be wrong."""
    response = requests.Response()
    response.status_code = 200
    response._content = """<?xml version="1.0" encoding="UTF-8"?>
<rss><channel><item><title>La vuelta al mundo en ochenta días</title></item></channel></rss>
""".encode()
    response.encoding = "cp1258"
    sent_requests.respond = response
    client = ProwlarrClient("http://prowlarr:9696", "apikey", indexer_timeout=90)

    (release,) = client.torznab_search(indexer_id=1, query="Verne")

    assert release["title"] == "La vuelta al mundo en ochenta días"
