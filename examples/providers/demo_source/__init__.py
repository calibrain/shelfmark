"""Demo provider: canned search results and a handler that writes a tiny file.

Copy this folder into ``/config/providers/``, list ``demo_source`` in ``.state.json`` and
restart, then tick "Enable the demo source" under Settings. It shows the whole contract;
everything is imported from ``shelfmark.plugin_api``.

See docs/dev/providers.md.
"""

from typing import TYPE_CHECKING

from shelfmark.plugin_api import (
    TMP_DIR,
    BookMetadata,
    CheckboxField,
    DownloadHandler,
    DownloadTask,
    HandoffResult,
    Release,
    ReleaseProtocol,
    ReleaseSearchPlan,
    ReleaseSource,
    SettingsField,
    TextField,
    build_filename,
    config,
    register_handler,
    register_settings,
    register_source,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from threading import Event


@register_settings("demo_source_config", "Demo source", icon="download", order=48)
def demo_settings() -> list[SettingsField]:
    return [
        CheckboxField(
            key="DEMO_SOURCE_ENABLED",
            label="Enable the demo source",
            description="A source that ships with the providers example.",
            default=False,
        ),
        TextField(
            key="DEMO_SOURCE_GREETING",
            label="Text written into downloaded files",
            default="Hello from a provider",
            show_when={"field": "DEMO_SOURCE_ENABLED", "value": True},
        ),
    ]


@register_source("demo_source")
class DemoSource(ReleaseSource):
    name = "demo_source"
    display_name = "Demo source"

    def is_available(self) -> bool:
        return bool(config.get("DEMO_SOURCE_ENABLED", False))

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[Release]:
        query = plan.manual_query or plan.primary_query or book.title
        return [
            Release(
                source=self.name,
                source_id=f"demo-{index}",
                title=f"{query} (demo copy {index})",
                format=fmt,
                size=f"{index * 100} KB",
                size_bytes=index * 100 * 1024,
                protocol=ReleaseProtocol.HTTP,
                indexer="Demo",
                content_type=content_type,
            )
            for index, fmt in ((1, "epub"), (2, "pdf"))
        ]


@register_handler("demo_source")
class DemoHandler(DownloadHandler):
    def download(
        self,
        task: DownloadTask,
        cancel_flag: Event,
        progress_callback: Callable[[float], None],
        status_callback: Callable[[str, str | None], None],
    ) -> str | HandoffResult | None:
        if cancel_flag.is_set():
            status_callback("cancelled", "Cancelled")
            return None
        status_callback("downloading", "")
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        path = TMP_DIR / build_filename(task.title, task.author, task.year, task.format)
        path.write_text(f"{config.get('DEMO_SOURCE_GREETING', 'Hello')}\n{task.title}\n")
        progress_callback(100.0)
        return str(path)

    def cancel(self, task_id: str) -> bool:
        return False
