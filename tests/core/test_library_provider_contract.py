"""The shape every provider in ``all_providers`` must have.

The contract is written out in the ``shelfmark.core.library_providers`` docstring.
"""

from __future__ import annotations

import pytest

from shelfmark.core.library_providers import all_providers

_CONTENT_TYPES = {"ebook", "audiobook"}


def _providers() -> list:
    return all_providers()


def test_provider_names_are_unique_lower_case_ids() -> None:
    """The name is the cache key and the Test button's argument, so it must be unambiguous."""
    names = [provider.name for provider in _providers()]
    assert all(name and name == name.lower() and name.isidentifier() for name in names)
    assert len(names) == len(set(names))


@pytest.mark.parametrize("provider", _providers(), ids=lambda provider: provider.name)
def test_provider_declares_its_formats(provider) -> None:
    """A lookup is routed by content type, so every provider must name what it holds."""
    assert provider.display_name
    assert provider.content_types
    assert provider.content_types <= _CONTENT_TYPES


@pytest.mark.parametrize("provider", _providers(), ids=lambda provider: provider.name)
def test_provider_offers_the_protocol_methods(provider) -> None:
    """Each method the index calls exists, and the cheap ones answer without a library."""
    assert callable(provider.fetch_entries)
    assert isinstance(provider.is_enabled(), bool)
    assert isinstance(provider.describe(), str)
    assert provider.describe()
    provider.fingerprint()


def test_providers_accept_unsaved_form_values() -> None:
    """The Test button builds providers from the form, so overrides must be accepted."""
    for provider in all_providers({}):
        assert provider.name
