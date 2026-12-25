"""One-off renaming of files already sitting in a library folder.

Shelfmark applies the naming template when it delivers a download, from the metadata
the release search found for that book. Files that were downloaded (or organised) by
something else were never given a template to apply, and the app keeps no index of a
library it did not write, so this module reads the metadata that is already inside the
files instead: the ``content.opf`` of an EPUB, the ``title-info`` block of an FB2.

Scope is deliberately one action on one folder: read what is embedded, render the
configured template, report what would move where, and move it only when asked. Nothing
is tracked afterwards and nothing is renamed that cannot be read -- a file whose
metadata is missing or unreadable is reported and left alone, because guessing a title
from a filename would produce a wrong name and the original would already be gone.

The template is the one the user already configured for downloads (see
``resolve_template``), so a library ends up named the way new arrivals are.
"""

from __future__ import annotations

import lzma
import os
import re
import zipfile
import zlib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from defusedxml import ElementTree

from shelfmark.core.logger import setup_logger
from shelfmark.core.naming import (
    derive_primary_title,
    normalize_language_code,
    parse_naming_template,
    sanitize_filename,
)

if TYPE_CHECKING:
    # defusedxml parses into the stdlib Element type but does not re-export it.
    from xml.etree.ElementTree import Element

logger = setup_logger(__name__)

# Metadata is read from these containers. Anything else (MOBI, AZW3, PDF, CBZ) has the
# title in a binary record this module cannot parse without a new dependency, so the
# file is reported as unreadable rather than renamed from its filename.
READABLE_SUFFIXES = frozenset({".epub", ".fb2"})

# The container document names the OPF package inside the EPUB. That file and an FB2's
# title-info are read by local name, because the namespaces differ between OPF 2, OPF 3
# and FB2 and the values needed from them do not.
_CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"


class RenameStatus(StrEnum):
    """What the planner decided for one file."""

    RENAME = "rename"  # target differs from the current name and nothing is in the way
    UNCHANGED = "unchanged"  # template renders the name the file already has
    CONFLICT = "conflict"  # another file in the folder, or an existing one, wants this name
    UNREADABLE = "unreadable"  # no embedded metadata, or the container could not be parsed


@dataclass(frozen=True)
class EmbeddedMetadata:
    """The template variables read out of one book file."""

    title: str = ""
    subtitle: str = ""
    authors: tuple[str, ...] = ()
    year: str = ""
    language: str = ""
    series: str = ""
    series_position: str = ""

    def template_metadata(self, *, original_name: str) -> dict[str, str]:
        """Render into the placeholder names ``parse_naming_template`` understands."""
        author = ", ".join(name for name in self.authors if name)
        return {
            "Author": author,
            "Title": self.title,
            "PrimaryTitle": derive_primary_title(self.title, self.subtitle),
            "Subtitle": self.subtitle,
            "Year": self.year,
            "Language": normalize_language_code(self.language),
            "Series": self.series,
            "SeriesPosition": self.series_position,
            "OriginalName": original_name,
        }


@dataclass(frozen=True)
class PlannedRename:
    """One file, where the template would put it, and whether that is allowed."""

    source: Path
    target: Path | None
    status: RenameStatus
    detail: str = ""

    def as_dict(self, root: Path | None = None) -> dict[str, str]:
        """The rename as the preview sends it.

        Both paths are given relative to ``root`` when one is passed: in organize mode
        the file also moves into subfolders, and a bare file name would hide where it
        lands.
        """

        def shown(path: Path | None) -> str:
            if path is None:
                return ""
            if root is not None:
                try:
                    return path.relative_to(root).as_posix()
                except ValueError:
                    return path.name
            return path.name

        return {
            "source": shown(self.source),
            "target": shown(self.target),
            "status": self.status.value,
            "detail": self.detail,
        }


def _is_author(node: Element, roles: dict[str, str]) -> bool:
    """Whether a creator is the author, rather than someone who worked on the book.

    Illustrators, translators and editors are listed as creators with a role. Naming a
    file after the illustrator is worse than leaving the year out, so a creator whose
    role is set to anything but ``aut`` is skipped. A creator with no role at all is
    taken to be an author, which is what most files do.

    OPF 2 states the role on the ``creator`` itself; OPF 3 states it beside the metadata
    as a refinement that points back at the creator's id, which is why the roles read
    from the package are passed in here.
    """
    for key, value in node.attrib.items():
        if key.rsplit("}", 1)[-1] == "role":
            return value.strip().lower() in ("aut", "")
    refined = roles.get((node.get("id") or "").strip())
    if refined is not None:
        return refined in ("aut", "")
    return True


