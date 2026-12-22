"""API tests for the one-off library renaming routes."""

from __future__ import annotations

import importlib
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.core.sessions import sign_in, skip_session_check

CONTAINER_XML = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>The Dispossessed</dc:title>
    <dc:creator>Ursula K. Le Guin</dc:creator>
    <dc:language>en</dc:language>
    <dc:date>1974-05-01</dc:date>
  </metadata>
</package>
"""


@pytest.fixture(scope="module")
def main_module():
    """Import `shelfmark.main` with background startup disabled."""
    with patch("shelfmark.download.orchestrator.start"):
        import shelfmark.main as main

        importlib.reload(main)
        return main


@pytest.fixture
def client(main_module):
    return main_module.app.test_client()


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """A folder holding one EPUB the template can name."""
    folder = tmp_path / "library"
    folder.mkdir()
    with zipfile.ZipFile(folder / "book.epub", "w") as archive:
        archive.writestr("META-INF/container.xml", CONTAINER_XML)
        archive.writestr("content.opf", OPF)
    return folder


@pytest.fixture(autouse=True)
def rename_template(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the template and separator, which otherwise come from the saved config."""
    from shelfmark.core import library_rename

    monkeypatch.setattr(library_rename, "resolve_template", lambda: "{Author} - {Title} ({Year})")
    monkeypatch.setattr(library_rename, "resolve_word_separator", lambda: " ")


def test_preview_lists_the_rename_without_touching_the_folder(
    client, library: Path
) -> None:
    sign_in(client, user_id="admin-preview", is_admin=True)

    response = client.post("/api/library/rename", json={"folder": str(library)})

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["counts"]["rename"] == 1
    assert payload["items"] == [
        {
            "source": "book.epub",
            "target": "Ursula K. Le Guin - The Dispossessed (1974).epub",
            "status": "rename",
            "detail": "",
        }
    ]
    assert (library / "book.epub").exists()


def test_apply_renames_the_file(client, library: Path) -> None:
    sign_in(client, user_id="admin-apply", is_admin=True)

    response = client.post("/api/library/rename/apply", json={"folder": str(library)})

    assert response.status_code == 200
    assert response.get_json()["counts"]["rename"] == 1
    assert (library / "Ursula K. Le Guin - The Dispossessed (1974).epub").exists()
    assert not (library / "book.epub").exists()


def test_preview_rejects_a_folder_that_does_not_exist(client, tmp_path: Path) -> None:
    sign_in(client, user_id="admin-missing", is_admin=True)

    response = client.post("/api/library/rename", json={"folder": str(tmp_path / "nope")})

    assert response.status_code == 400
    assert "Folder not found" in response.get_json()["error"]


def test_preview_rejects_a_file(client, library: Path) -> None:
    sign_in(client, user_id="admin-file", is_admin=True)

    response = client.post("/api/library/rename", json={"folder": str(library / "book.epub")})

    assert response.status_code == 400
    assert "Not a folder" in response.get_json()["error"]


def test_preview_requires_a_folder(client) -> None:
    sign_in(client, user_id="admin-nofolder", is_admin=True)

    response = client.post("/api/library/rename", json={})

    assert response.status_code == 400


def test_preview_rejects_a_body_that_is_not_an_object(client) -> None:
    sign_in(client, user_id="admin-array", is_admin=True)

    response = client.post("/api/library/rename", json=["x"])

    assert response.status_code == 400
    assert "JSON object" in response.get_json()["error"]


def test_apply_rejects_a_body_that_is_not_an_object(client) -> None:
    sign_in(client, user_id="admin-array-apply", is_admin=True)

    response = client.post("/api/library/rename/apply", json=["x"])

    assert response.status_code == 400


def test_preview_rejects_a_path_with_an_embedded_nul_byte(client) -> None:
    sign_in(client, user_id="admin-nul", is_admin=True)

    response = client.post(
        "/api/library/rename",
        data=b'{"folder": "/books\\u0000unsorted"}',
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "Folder not found" in response.get_json()["error"]


def test_routes_refuse_a_signed_in_user_who_is_not_admin(
    main_module, client, library: Path
) -> None:
    sign_in(client, user_id="plain-user", is_admin=False)

    with patch.object(main_module, "get_auth_mode", return_value="builtin"):
        preview = client.post("/api/library/rename", json={"folder": str(library)})
        apply = client.post("/api/library/rename/apply", json={"folder": str(library)})

    assert preview.status_code == 403
    assert apply.status_code == 403
    assert (library / "book.epub").exists()


def test_routes_require_a_session(main_module, client, library: Path) -> None:
    with skip_session_check(), patch.object(main_module, "get_auth_mode", return_value="builtin"):
        response = client.post("/api/library/rename", json={"folder": str(library)})

    assert response.status_code == 401
