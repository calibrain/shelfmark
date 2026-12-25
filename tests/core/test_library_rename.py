"""Tests for the one-off library renaming planner."""

from __future__ import annotations

import os
import zipfile
import zlib
from pathlib import Path

import pytest

from shelfmark.core import library_rename
from shelfmark.core.library_rename import (
    PlannedRename,
    RenameStatus,
    apply_renames,
    plan_renames,
    read_embedded_metadata,
)

CONTAINER_XML = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


def _opf(
    *,
    title: str,
    creator: str | None = "Ursula K. Le Guin",
    date: str = "1974-04-01",
    language: str = "en",
    series: str | None = "Earthsea",
    series_index: str | None = "2",
    subtitle: str | None = None,
) -> str:
    extras = ""
    if series:
        extras += f'<meta name="calibre:series" content="{series}"/>'
    if series_index:
        extras += f'<meta name="calibre:series_index" content="{series_index}"/>'
    subtitle_tag = f"<dc:subtitle>{subtitle}</dc:subtitle>" if subtitle else ""
    creator_tag = f"<dc:creator>{creator}</dc:creator>" if creator else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>{title}</dc:title>
    {subtitle_tag}
    {creator_tag}
    <dc:language>{language}</dc:language>
    <dc:date>{date}</dc:date>
    {extras}
  </metadata>
</package>
"""


def _write_epub(path: Path, opf: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", CONTAINER_XML)
        archive.writestr("OEBPS/content.opf", opf)
    return path


def _epub(path: Path, title: str = "The Tombs of Atuan", **kwargs: object) -> Path:
    return _write_epub(path, _opf(title=title, **kwargs))


FB2_XML = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <author><first-name>Ursula</first-name><last-name>Le Guin</last-name></author>
      <book-title>The Farthest Shore</book-title>
      <date value="1972-01-01">1972</date>
      <sequence name="Earthsea" number="3"/>
      <lang>en</lang>
    </title-info>
  </description>
</FictionBook>
"""


def test_reads_epub_metadata(tmp_path: Path) -> None:
    source = _epub(tmp_path / "book.epub")

    metadata = read_embedded_metadata(source)

    assert metadata is not None
    assert metadata.title == "The Tombs of Atuan"
    assert metadata.authors == ("Ursula K. Le Guin",)
    assert metadata.year == "1974"
    assert metadata.language == "en"
    assert metadata.series == "Earthsea"
    assert metadata.series_position == "2"


def test_reads_fb2_metadata(tmp_path: Path) -> None:
    source = tmp_path / "book.fb2"
    source.write_text(FB2_XML, encoding="utf-8")

    metadata = read_embedded_metadata(source)

    assert metadata is not None
    assert metadata.title == "The Farthest Shore"
    assert metadata.authors == ("Ursula Le Guin",)
    assert metadata.year == "1972"
    assert metadata.series == "Earthsea"
    assert metadata.series_position == "3"


def test_format_without_embedded_metadata_is_not_read(tmp_path: Path) -> None:
    source = tmp_path / "book.mobi"
    source.write_bytes(b"not really a mobi")

    assert read_embedded_metadata(source) is None


def test_damaged_epub_is_reported_rather_than_raising(tmp_path: Path) -> None:
    source = tmp_path / "broken.epub"
    source.write_bytes(b"not a zip")

    assert read_embedded_metadata(source) is None


def test_plan_renders_the_configured_template(tmp_path: Path) -> None:
    _epub(tmp_path / "downloaded-book.epub")

    plan = plan_renames(tmp_path, template="{Author} - {Title} ({Year})")

    assert [(item.source.name, item.target.name, item.status) for item in plan] == [
        (
            "downloaded-book.epub",
            "Ursula K. Le Guin - The Tombs of Atuan (1974).epub",
            RenameStatus.RENAME,
        )
    ]