def _clean(value: str | None) -> str:
    return " ".join(str(value or "").split())


def _local_name(element: Element) -> str:
    """The tag without its namespace: OPF 2, OPF 3 and FB2 all spell theirs differently."""
    return str(element.tag).rsplit("}", 1)[-1]


def _children(node: Element | None, name: str) -> list[Element]:
    if node is None:
        return []
    return [child for child in node if _local_name(child) == name]


def _first(node: Element | None, *path: str) -> Element | None:
    """First descendant following a path of local names, e.g. ``("description", "title-info")``."""
    current: Element | None = node
    for name in path:
        if current is None:
            return None
        matches = _children(current, name)
        current = matches[0] if matches else None
    return current


def _text(node: Element | None) -> str:
    return _clean(node.text) if node is not None else ""


def _epub_metadata(path: Path) -> EmbeddedMetadata | None:
    """Read the OPF package document out of an EPUB."""
    with zipfile.ZipFile(path) as archive:
        container = ElementTree.fromstring(archive.read("META-INF/container.xml"))
        rootfile = next(iter(container.iter(f"{{{_CONTAINER_NS}}}rootfile")), None)
        opf_path = rootfile.get("full-path") if rootfile is not None else None
        if not opf_path:
            return None

        package = ElementTree.fromstring(archive.read(opf_path))

    metadata = _first(package, "metadata")
    if metadata is None:
        return None

    def dc(tag: str) -> Element | None:
        return _first(metadata, tag)

    metas = _children(metadata, "meta")
    # OPF 3 keeps a creator's role in a refinement beside it: <meta refines="#id"
    # property="role" scheme="marc:relators">ill</meta>. Readers that only look at the
    # creator's own attributes (OPF 2) miss it and put the illustrator in {Author}.
    roles: dict[str, str] = {}
    for meta in metas:
        if _clean(meta.get("property")) != "role":
            continue
        refines = _clean(meta.get("refines"))
        if refines.startswith("#"):
            roles[refines[1:]] = _clean(meta.text).lower()

    authors = tuple(
        name
        for node in _children(metadata, "creator")
        if _is_author(node, roles)
        for name in (_text(node),)
        if name
    )
    year_match = re.search(r"\d{4}", _text(dc("date")))

    series = ""
    series_position = ""
    for meta in metas:
        name = meta.get("name") or ""
        if name == "calibre:series":
            series = _clean(meta.get("content"))
        elif name == "calibre:series_index":
            series_position = _clean(meta.get("content"))

    return EmbeddedMetadata(
        title=_text(dc("title")),
        subtitle=_text(dc("subtitle")),
        authors=authors,
        year=year_match.group(0) if year_match else "",
        language=_text(dc("language")),
        series=series,
        series_position=series_position,
    )


def _fb2_metadata(path: Path) -> EmbeddedMetadata | None:
    """Read the ``title-info`` block of an FB2 (a single XML file)."""
    root = ElementTree.parse(path).getroot()
    info = _first(root, "description", "title-info")
    if info is None:
        return None

    authors = []
    for author in _children(info, "author"):
        parts = [_text(_first(author, tag)) for tag in ("first-name", "middle-name", "last-name")]
        name = " ".join(part for part in parts if part)
        if name:
            authors.append(name)

    sequence = _first(info, "sequence")
    year_match = re.search(r"\d{4}", _text(_first(info, "date")))

    return EmbeddedMetadata(
        title=_text(_first(info, "book-title")),
        subtitle=_text(_first(info, "subtitle")),
        authors=tuple(authors),
        year=year_match.group(0) if year_match else "",
        language=_text(_first(root, "description", "publish-info", "lang"))
        or _text(_first(info, "lang")),
        series=_clean(sequence.get("name")) if sequence is not None else "",
        series_position=_clean(sequence.get("number")) if sequence is not None else "",
    )


