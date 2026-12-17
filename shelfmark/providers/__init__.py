"""Providers: third-party release sources and metadata providers loaded from a folder.

See ``docs/dev/providers.md``. The folder is ``CONFIG_DIR/providers``; each subfolder with a
``provider.json`` is one provider, off until an admin turns it on.
"""

from shelfmark.providers.loader import (
    ProviderState,
    ProviderStatus,
    get_statuses,
    is_provider_source,
    load_providers,
)

__all__ = [
    "ProviderState",
    "ProviderStatus",
    "get_statuses",
    "is_provider_source",
    "load_providers",
]