def test_plan_leaves_a_file_the_template_already_names(tmp_path: Path) -> None:
    _epub(tmp_path / "Ursula K. Le Guin - The Tombs of Atuan (1974).epub")

    plan = plan_renames(tmp_path, template="{Author} - {Title} ({Year})")

    assert [item.status for item in plan] == [RenameStatus.UNCHANGED]


def test_plan_lists_files_it_cannot_read_and_leaves_them_out(tmp_path: Path) -> None:
    (tmp_path / "mystery.mobi").write_bytes(b"binary")
    _epub(tmp_path / "known.epub")

    plan = plan_renames(tmp_path, template="{Title}")

    statuses = {item.source.name: item.status for item in plan}
    assert statuses["mystery.mobi"] is RenameStatus.UNREADABLE
    assert statuses["known.epub"] is RenameStatus.RENAME


def test_plan_marks_two_books_rendering_the_same_name_as_conflicting(tmp_path: Path) -> None:
    _epub(tmp_path / "one.epub", title="A Wizard of Earthsea")
    _epub(tmp_path / "two.epub", title="A Wizard of Earthsea")

    plan = plan_renames(tmp_path, template="{Title}")

    assert [item.status for item in plan] == [RenameStatus.CONFLICT, RenameStatus.CONFLICT]
    assert "same name" in plan[0].detail


def test_plan_marks_a_target_another_file_already_has(tmp_path: Path) -> None:
    _epub(tmp_path / "duplicate.epub")
    written = tmp_path / "Ursula K. Le Guin - The Tombs of Atuan (1974).epub"
    written.write_bytes(b"already here")

    plan = plan_renames(tmp_path, template="{Author} - {Title} ({Year})")

    by_name = {item.source.name: item for item in plan}
    assert by_name["duplicate.epub"].status is RenameStatus.CONFLICT
    assert "already has this name" in by_name["duplicate.epub"].detail


def test_plan_builds_folders_from_an_organise_template(tmp_path: Path) -> None:
    _epub(tmp_path / "book.epub")

    plan = plan_renames(tmp_path, template="{Author}/{Title} ({Year})")

    assert plan[0].target is not None
    assert plan[0].target.relative_to(tmp_path.resolve()).as_posix() == (
        "Ursula K. Le Guin/The Tombs of Atuan (1974).epub"
    )


def test_plan_ignores_hidden_files_and_never_escapes_the_folder(tmp_path: Path) -> None:
    _epub(tmp_path / ".DS_Store.epub")
    _epub(tmp_path / "book.epub", title="../../escape")

    plan = plan_renames(tmp_path, template="{Title}")

    assert [item.source.name for item in plan] == ["book.epub"]
    assert plan[0].target is not None
    assert tmp_path.resolve() in plan[0].target.parents


def test_plan_honours_the_word_separator(tmp_path: Path) -> None:
    _epub(tmp_path / "book.epub")

    plan = plan_renames(tmp_path, template="{Author} - {Title}", word_separator=".")

    assert plan[0].target.name == "Ursula.K..Le.Guin - The.Tombs.of.Atuan.epub"


def test_apply_moves_the_files_it_planned(tmp_path: Path) -> None:
    _epub(tmp_path / "book.epub")

    results = apply_renames(tmp_path, template="{Author} - {Title} ({Year})")

    assert [item.status for item in results] == [RenameStatus.RENAME]
    assert not (tmp_path / "book.epub").exists()
    assert (tmp_path / "Ursula K. Le Guin - The Tombs of Atuan (1974).epub").exists()


def test_apply_leaves_conflicts_where_they_are(tmp_path: Path) -> None:
    (tmp_path / "book.epub").write_bytes(b"not a zip")

    results = apply_renames(tmp_path, template="{Author} - {Title}")

    assert [item.status for item in results] == [RenameStatus.UNREADABLE]
    assert (tmp_path / "book.epub").exists()


def test_apply_is_idempotent(tmp_path: Path) -> None:
    _epub(tmp_path / "book.epub")

    apply_renames(tmp_path, template="{Author} - {Title} ({Year})")
    second_run = apply_renames(tmp_path, template="{Author} - {Title} ({Year})")

    assert [item.status for item in second_run] == [RenameStatus.UNCHANGED]


