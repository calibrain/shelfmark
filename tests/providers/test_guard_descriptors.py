from functools import partial

import pytest

from shelfmark.metadata_providers import MetadataProvider
from shelfmark.providers.guard import guard_kwargs_factory, guard_metadata_provider


class Provider(MetadataProvider):
    name = "p"
    display_name = "P"

    @classmethod
    def is_available(cls):
        return True

    @staticmethod
    def get_search_field_options(*args, **kwargs):
        return [("a", "b")]

    def search(self, options):
        return {}["missing"]

    def search_by_isbn(self, isbn):
        return None

    def get_book(self, book_id):
        return None


def test_class_and_static_methods_still_work_once_guarded():
    guard_metadata_provider("p", Provider)

    assert Provider().is_available() is True
    assert Provider.is_available() is True
    assert Provider().get_search_field_options("x") == [("a", "b")]


def test_a_guarded_instance_method_still_converts_errors():
    guard_metadata_provider("p", Provider)

    with pytest.raises(RuntimeError, match="failed"):
        Provider().search(None)


def _boom(*args):
    raise KeyError("x")


@pytest.mark.parametrize(
    "factory", [partial(_boom, 1), type("Callable", (), {"__call__": _boom})()]
)
def test_a_factory_without_a_name_is_still_converted(factory):
    with pytest.raises(RuntimeError, match="failed"):
        guard_kwargs_factory("p", factory)()
