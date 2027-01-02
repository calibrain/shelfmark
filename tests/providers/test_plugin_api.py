import shelfmark.plugin_api as plugin_api
from shelfmark.download import network


def test_every_exported_name_exists():
    for name in plugin_api.__all__:
        assert hasattr(plugin_api, name), name


def test_api_version_is_the_unstable_zero():
    assert plugin_api.API_VERSION == 0


def test_exposes_the_public_network_session():
    assert plugin_api.get_public_session is network.get_public_session
