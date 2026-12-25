"""Tests for Alexandria settings fields and Test Connection callback."""

from unittest.mock import MagicMock, patch

import requests

from shelfmark.core.config import config
from shelfmark.core.settings_registry import (
    ActionButton,
    CheckboxField,
    NumberField,
    TextField,
)
from shelfmark.release_sources.alexandria.settings import (
    _test_alexandria_connection,
    alexandria_config_settings,
)


def _response(payload=None, status=200):
    response = MagicMock()
    response.status_code = status
    if payload is not None:
        response.json.return_value = payload
    else:
        response.json.side_effect = ValueError("no json")
    return response


def test_settings_fields_and_defaults():
    fields = alexandria_config_settings()
    assert [type(field) for field in fields] == [
        CheckboxField,
        TextField,
        NumberField,
        ActionButton,
    ]

    enabled, url, max_results, test_button = fields
    assert isinstance(enabled, CheckboxField)
    assert isinstance(url, TextField)
    assert isinstance(max_results, NumberField)
    assert isinstance(test_button, ActionButton)
    assert enabled.key == "ALEXANDRIA_ENABLED"
    assert enabled.default is False
    assert url.key == "ALEXANDRIA_URL"
    assert url.default == "http://localhost:8473"
    assert url.required is True
    assert url.show_when == {"field": "ALEXANDRIA_ENABLED", "value": True}
    assert max_results.key == "ALEXANDRIA_MAX_RESULTS"
    assert max_results.default == 25
    assert max_results.min_value == 1
    assert max_results.max_value == 100
    assert max_results.show_when == {"field": "ALEXANDRIA_ENABLED", "value": True}
    assert test_button.key == "test_alexandria"
    assert test_button.show_when == {"field": "ALEXANDRIA_ENABLED", "value": True}


def test_connection_success_reports_records():
    session = MagicMock()
    session.get.return_value = _response({"records": 4638719})
    with patch("shelfmark.download.network.get_session", return_value=session):
        result = _test_alexandria_connection({"ALEXANDRIA_URL": "http://192.168.1.7:8473/"})

    assert result == {
        "success": True,
        "message": "Connected to Alexandria (4,638,719 records)",
    }
    session.get.assert_called_once_with("http://192.168.1.7:8473/api/health", timeout=(2, 4))


def test_connection_requires_url():
    result = _test_alexandria_connection({"ALEXANDRIA_URL": "  "})
    assert result == {"success": False, "message": "Alexandria URL is required"}


def test_connection_rejects_non_http_url():
    result = _test_alexandria_connection({"ALEXANDRIA_URL": "/relative"})
    assert result == {
        "success": False,
        "message": "Alexandria URL must start with http:// or https://",
    }


def test_connection_reports_unreachable_server():
    session = MagicMock()
    session.get.side_effect = requests.ConnectionError("boom")
    with patch("shelfmark.download.network.get_session", return_value=session):
        result = _test_alexandria_connection({"ALEXANDRIA_URL": "http://alex.local:8473"})
    assert result == {
        "success": False,
        "message": "Could not reach Alexandria at http://alex.local:8473",
    }


def test_connection_falls_back_to_saved_url():
    session = MagicMock()
    session.get.return_value = _response({"records": 5})
    with (
        patch.object(config, "get", side_effect=lambda k, d=None: "http://saved.local:8473"),
        patch("shelfmark.download.network.get_session", return_value=session),
    ):
        result = _test_alexandria_connection({})
    assert result["success"] is True
    session.get.assert_called_once_with("http://saved.local:8473/api/health", timeout=(2, 4))
