import shelfmark.plugin_api as plugin_api


def test_every_exported_name_exists():
    for name in plugin_api.__all__:
        assert hasattr(plugin_api, name), name


def test_api_version_is_the_unstable_zero():
    assert plugin_api.API_VERSION == 0
