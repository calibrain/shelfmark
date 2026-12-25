"""The surface a provider plugin may import from Shelfmark.

A provider (see ``docs/dev/providers.md``) imports from this module and nothing else, so the
core can move its internals without silently breaking it: only this file has to keep up.

**Unstable.** ``API_VERSION`` is 0, which means nothing here is promised. Names, signatures and
behaviour may change or break in any release until a stable version is declared (2.x). A provider
states the version it was written for as ``api_version`` in its ``provider.json``.
"""

from shelfmark.config.env import TMP_DIR
from shelfmark.core.config import config
from shelfmark.core.formats import get_supported_formats_for
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import DownloadTask, build_filename
from shelfmark.core.search_plan import ReleaseSearchPlan
from shelfmark.core.settings_registry import (
    ActionButton,
    CheckboxField,
    HeadingField,
    MultiSelectField,
    NumberField,
    OrderableListField,
    PasswordField,
    SelectField,
    SettingsField,
    TableField,
    TagListField,
    TextField,
    register_group,
    register_on_save,
    register_settings,
)
from shelfmark.download.network import get_public_session
from shelfmark.metadata_providers import (
    BookMetadata,
    CheckboxSearchField,
    DisplayField,
    DynamicSelectSearchField,
    MetadataCapability,
    MetadataProvider,
    MetadataSearchOptions,
    NumberSearchField,
    SearchResult,
    SearchType,
    SelectSearchField,
    SortOrder,
    TextSearchField,
    register_provider,
    register_provider_kwargs,
)
from shelfmark.release_sources import (
    BrowseRecord,
    ColumnAlign,
    ColumnColorHint,
    ColumnRenderType,
    ColumnSchema,
    DownloadHandler,
    HandoffResult,
    LeadingCellConfig,
    LeadingCellType,
    Release,
    ReleaseColumnConfig,
    ReleaseProtocol,
    ReleaseSource,
    SortOption,
    SourceActionButton,
    SourceUnavailableError,
    register_handler,
    register_source,
)

API_VERSION = 0

__all__ = [
    "API_VERSION",
    "TMP_DIR",
    "ActionButton",
    "BookMetadata",
    "BrowseRecord",
    "CheckboxField",
    "CheckboxSearchField",
    "ColumnAlign",
    "ColumnColorHint",
    "ColumnRenderType",
    "ColumnSchema",
    "DisplayField",
    "DownloadHandler",
    "DownloadTask",
    "DynamicSelectSearchField",
    "HandoffResult",
    "HeadingField",
    "LeadingCellConfig",
    "LeadingCellType",
    "MetadataCapability",
    "MetadataProvider",
    "MetadataSearchOptions",
    "MultiSelectField",
    "NumberField",
    "NumberSearchField",
    "OrderableListField",
    "PasswordField",
    "Release",
    "ReleaseColumnConfig",
    "ReleaseProtocol",
    "ReleaseSearchPlan",
    "ReleaseSource",
    "SearchResult",
    "SearchType",
    "SelectField",
    "SelectSearchField",
    "SettingsField",
    "SortOption",
    "SortOrder",
    "SourceActionButton",
    "SourceUnavailableError",
    "TableField",
    "TagListField",
    "TextField",
    "TextSearchField",
    "build_filename",
    "config",
    "get_public_session",
    "get_supported_formats_for",
    "register_group",
    "register_handler",
    "register_on_save",
    "register_provider",
    "register_provider_kwargs",
    "register_settings",
    "register_source",
    "setup_logger",
]