def read_embedded_metadata(path: Path) -> EmbeddedMetadata | None:
    """Read the metadata inside a book file, or None when there is none to read.

    A damaged file is not an error worth stopping the whole folder for: it is logged
    and reported as unreadable, so the rest of the folder can still be renamed.
    """
    suffix = path.suffix.lower()
    reader = {".epub": _epub_metadata, ".fb2": _fb2_metadata}.get(suffix)
    if reader is None:
        return None

    try:
        metadata = reader(path)
    except (
        ElementTree.ParseError,
        LookupError,
        NotImplementedError,
        OSError,
        RuntimeError,
        ValueError,
        lzma.LZMAError,
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        # zipfile lets a damaged entry surface as zlib.error, lzma.LZMAError, RuntimeError
        # or NotImplementedError depending on where it breaks; all of them mean the same
        # thing here -- this file cannot be read. LookupError is what expat raises for an
        # FB2 whose header names an encoding it does not know (and covers KeyError).
        logger.warning("Could not read metadata from %s: %s", path, exc)
        return None

    if metadata is None or not metadata.title:
        return None
    return metadata


def resolve_template() -> str:
    """The template a rename should apply: the configured one for how files are stored.

    An organise mode puts each book in its own folder, so a library built under it is
    renamed with the organise template and the files move into folders with it. Every
    other mode names the file and leaves it where it is.
    """
    from shelfmark.download.postprocess.policy import get_file_organization, get_template

    mode = get_file_organization(is_audiobook=False)
    organization_mode = "organize" if mode == "organize" else "rename"
    return get_template(is_audiobook=False, organization_mode=organization_mode)


def resolve_word_separator() -> str:
    """The configured word separator, shared with downloads so names stay consistent."""
    from shelfmark.download.postprocess.policy import get_word_separator

    return get_word_separator()


def _candidate_files(folder: Path) -> list[Path]:
    """Files directly in the folder, in a stable order, skipping dotfiles.

    Symlinks are returned as well and sorted out by the caller: ``iterdir`` would follow
    them, and a link can point at a file anywhere on the disk.
    """
    try:
        entries = sorted(folder.iterdir())
    except OSError as exc:
        # Reporting an empty folder here would tell the admin their books are gone when
        # the truth is that we could not look. The caller answers with an error.
        logger.warning("Could not list %s: %s", folder, exc)
        raise
    candidates: list[Path] = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir():
            # Also true for a link to a folder, which is not a book either way.
            continue
        if entry.is_symlink() or entry.is_file():
            candidates.append(entry)
    return candidates


def _outside_the_folder(folder: Path, target: Path) -> Path | None:
    """Where ``target`` really lands, when that is not ``folder`` or below it.

    ``folder`` is already resolved. The target itself usually does not exist yet -- an
    organize template creates its subfolders -- so the nearest existing ancestor is the
    one that is resolved: a subfolder that is a link, or a parent reached through one,
    would put the file outside the folder the admin picked even though the name rendered
    inside it.
    """
    probe = target.parent
    while True:
        try:
            resolved = probe.resolve(strict=True)
        except OSError:
            # Not there yet: the next one up is what will decide where it lands.
            if probe.parent == probe:
                return None
            probe = probe.parent
            continue
        return None if (resolved == folder or folder in resolved.parents) else resolved


def _ignores_case(folder: Path) -> bool:
    """True when two names that differ only by case are the same file in this folder.

    The planner groups targets to spot two books rendering the same name, and the
    grouping has to match the filesystem: on a case-insensitive one ``Book`` and ``book``
    are one file and the pair belongs in the preview as a conflict, not in apply as
    "the target appeared". Casefolding everywhere would reject two distinct books on a
    case-sensitive filesystem, so the folder is asked rather than the platform.
    """
    swapped = folder.name.swapcase()
    if not swapped or swapped == folder.name:
        return os.name == "nt"
    try:
        return folder.stat().st_ino == folder.with_name(swapped).stat().st_ino
    except OSError:
        return os.name == "nt"


def plan_renames(
    folder: Path,
    *,
    template: str,
    word_separator: str = " ",
) -> list[PlannedRename]:
    """Work out, without touching the filesystem, where each file in ``folder`` goes.

    Collisions are decided across the whole folder before anything is reported as
    renamable: two books whose metadata renders the same name, and a target another
    file already occupies, both become ``CONFLICT`` instead of one silently replacing
    the other.
    """
    folder = Path(folder).resolve()
    plan: list[PlannedRename] = []
    wanted: dict[str, list[Path]] = {}
    ignores_case = _ignores_case(folder)

    for source in _candidate_files(folder):
        if source.is_symlink():
            # Renaming a link renames the link, not the book, and reading through it
            # reads a file that may sit anywhere on the disk.
            plan.append(
                PlannedRename(source, None, RenameStatus.UNREADABLE, "a symlink, not followed")
            )
            continue

        metadata = read_embedded_metadata(source)
        if metadata is None:
            detail = (
                "no embedded metadata to rename from"
                if source.suffix.lower() in READABLE_SUFFIXES
                else f"{source.suffix.lower() or 'no extension'} carries no embedded metadata"
            )
            plan.append(PlannedRename(source, None, RenameStatus.UNREADABLE, detail))
            continue

        relative = parse_naming_template(
            template,
            metadata.template_metadata(original_name=source.stem),
            allow_path_separators=True,
            word_separator=word_separator,
        )
        if not relative:
            plan.append(
                PlannedRename(
                    source, None, RenameStatus.UNREADABLE, "template rendered an empty name"
                )
            )
            continue

        # A template is user text: keep the result inside the folder being renamed.
        parts = [sanitize_filename(part) for part in relative.split("/") if part.strip()]
        parts = [part for part in parts if part and part not in (".", "..")]
        if not parts:
            plan.append(
                PlannedRename(
                    source, None, RenameStatus.UNREADABLE, "template rendered an empty name"
                )
            )
            continue

        target = folder.joinpath(*parts[:-1], f"{parts[-1]}{source.suffix.lower()}")
        if target == source:
            plan.append(PlannedRename(source, target, RenameStatus.UNCHANGED))
            continue

        outside = _outside_the_folder(folder, target)
        if outside is not None:
            plan.append(
                PlannedRename(
                    source,
                    target,
                    RenameStatus.CONFLICT,
                    f"the destination resolves outside this folder, to {outside}",
                )
            )
            continue

        wanted.setdefault(_target_key(target, ignores_case), []).append(source)
        plan.append(PlannedRename(source, target, RenameStatus.RENAME))

    return _mark_collisions(plan, wanted, ignores_case)


def _target_key(target: Path, ignores_case: bool) -> str:
    """The name two files have to be compared on, given what the filesystem does."""
    return str(target).casefold() if ignores_case else str(target)


def _mark_collisions(
    plan: list[PlannedRename], wanted: dict[str, list[Path]], ignores_case: bool
) -> list[PlannedRename]:
    """Turn a planned rename into a conflict when its target is taken."""
    resolved: list[PlannedRename] = []
    for item in plan:
        if item.status is not RenameStatus.RENAME or item.target is None:
            resolved.append(item)
            continue

        sharers = wanted.get(_target_key(item.target, ignores_case), [])
        if len(sharers) > 1:
            resolved.append(
                PlannedRename(
                    item.source,
                    item.target,
                    RenameStatus.CONFLICT,
                    "another file in this folder renders the same name",
                )
            )
            continue

        if item.target.exists() and item.target != item.source:
            resolved.append(
                PlannedRename(
                    item.source,
                    item.target,
                    RenameStatus.CONFLICT,
                    "a file already has this name",
                )
            )
            continue

        resolved.append(item)

    return resolved


class LeftoverLinkError(OSError):
    """The move left the file under both names, and the file it came from was not removed.

    Raised only when the link was made, the source could not be unlinked, and taking the
    link back failed too. Both names then point at the same bytes, and whoever retries
    has to be told which name was left behind instead of reading "rename failed".
    """


# Windows renames through MoveFileEx without REPLACE_EXISTING: one step, refused when the
# target is taken, and nothing to unlink afterwards. Everywhere else rename() replaces the
# destination, so the move has to be built from a hard link. Read once, at import, so the
# link path can be exercised from a test on a machine that would otherwise take the other.
_NO_REPLACE_RENAME = os.name == "nt"


def _move_without_replacing(source: Path, target: Path) -> None:
    """Move ``source`` to ``target``, refusing to overwrite a file that appeared since.

    The plan is built from what is on disk, but the move happens later: a download, a
    copy, or a second apply can create the destination in between. ``Path.rename``
    replaces the destination on POSIX, so the arriving file would be gone and the call
    would still report success.

    Where the platform has one, the move is a single no-replace step: Windows renames
    with ``MoveFileEx`` and refuses an existing target, so there is neither a window at
    the destination nor a separate unlink that could delete a file which replaced the
    source. Elsewhere ``os.link`` creates the new name atomically and fails with
    ``FileExistsError`` if the name is taken; the source is unlinked only after that,
    and only if it still is the file that was linked.

    A filesystem without hard links has no atomic move left: checking for the target and
    then renaming still leaves the gap between the two calls open, and the guide promises
    that nothing on disk is overwritten. Such a file is reported and left alone.
    """
    if _NO_REPLACE_RENAME:
        source.rename(target)
        return

    linked = os.lstat(source)
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except (OSError, NotImplementedError) as exc:
        raise OSError(
            f"cannot move {source.name} without replacing: no hard link here ({exc})"
        ) from exc

    # The new name is in place and holds the file that was linked. If the old name now
    # names something else, a writer replaced the file in between and unlinking it would
    # delete their copy while the destination keeps ours, reported as a success.
    try:
        current = os.lstat(source)
    except OSError:
        current = None
    if current is None or (current.st_dev, current.st_ino) != (linked.st_dev, linked.st_ino):
        try:
            target.unlink()
        except OSError:
            logger.warning("Could not take back the link at %s", target)
            raise LeftoverLinkError(
                f"{source.name} was replaced while it was being moved; "
                f"the copy that was linked is still at {target}"
            ) from None
        raise LeftoverLinkError(
            f"{source.name} was replaced while it was being moved; "
            f"the copy that was linked was taken back from {target}"
        ) from None

    try:
        source.unlink()
    except OSError as source_error:
        # The new name is in place but the old one could not be removed -- a writable
        # subdirectory under a read-only source folder does it. Two names for one file
        # is worse than the rename not happening, so the link is taken back.
        try:
            target.unlink()
        except OSError:
            raise LeftoverLinkError(
                f"{source.name} and {target} are now the same file and "
                f"{target} could not be removed"
            ) from source_error
        raise


def apply_renames(
    folder: Path,
    *,
    template: str,
    word_separator: str = " ",
) -> list[PlannedRename]:
    """Plan again from what is on disk now, then perform the renames that are allowed.

    The plan is rebuilt here rather than taken from the caller: the folder may have
    changed between the preview and the confirmation, and a path from the request must
    never be the thing that gets moved. Each item comes back with the status it ended
    with -- ``RENAME`` means it moved, ``CONFLICT`` that it was left alone.
    """
    planned = plan_renames(folder, template=template, word_separator=word_separator)
    root = Path(folder).resolve()
    done: list[PlannedRename] = []

    for item in planned:
        if item.status is not RenameStatus.RENAME or item.target is None:
            done.append(item)
            continue

        try:
            # Checked before the destination folders are created: if a subfolder has just
            # become a link, mkdir would build the rest of the path outside the folder and
            # leave it there even though the move is refused.
            outside = _outside_the_folder(root, item.target)
            if outside is None:
                item.target.parent.mkdir(parents=True, exist_ok=True)
                # And again through the folders that now exist: the first call could not
                # resolve a path that was not there yet.
                outside = _outside_the_folder(root, item.target)
            if outside is not None:
                logger.warning(
                    "Left %s alone: %s resolves outside the folder to %s",
                    item.source.name,
                    item.target,
                    outside,
                )
                done.append(
                    PlannedRename(
                        item.source,
                        item.target,
                        RenameStatus.CONFLICT,
                        f"the destination resolves outside this folder, to {outside}",
                    )
                )
                continue
            _move_without_replacing(item.source, item.target)
        except FileExistsError:
            # Something landed on the target between the plan and the move. Leaving the
            # file alone is the only safe answer: renaming over it would destroy it and
            # still look like a success.
            logger.warning(
                "Left %s alone: %s appeared while applying", item.source.name, item.target
            )
            done.append(
                PlannedRename(
                    item.source,
                    item.target,
                    RenameStatus.CONFLICT,
                    "the target appeared while the rename was being applied",
                )
            )
            continue
        except OSError as exc:
            logger.warning("Could not rename %s to %s: %s", item.source, item.target, exc)
            done.append(
                PlannedRename(
                    item.source, item.target, RenameStatus.CONFLICT, f"rename failed: {exc}"
                )
            )
            continue

        logger.info("Renamed %s -> %s", item.source.name, item.target)
        done.append(item)

    return done


def summarise(items: list[PlannedRename]) -> dict[str, int]:
    """Count how many files fall into each status, for the preview header."""
    counts = {status.value: 0 for status in RenameStatus}
    for item in items:
        counts[item.status.value] += 1
    return counts


__all__ = [
    "EmbeddedMetadata",
    "PlannedRename",
    "RenameStatus",
    "apply_renames",
    "plan_renames",
    "read_embedded_metadata",
    "resolve_template",
    "resolve_word_separator",
    "summarise",
]
