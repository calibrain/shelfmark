import pytest

from shelfmark.core.models import (
    build_filename,
    normalize_format,
    resolve_release_staged_path,
    resolve_staged_path,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("epub", "epub"),
        ("EPUB", "epub"),
        (".mobi", "mobi"),
        (" pdf ", "pdf"),
        ("azw3", "azw3"),
        ("m4b", "m4b"),
        ("mp3", "mp3"),
        ("cbz", "cbz"),
        ("fb2", "fb2"),
        ("/../../../config/x", None),
        ("../x", None),
        ("a/b", None),
        ("a\\b", None),
        ("ep.ub", None),
        ("epub\x00", None),
        ("epub\n", "epub"),
        ("", None),
        (None, None),
        (5, None),
        ("abcdefghijk", None),
    ],
)
def test_normalize_format(raw, expected):
    assert normalize_format(raw) == expected


@pytest.mark.parametrize("fmt", ["/../../../config/x", "../x", "a/b", "a\\b", "x\x00y"])
def test_build_filename_never_makes_path_component_from_format(fmt):
    name = build_filename(".", None, None, fmt)
    assert "/" not in name
    assert "\\" not in name
    assert "\x00" not in name
    assert name == "."


def test_build_filename_keeps_legitimate_format():
    assert (
        build_filename("Dune", "Frank Herbert", "1965", "EPUB")
        == "Frank Herbert - Dune (1965).epub"
    )


def test_resolve_staged_path_accepts_plain_child(tmp_path):
    assert resolve_staged_path(tmp_path, "book.epub") == tmp_path / "book.epub"


@pytest.mark.parametrize("name", ["", ".", "..", "../x", "a/b", "/etc/passwd"])
def test_resolve_staged_path_rejects_escapes(tmp_path, name):
    with pytest.raises(ValueError, match="outside"):
        resolve_staged_path(tmp_path, name)


def test_resolve_staged_path_rejects_symlink_out(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    base = tmp_path / "base"
    base.mkdir()
    (base / "link").symlink_to(outside / "file")
    with pytest.raises(ValueError, match="outside"):
        resolve_staged_path(base, "link")


def test_resolve_release_staged_path_isolates_releases_and_preserves_basename(tmp_path):
    first = resolve_release_staged_path(tmp_path, "webshare:rel-1", "Dune (1965).epub")
    second = resolve_release_staged_path(tmp_path, "webshare:rel-2", "Dune (1965).epub")
    retry = resolve_release_staged_path(tmp_path, "webshare:rel-1", "Dune (1965).epub")

    assert first != second
    assert first == retry
    assert first.name == "Dune (1965).epub"
    assert second.name == "Dune (1965).epub"
    assert first.parent.parent == tmp_path
    assert second.parent.parent == tmp_path


def test_resolve_release_staged_path_rejects_hostile_name_and_digests_release_id(tmp_path):
    path = resolve_release_staged_path(tmp_path, "../../evil-id", "book.epub")
    assert path.parent.parent == tmp_path
    with pytest.raises(ValueError, match="outside"):
        resolve_release_staged_path(tmp_path, "safe-id", "../escape.epub")
