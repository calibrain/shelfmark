import json

import pytest

from shelfmark.plugin_api import API_VERSION
from shelfmark.providers.manifest import ManifestError, parse_manifest, read_manifest

VALID = {
    "id": "czech_books",
    "name": "Czech Books",
    "version": "1.2.0",
    "provides": ["release_source", "metadata_provider"],
}


def test_minimal_manifest_gets_defaults():
    manifest = parse_manifest(VALID, "czech_books")

    assert manifest.id == "czech_books"
    assert manifest.provides == ("release_source", "metadata_provider")
    assert manifest.manifest_version == 1
    assert manifest.api_version == 0
    assert manifest.languages == ()
    assert manifest.description == ""


def test_optional_fields_are_read():
    manifest = parse_manifest(
        {
            **VALID,
            "description": "Czech catalogue",
            "author": "someone",
            "homepage": "https://example.test",
            "languages": ["cs", "sk"],
            "unknown_future_field": 1,
        },
        "czech_books",
    )

    assert manifest.languages == ("cs", "sk")
    assert manifest.homepage == "https://example.test"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "Czech"}, "'id' must be"),
        ({"id": "x"}, "'id' must be"),
        ({"id": "other_folder"}, "must equal the folder name"),
        ({"name": ""}, "'name'"),
        ({"version": 3}, "'version'"),
        ({"provides": []}, "'provides'"),
        ({"provides": ["nonsense"]}, "unknown: nonsense"),
        ({"provides": "release_source"}, "'provides'"),
        ({"languages": "cs"}, "'languages'"),
        ({"manifest_version": 2}, "manifest_version 2"),
        ({"manifest_version": True}, "'manifest_version'"),
        ({"api_version": API_VERSION + 1}, "needs plugin API"),
        ({"api_version": "0"}, "'api_version'"),
    ],
)
def test_invalid_manifests_are_rejected(change, message):
    with pytest.raises(ManifestError, match=message):
        parse_manifest({**VALID, **change}, "czech_books")


@pytest.mark.parametrize("missing", ["id", "name", "version", "provides"])
def test_required_fields(missing):
    data = {key: value for key, value in VALID.items() if key != missing}

    with pytest.raises(ManifestError):
        parse_manifest(data, "czech_books")


def test_manifest_must_be_an_object():
    with pytest.raises(ManifestError, match="JSON object"):
        parse_manifest(["id"], "czech_books")


def test_read_manifest_reports_unreadable_files(tmp_path):
    folder = tmp_path / "czech_books"
    folder.mkdir()

    with pytest.raises(ManifestError, match="not found"):
        read_manifest(folder)

    (folder / "provider.json").write_text("{not json")
    with pytest.raises(ManifestError, match="not valid JSON"):
        read_manifest(folder)

    (folder / "provider.json").write_text(json.dumps(VALID))
    assert read_manifest(folder).name == "Czech Books"


def test_a_number_too_long_for_json_is_an_invalid_manifest(tmp_path):
    (tmp_path / "provider.json").write_text('{"id": "x", "extra": ' + "1" * 5000 + "}")

    with pytest.raises(ManifestError, match="not valid JSON"):
        read_manifest(tmp_path)
