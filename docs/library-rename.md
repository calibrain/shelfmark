# Rename an Existing Folder

Downloads are named by the template the moment they are delivered. A folder that was
filled some other way -- an old library, a bulk copy, files dropped in by hand -- has
whatever names it arrived with. **Rename a folder**, in the user menu for an admin,
applies your current template to those files too.

It reads the metadata that is already inside each file and builds the name from it, so
nothing is guessed from a filename and nothing is searched online.

## How it works

1. Open the user menu and choose **Rename a folder**.
2. Type the path as the container sees it, for example `/books/unsorted`.
3. Press **Check**. Nothing is moved: the list shows, file by file, the name it would
   get and what will be skipped.
4. Press **Rename N files** to do it.

The template used is the one your downloads use. With **File Organization** set to
organize, the path template is applied and files move into the folders it describes
(`Author/Title (Year)`). In the other modes the rename template is applied and each file
keeps its place in the folder.

## What is read

| Format | Where the metadata comes from |
| --- | --- |
| `.epub` | the package document (`content.opf`) inside the file |
| `.fb2` | the `title-info` block |

Title, authors, year, language, series and series position come from there, which is
what `{Author}`, `{Title}`, `{Year}`, `{Language}`, `{Series}` and `{SeriesPosition}`
need. `{OriginalName}` is the file's own name before the rename.

Every other format -- MOBI, AZW3, PDF, CBZ -- is listed as having no metadata and is
left untouched. Renaming those would mean reading a binary record, or falling back to
the filename, and a wrong name is worse than an unchanged one.

## Things it will not do

- **It does not go into subfolders.** Only the files directly in the folder you name are
  read, so point it at the folder that actually holds them.
- **It never overwrites.** If two books render the same name, or the name is already
  taken by another file, both are reported as skipped. A folder on a filesystem without
  hard links cannot be given that guarantee either, so the files there are reported and
  stay where they are.
- **It leaves links alone.** A symlink to a file in the folder is reported and not
  followed; a link to a folder is ignored like any other subfolder, and dotted names are
  skipped as usual. A destination that would land outside the folder -- through a subfolder
  that is a link -- is skipped instead of being written through.
- **It re-checks before moving.** The second call plans again from what is on disk, so a
  file added between the check and the rename is accounted for instead of being lost.
- **It does not lock the folder.** A name that is taken is refused and the folder is checked
  again before each move, but another program replacing a book, or swapping one of the
  destination folders for a link, in the very moment the move runs can slip past those checks.
  Point it at a folder nothing else is writing to.
- **It keeps no record.** Shelfmark does not track a library it did not write, so there
  is no undo here. Take a copy of the folder if you are unsure.