def test_move_refuses_to_replace_a_file_that_appeared(tmp_path: Path) -> None:
    """A file that landed on the target between the plan and the move stays untouched."""
    source = tmp_path / "book.epub"
    source.write_bytes(b"the one being renamed")
    target = tmp_path / "Arrived while applying.epub"
    target.write_bytes(b"the one that arrived")

    with pytest.raises(FileExistsError):
        library_rename._move_without_replacing(source, target)

    assert source.read_bytes() == b"the one being renamed"
    assert target.read_bytes() == b"the one that arrived"


def test_apply_reports_a_conflict_when_the_target_appeared(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "library"
    folder.mkdir()
    source = folder / "book.epub"
    source.write_bytes(b"original")
    target = folder / "Named.epub"
    target.write_bytes(b"arrived later")
    monkeypatch.setattr(
        library_rename,
        "plan_renames",
        lambda *args, **kwargs: [PlannedRename(source, target, RenameStatus.RENAME)],
    )

    result = apply_renames(folder, template="{title}")

    assert result[0].status is RenameStatus.CONFLICT
    assert "appeared" in result[0].detail
    assert source.read_bytes() == b"original"
    assert target.read_bytes() == b"arrived later"


def test_move_takes_the_link_back_when_the_source_cannot_be_removed(
    tmp_path: Path, monkeypatch
) -> None:
    """A read-only source folder leaves the file under its new name only, never twice."""
    source = tmp_path / "book.epub"
    source.write_bytes(b"original")
    target = tmp_path / "Named.epub"
    real_unlink = Path.unlink
    calls = {"n": 0}

    def failing_once(self, missing_ok: bool = False):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError(13, "denied", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(library_rename, "_NO_REPLACE_RENAME", False)
    monkeypatch.setattr(Path, "unlink", failing_once)

    with pytest.raises(PermissionError):
        library_rename._move_without_replacing(source, target)

    assert source.read_bytes() == b"original"
    assert not target.exists()


def test_two_books_differing_only_by_case_conflict_on_a_case_insensitive_folder(
    tmp_path: Path, monkeypatch
) -> None:
    folder = tmp_path / "library"
    folder.mkdir()
    _epub(folder / "first.epub", title="Book")
    _epub(folder / "second.epub", title="book")
    monkeypatch.setattr(library_rename, "_ignores_case", lambda _folder: True)

    plan = plan_renames(folder, template="{title}")

    assert [item.status for item in plan] == [RenameStatus.CONFLICT, RenameStatus.CONFLICT]


def test_case_sensitivity_comes_from_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "Library"
    folder.mkdir()
    # The probe compares the folder with its own name in the other case, so it answers
    # from the filesystem rather than the platform.
    assert isinstance(library_rename._ignores_case(folder), bool)


def test_only_the_author_goes_into_the_name(tmp_path: Path) -> None:
    """Illustrators and translators are creators too, and would take the author's place."""
    opf = _opf(title="The Tombs of Atuan").replace(
        "<dc:creator>Ursula K. Le Guin</dc:creator>",
        '<dc:creator opf:role="ill">Pauline Baynes</dc:creator>'
        '<dc:creator opf:role="aut">Ursula K. Le Guin</dc:creator>'
        '<dc:creator opf:role="trl">Someone Else</dc:creator>',
    )
    source = _write_epub(tmp_path / "book.epub", opf)

    metadata = read_embedded_metadata(source)

    assert metadata is not None
    assert metadata.authors == ("Ursula K. Le Guin",)


def test_creator_without_a_role_is_still_an_author(tmp_path: Path) -> None:
    source = _epub(tmp_path / "book.epub")

    metadata = read_embedded_metadata(source)

    assert metadata is not None
    assert metadata.authors == ("Ursula K. Le Guin",)


def _epub_with_a_broken_lzma_entry(path: Path) -> Path:
    """An EPUB whose ``content.opf`` is LZMA-compressed, with its payload corrupted."""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", CONTAINER_XML, compress_type=zipfile.ZIP_STORED)
        archive.writestr("OEBPS/content.opf", _opf(title="LZMA"), compress_type=zipfile.ZIP_LZMA)

    raw = bytearray(path.read_bytes())
    header = raw.rindex(b"PK\x03\x04")
    name_length = int.from_bytes(raw[header + 26 : header + 28], "little")
    extra_length = int.from_bytes(raw[header + 28 : header + 30], "little")
    payload = header + 30 + name_length + extra_length
    for offset in range(payload + 8, payload + 20):
        raw[offset] ^= 0xFF
    path.write_bytes(bytes(raw))
    return path


def test_a_damaged_archive_is_reported_rather_than_raising(tmp_path: Path, monkeypatch) -> None:
    source = _epub(tmp_path / "book.epub")

    def broken(_path):
        raise zlib.error("invalid distance too far back")

    monkeypatch.setattr(library_rename, "_epub_metadata", broken)

    assert read_embedded_metadata(source) is None


def test_a_damaged_lzma_entry_is_reported_rather_than_raising(tmp_path: Path) -> None:
    source = _epub_with_a_broken_lzma_entry(tmp_path / "book.epub")

    assert read_embedded_metadata(source) is None


def test_an_fb2_with_an_unknown_encoding_is_reported_rather_than_raising(tmp_path: Path) -> None:
    source = tmp_path / "book.fb2"
    source.write_bytes(
        b'<?xml version="1.0" encoding="x-unknown-charset"?>\n'
        b"<FictionBook><description><title-info>"
        b"<book-title>The Farthest Shore</book-title>"
        b"</title-info></description></FictionBook>"
    )

    assert read_embedded_metadata(source) is None


def test_the_files_it_cannot_read_do_not_stop_the_rest_of_the_folder(tmp_path: Path) -> None:
    _epub(tmp_path / "good.epub")
    _epub_with_a_broken_lzma_entry(tmp_path / "broken-lzma.epub")
    (tmp_path / "unknown-encoding.fb2").write_bytes(
        b'<?xml version="1.0" encoding="x-unknown-charset"?>\n'
        b"<FictionBook><description><title-info>"
        b"<book-title>Somewhere</book-title>"
        b"</title-info></description></FictionBook>"
    )

    plan = plan_renames(tmp_path, template="{Title}")

    statuses = {item.source.name: item.status for item in plan}
    assert statuses == {
        "broken-lzma.epub": RenameStatus.UNREADABLE,
        "good.epub": RenameStatus.RENAME,
        "unknown-encoding.fb2": RenameStatus.UNREADABLE,
    }


def test_a_folder_that_cannot_be_listed_is_an_error(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "library"
    folder.mkdir()
    original = Path.iterdir

    def refuse(self):
        if self == folder:
            raise PermissionError(13, "denied", str(self))
        return original(self)

    monkeypatch.setattr(Path, "iterdir", refuse)

    with pytest.raises(OSError):
        plan_renames(folder, template="{title}")


def test_preview_shows_where_the_file_lands(tmp_path: Path) -> None:
    """In organize mode the file also moves into folders, so the name alone is not enough."""
    item = PlannedRename(
        tmp_path / "book.epub",
        tmp_path / "Ursula K. Le Guin" / "Earthsea" / "A Wizard of Earthsea.epub",
        RenameStatus.RENAME,
    )

    shown = item.as_dict(tmp_path)

    assert shown["target"] == "Ursula K. Le Guin/Earthsea/A Wizard of Earthsea.epub"
    assert shown["source"] == "book.epub"


def test_move_does_not_fall_back_to_a_rename_that_could_replace(
    tmp_path: Path, monkeypatch
) -> None:
    """Without hard links the file is left alone: a checked rename still leaves a gap."""
    source = tmp_path / "book.epub"
    source.write_bytes(b"original")
    target = tmp_path / "Named.epub"

    def no_hard_links(*args, **kwargs):
        raise PermissionError(1, "operation not permitted")

    monkeypatch.setattr(library_rename, "_NO_REPLACE_RENAME", False)
    monkeypatch.setattr(library_rename.os, "link", no_hard_links)

    with pytest.raises(OSError, match="no hard link"):
        library_rename._move_without_replacing(source, target)

    assert source.read_bytes() == b"original"
    assert not target.exists()


def test_apply_reports_the_file_and_leaves_it_when_hard_links_are_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    _epub(tmp_path / "book.epub")

    def no_hard_links(*args, **kwargs):
        raise PermissionError(1, "operation not permitted")

    monkeypatch.setattr(library_rename, "_NO_REPLACE_RENAME", False)
    monkeypatch.setattr(library_rename.os, "link", no_hard_links)

    results = apply_renames(tmp_path, template="{Title}")

    assert [item.status for item in results] == [RenameStatus.CONFLICT]
    assert "no hard link" in results[0].detail
    assert (tmp_path / "book.epub").exists()
    assert not (tmp_path / "The Tombs of Atuan.epub").exists()


def test_rename_is_one_no_replace_step_where_the_platform_has_one(
    tmp_path: Path, monkeypatch
) -> None:
    """Windows renames in one go, so nothing is linked and nothing is unlinked after."""
    source = tmp_path / "book.epub"
    source.write_bytes(b"original")
    target = tmp_path / "Named.epub"

    def no_links(*args, **kwargs):
        raise AssertionError("a platform with a no-replace rename must not hard link")

    monkeypatch.setattr(library_rename, "_NO_REPLACE_RENAME", True)
    monkeypatch.setattr(library_rename.os, "link", no_links)

    library_rename._move_without_replacing(source, target)

    assert not source.exists()
    assert target.read_bytes() == b"original"


def test_a_source_replaced_while_it_was_linked_is_not_unlinked(tmp_path: Path, monkeypatch) -> None:
    """The link holds our file; unlinked blindly, it would delete the writer's copy."""
    source = tmp_path / "book.epub"
    source.write_bytes(b"the book that was read")
    target = tmp_path / "Named.epub"
    real_link = os.link

    def link_then_replace(src, dst, *args, **kwargs):
        real_link(src, dst, *args, **kwargs)
        replacement = Path(str(src)).with_name("incoming.epub")
        replacement.write_bytes(b"a download that landed on top")
        os.replace(replacement, src)

    monkeypatch.setattr(library_rename, "_NO_REPLACE_RENAME", False)
    monkeypatch.setattr(library_rename.os, "link", link_then_replace)

    with pytest.raises(library_rename.LeftoverLinkError, match="replaced") as caught:
        library_rename._move_without_replacing(source, target)

    assert "taken back" in str(caught.value)
    assert source.read_bytes() == b"a download that landed on top"
    assert not target.exists()


def test_a_link_that_cannot_be_taken_back_is_reported_with_the_name_it_left(
    tmp_path: Path, monkeypatch
) -> None:
    """Both unlinks failing leaves the file under two names: say which one was left."""
    source = tmp_path / "book.epub"
    source.write_bytes(b"original")
    target = tmp_path / "Named.epub"

    def never(self, missing_ok: bool = False):
        raise PermissionError(13, "denied", str(self))

    monkeypatch.setattr(library_rename, "_NO_REPLACE_RENAME", False)
    monkeypatch.setattr(Path, "unlink", never)

    with pytest.raises(library_rename.LeftoverLinkError) as caught:
        library_rename._move_without_replacing(source, target)

    assert str(target) in str(caught.value)
    assert isinstance(caught.value.__cause__, PermissionError)


def test_containment_is_checked_before_any_destination_folder_is_created(
    tmp_path: Path, monkeypatch
) -> None:
    """A subfolder that leads out must not get its children created before the refusal."""
    folder = tmp_path / "library"
    folder.mkdir()
    source = folder / "book.epub"
    source.write_bytes(b"original")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    target = outside / "Author" / "Series" / "Named.epub"
    monkeypatch.setattr(
        library_rename,
        "plan_renames",
        lambda *args, **kwargs: [PlannedRename(source, target, RenameStatus.RENAME)],
    )

    result = apply_renames(folder, template="{title}")

    assert result[0].status is RenameStatus.CONFLICT
    assert not outside.joinpath("Author").exists()
    assert source.read_bytes() == b"original"


def test_epub3_role_refinement_keeps_the_illustrator_out_of_the_name(tmp_path: Path) -> None:
    """OPF 3 states the role beside the creator; reading only OPF 2 puts the illustrator in."""
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        "    <dc:title>The Tombs of Atuan</dc:title>\n"
        '    <dc:creator id="ill1">Pauline Baynes</dc:creator>\n'
        '    <dc:creator id="aut1">Ursula K. Le Guin</dc:creator>\n'
        "    <dc:language>en</dc:language>\n"
        "    <dc:date>1974-04-01</dc:date>\n"
        '    <meta refines="#ill1" property="role" scheme="marc:relators">ill</meta>\n'
        '    <meta refines="#aut1" property="role" scheme="marc:relators">aut</meta>\n'
        "  </metadata>\n"
        "</package>\n"
    )
    source = _write_epub(tmp_path / "book.epub", opf)

    metadata = read_embedded_metadata(source)

    assert metadata is not None
    assert metadata.authors == ("Ursula K. Le Guin",)


def _link_dir(target: Path, link: Path) -> None:
    """A directory symlink, or a skip: Windows refuses links without the privilege."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"this machine cannot create directory symlinks: {exc}")


def test_a_symlinked_book_is_reported_and_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    real = _epub(outside / "book.epub")
    folder = tmp_path / "library"
    folder.mkdir()
    try:
        (folder / "link.epub").symlink_to(real)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"this machine cannot create file symlinks: {exc}")

    plan = plan_renames(folder, template="{Title}")

    assert [(item.source.name, item.status) for item in plan] == [
        ("link.epub", RenameStatus.UNREADABLE)
    ]
    assert plan[0].detail == "a symlink, not followed"
    assert (outside / "book.epub").exists()


def test_plan_refuses_a_destination_that_leads_out_through_a_linked_subfolder(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "library"
    folder.mkdir()
    _epub(folder / "book.epub")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _link_dir(outside, folder / "Ursula K. Le Guin")

    plan = plan_renames(folder, template="{Author}/{Title} ({Year})")

    assert [item.status for item in plan] == [RenameStatus.CONFLICT]
    assert "outside this folder" in plan[0].detail
    assert not list(outside.iterdir())


def test_apply_checks_the_destination_even_when_the_plan_says_yes(
    tmp_path: Path, monkeypatch
) -> None:
    """A subfolder swapped for a link after the preview must not be written through."""
    folder = tmp_path / "library"
    folder.mkdir()
    source = folder / "book.epub"
    source.write_bytes(b"original")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    target = outside / "Named.epub"
    monkeypatch.setattr(
        library_rename,
        "plan_renames",
        lambda *args, **kwargs: [PlannedRename(source, target, RenameStatus.RENAME)],
    )

    result = apply_renames(folder, template="{title}")

    assert result[0].status is RenameStatus.CONFLICT
    assert "outside this folder" in result[0].detail
    assert source.read_bytes() == b"original"
    assert not target.exists()


def test_outside_the_folder_answers_for_paths_that_do_not_exist_yet(tmp_path: Path) -> None:
    folder = tmp_path / "library"
    folder.mkdir()

    inside = library_rename._outside_the_folder(folder, folder / "a" / "b" / "c.epub")
    outside = library_rename._outside_the_folder(folder, tmp_path / "other" / "c.epub")

    assert inside is None
    # The nearest folder that exists is what decides where the file would land.
    assert outside == tmp_path.resolve()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
