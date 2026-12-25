from types import SimpleNamespace

import pytest

from shelfmark.core import release_search
from shelfmark.metadata_providers import BookMetadata
from shelfmark.providers import load_providers
from tests.providers.conftest import source_code, write_provider


def _book() -> BookMetadata:
    return BookMetadata(provider="p", provider_id="1", title="Dune", authors=["Frank Herbert"])


@pytest.mark.parametrize(
    "error", ["KeyError('x')", "AttributeError('nope')", "ZeroDivisionError()"]
)
def test_unexpected_error_from_a_provider_source_is_a_failed_search(providers_dir, error):
    write_provider(
        providers_dir,
        "crashy",
        source_code("crashy").replace("return []", f"raise {error}", 1),
    )
    load_providers(providers_dir)

    source, releases, message = release_search.search_source_releases(
        "crashy", _book(), include_error_detail=False
    )

    assert source is None
    assert releases == []
    assert message == "crashy: search failed"


def test_builtin_sources_keep_their_narrow_error_handling(monkeypatch):
    class Boom:
        def search(self, *args, **kwargs):
            raise KeyError("bug")

    monkeypatch.setattr("shelfmark.release_sources.get_source", lambda name: Boom())
    monkeypatch.setattr(
        release_search,
        "build_release_search_plan",
        lambda *a, **k: SimpleNamespace(
            source_filters=None, manual_query=None, isbn_candidates=[], primary_query="Dune"
        ),
    )

    with pytest.raises(KeyError):
        release_search.search_source_releases("direct_download", _book())


@pytest.mark.parametrize("error", ["KeyError('x')", "RuntimeError('x')"])
def test_a_provider_source_that_fails_to_construct_is_a_failed_search(providers_dir, error):
    code = source_code("ctor").replace(
        "class Source(ReleaseSource):",
        f"class Source(ReleaseSource):\n    def __init__(self):\n        raise {error}\n",
        1,
    )
    write_provider(providers_dir, "ctor", code)
    load_providers(providers_dir)

    source, releases, message = release_search.search_source_releases(
        "ctor", _book(), include_error_detail=False
    )

    assert source is None
    assert releases == []
    assert message == "ctor: search failed"
