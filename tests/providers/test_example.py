import shutil
import sys
from pathlib import Path
from threading import Event

from shelfmark import release_sources
from shelfmark.core.models import DownloadTask
from shelfmark.core.search_plan import ReleaseSearchPlan
from shelfmark.metadata_providers import BookMetadata
from shelfmark.providers import ProviderState, get_statuses, load_providers

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "providers" / "demo_source"


def _plan() -> ReleaseSearchPlan:
    return ReleaseSearchPlan(
        languages=None,
        isbn_candidates=[],
        author="Frank Herbert",
        title_variants=[],
        grouped_title_variants=[],
        manual_query="Dune",
    )


def test_demo_provider_loads_searches_and_downloads(providers_dir, tmp_path):
    shutil.copytree(EXAMPLE, providers_dir / "demo_source")
    (providers_dir / ".state.json").write_text('{"enabled": ["demo_source"]}')

    load_providers(providers_dir)

    (status,) = get_statuses()
    assert status.state is ProviderState.LOADED
    assert status.release_sources == ["demo_source"]
    assert status.settings_tabs == ["demo_source_config"]

    source = release_sources.get_source("demo_source")
    book = BookMetadata(provider="p", provider_id="1", title="Dune", authors=["Frank Herbert"])
    releases = source.search(book, _plan())
    assert [r.format for r in releases] == ["epub", "pdf"]
    assert all(r.source == "demo_source" for r in releases)

    # The handler writes into TMP_DIR, which the example imported by name.
    sys.modules["shelfmark_providers.demo_source"].TMP_DIR = tmp_path
    task = DownloadTask(
        task_id="demo-1",
        source="demo_source",
        title="Dune",
        author="Frank Herbert",
        year="1965",
        format="epub",
    )
    progress: list[float] = []
    path = release_sources.get_handler("demo_source").download(
        task, Event(), progress.append, lambda *_: None
    )

    assert path is not None
    assert Path(path).parent == tmp_path
    assert "Dune" in Path(path).read_text()
    assert progress == [100.0]
