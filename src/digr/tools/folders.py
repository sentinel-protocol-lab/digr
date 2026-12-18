"""move_folder: move a whole folder, renaming it on the way, or rename it where it is.

The file tools refuse folders, because everything inside would go with them
and no preview of theirs lists that. This tool is built for it:

- some folders are always refused (a library, the top of a drive, the home
  folder, an app, a shortcut, a destination inside the folder itself);
- a taken name stops it: a folder is never numbered, merged or replaced;
- the preview counts and lists what is inside, and its code stands for every
  file and folder in there. If anything is added, removed or changed after the
  preview, nothing moves and a new preview comes back;
- the move is recorded before it happens, so undo_change can put it back.
"""

import errno
import os
from dataclasses import dataclass, field
from pathlib import Path

from ._rename_log import FOLDER_MOVE, FOLDER_RENAME, HistoryError, begin_change, finish_change
from ._shared import (
    _PROGRAM_FOLDER_VARIABLES,
    _PROGRAM_FOLDERS,
    SAMPLE_SUFFIXES,
    _name_key,
    check_destination,
    get_libraries,
    installed_program,
    is_junk_path,
    is_leftover,
    is_plain_name,
    same_drive,
    same_folder,
    save_preview,
    why_not_approved,
)
from .organize import PROJECTS_LINE, _name_list, _turned_down

# The most folders listed inside a preview. The totals always cover everything.
FOLDERS_LISTED = 40

# Finder rewrites this file whenever someone opens the folder, so it moves with
# the folder but is left out of what a yes covers and of the counts.
FINDER_FILE = ".DS_Store"


@dataclass
class Contents:
    """Everything inside a folder, as a preview shows it and a yes covers it."""

    # (path inside, kind, and what tells one version from another), sorted.
    entries: tuple = ()
    folders: int = 0
    samples: int = 0
    others: int = 0
    size: int = 0
    # (path inside, samples, other files) for each folder, the folder itself first.
    by_folder: list[tuple[str, int, int]] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)

    @property
    def files(self) -> int:
        return self.samples + self.others


def read_contents(folder: Path) -> Contents:
    """Walk ``folder`` and note every file, folder and shortcut inside.

    Shortcuts are noted as shortcuts, never followed: they move as they are.
    """
    contents = Contents()
    entries: list[tuple] = []

    def unreadable(error: OSError) -> None:
        contents.unreadable.append(str(error.filename or error))

    for dirpath, dirnames, filenames in os.walk(folder, onerror=unreadable):
        dirnames.sort()
        here = Path(dirpath)
        inside = os.path.relpath(dirpath, folder)
        if inside != ".":
            contents.folders += 1
            entries.append((Path(inside).as_posix(), "folder"))
        samples = others = 0
        # A shortcut to a folder is listed with the folders but not walked into.
        names = sorted(filenames) + [d for d in dirnames if os.path.islink(here / d)]
        for name in names:
            path = here / name
            relative = Path(inside, name).as_posix() if inside != "." else name
            try:
                info = os.lstat(path)
            except OSError:
                contents.unreadable.append(str(path))
                continue
            if os.path.islink(path):
                try:
                    entries.append((relative, "shortcut", os.readlink(path)))
                except OSError:
                    contents.unreadable.append(str(path))
                    continue
            elif name != FINDER_FILE:
                entries.append((relative, "file", info.st_size, info.st_mtime_ns))
                contents.size += info.st_size
            if name == FINDER_FILE:
                continue
            if Path(name).suffix.lower() in SAMPLE_SUFFIXES and not is_junk_path(path):
                samples += 1
            else:
                others += 1
        contents.samples += samples
        contents.others += others
        contents.by_folder.append((Path(inside).as_posix(), samples, others))
    contents.entries = tuple(sorted(entries))
    return contents


def human_size(size: int) -> str:
    """A size the way a person reads it: 7.8 GB."""
    if size < 1000:
        return f"{size:,} bytes"
    amount = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        amount /= 1000
        if amount < 1000 or unit == "TB":
            return f"{amount:.1f} {unit}"
    return f"{size:,} bytes"


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _within(inner: Path, outer: Path) -> bool:
    """True when ``inner`` is ``outer`` or somewhere inside it, on the disk."""
    one, two = _name_key(_real(inner)), _name_key(_real(outer))
    return one == two or one.startswith(two.rstrip(os.sep) + os.sep)


def refusal(folder: Path, target: Path) -> str:
    """Why this folder may never be moved there, or ""."""
    if os.path.islink(folder):
        return "it is a shortcut to a folder, not the folder itself"
    real = _real(folder)
    if real.parent == real or os.path.ismount(folder):
        return "it is the top of a drive"
    home = os.path.expanduser("~")
    if os.path.isabs(home) and _within(Path(home), folder):
        return "it is the home folder, or holds it"
    for name, library in get_libraries().items():
        if _within(library, folder):
            return f"it is the library '{name}', or holds it"
    if folder.suffix.lower() == ".app":
        return "it is an app"
    program = installed_program(folder / "x")
    if program and same_folder(Path(program), folder):
        return "it is an installed program's own folder"
    roots = [Path(p) for p in _PROGRAM_FOLDERS]
    roots += [Path(os.environ[v]) for v in _PROGRAM_FOLDER_VARIABLES if os.environ.get(v)]
    if any(root.exists() and _within(root, folder) for root in roots):
        return "it holds the folder where programs are installed"
    if _within(target.parent, folder):
        return "the destination is inside the folder itself"
    return ""


def name_taken(folder: Path, target: Path) -> str:
    """Why the folder can't take ``target``'s name, or ""."""
    if not os.path.lexists(target):
        return ""
    # Only the capitals change: on most disks the name "taken" is the folder's own.
    if (
        not os.path.islink(target)
        and same_folder(folder, target)
        and _name_key(Path(target.name)) == _name_key(Path(folder.name))
    ):
        return ""
    return f"the name {target.name} is already taken in {target.parent}"


def _full_folder(text: str) -> tuple[Path | None, str]:
    """The folder the caller named, as a full path, or why not."""
    typed = text.strip()
    if typed == "~" or (typed[:1] == "~" and typed[1:2] in ("/", os.sep)):
        typed = os.path.expanduser("~") + typed[1:]
    if not typed or not os.path.isabs(typed):
        return None, (
            f"ERROR: '{text.strip() or '(empty)'}' is not a full folder path. Nothing was moved.\n"
            "Give the folder's full path, for example ~/Music/Drum Kits."
        )
    folder = Path(os.path.normpath(typed))
    if not os.path.lexists(folder):
        return None, f"ERROR: There is no folder at {folder}. Nothing was moved."
    if not os.path.isdir(folder):
        return None, (
            f"ERROR: {folder} is a file, not a folder. Nothing was moved.\n"
            "Move files with copy_samples (move=true)."
        )
    return folder, ""


def _bad_name(name: str) -> str:
    if not is_plain_name(name) or name in (".", "..") or name.startswith("."):
        return (
            f"ERROR: '{name}' can't be a folder name: it has a slash or a colon, or starts "
            "with a dot. Nothing was moved."
        )
    return ""


def _folder_lines(contents: Contents) -> str:
    rows = []
    for inside, samples, others in contents.by_folder:
        if inside == "." and not (samples or others):
            continue
        label = "(the folder itself)" if inside == "." else f"{inside}/"
        rows.append(f"  {label}: {samples} sample(s), {others} other file(s)")
    text = "".join(row + "\n" for row in rows[:FOLDERS_LISTED])
    if len(rows) > FOLDERS_LISTED:
        text += f"  ... and {len(rows) - FOLDERS_LISTED} more folder(s)\n"
    return text


def _preview(kind: str, folder: Path, target: Path, contents: Contents, same: bool) -> str:
    renaming = kind == FOLDER_RENAME
    text = f"PREVIEW -- {'RENAME' if renaming else 'MOVE'} A FOLDER and everything in it\n"
    text += f"   Now:   {folder}\n   After: {target}\n"
    if target.name != folder.name:
        text += f"   New name: {target.name}\n"
    text += (
        f"\nInside: {contents.folders} folder(s), {contents.samples} sample file(s), "
        f"{contents.others} other file(s), {human_size(contents.size)} in all\n"
    )
    text += _folder_lines(contents)
    if same:
        text += "\nSame drive: the folder is renamed in one step, so no file is copied.\n"
    program = installed_program(folder)
    if program:
        text += (
            f"\nWARNING: this folder is inside an installed program ({program}). Moving it "
            "can break the program, and any project that uses its files.\n"
        )
    if os.path.isdir(target.parent):
        leftovers = sorted(
            str(target.parent / n) for n in os.listdir(target.parent) if is_leftover(n)
        )
        text += _name_list(
            "Unfinished copies found in the destination, probably left when Digr was "
            "stopped part way. Digr never deletes them; they can be deleted by hand",
            leftovers,
        )
    text += "\n" + PROJECTS_LINE.format(
        these="samples in this folder", them="them", change="rename" if renaming else "move"
    ) + "\n"
    return text


def _what_is_approved(kind: str, folder: Path, target: Path) -> str:
    """What a folder preview's code stands for, apart from the contents.

    Not the folder's own date: it changes whenever anything inside is added
    or removed, Finder's own file included, and the contents cover that.
    """
    return f"{kind}|{folder}|{target}|{os.path.realpath(target.parent)}"


def _approval(kind: str, folder: Path, target: Path, contents: Contents) -> str:
    code = save_preview(_what_is_approved(kind, folder, target), [], contents.entries)
    verb = "rename" if kind == FOLDER_RENAME else "move"
    return (
        f"\nPreview code: {code}\n"
        "ACTION REQUIRED: Show the user this preview and ask for their go-ahead. Only after "
        f"they say yes, call again with the same folder, destination and new_name, "
        f"confirm=true and this preview_code to {verb} the folder."
    )


async def move_folder(
    folder: str,
    destination: str = "",
    new_name: str = "",
    confirm: bool = False,
    preview_code: str = "",
) -> str:
    """Move a whole folder and everything in it, rename it on the way, or rename it in place.

    folder is the folder's full path. destination is the folder to move it into; new_name
    gives it a new name. With a destination only, it keeps its name; with new_name only,
    it is renamed where it is.
    The first call returns a PREVIEW: what is inside (counted and listed), where it goes,
    and the preview_code. Show it to the user. Only after they say yes, call again with
    the same arguments, confirm=true and that preview_code. If anything inside changed
    since the preview, nothing moves and a new preview comes back.
    Never moved: a library or a folder holding one, the top of a drive, the home folder,
    an app or a program's own folder, a shortcut, or into the folder itself. If the name
    is taken, nothing moves: ask the user for another new_name. A folder is never merged
    or numbered. Undo with undo_change.
    """
    src, error = _full_folder(folder)
    if error:
        return error
    new_name = new_name.strip()
    if new_name and _bad_name(new_name):
        return _bad_name(new_name)

    if destination.strip():
        dest_dir, dest_error = check_destination(destination)
        if dest_error:
            return dest_error.replace("Nothing was copied or moved.", "Nothing was moved.")
        target = dest_dir / (new_name or src.name)
        kind = FOLDER_RENAME if same_folder(dest_dir, src.parent) else FOLDER_MOVE
    elif new_name:
        target = src.parent / new_name
        kind = FOLDER_RENAME
    else:
        return (
            "ERROR: Nothing to do. Give a destination to move the folder into, a new_name "
            "to rename it, or both."
        )
    if target == src:
        return f"Nothing to do: {src} already has that name in that place."

    why = refusal(src, target)
    if why:
        return f"NOT DONE: {src} can't be moved, because {why}. Nothing was moved."
    taken = name_taken(src, target)
    if taken:
        return (
            f"NOT DONE: {taken}. Nothing was moved. A folder is never merged into another, "
            "numbered or put in place of one.\nAsk the user for another name and pass it "
            "as new_name."
        )

    contents = read_contents(src)
    if contents.unreadable:
        return (
            f"NOT DONE: Digr could not read everything inside {src}, so it can't promise "
            "to move all of it. Nothing was moved." + _name_list("Could not be read", contents.unreadable)
        )
    same = same_drive(src.parent, target.parent)

    stop = ""
    if confirm:
        reason = why_not_approved(
            preview_code, _what_is_approved(kind, src, target), [], contents.entries
        )
        stop = _turned_down(reason, "moved")
    if not confirm or stop:
        return stop + _preview(kind, src, target, contents, same) + _approval(
            kind, src, target, contents
        )

    if not same:
        return (
            "NOT DONE: moving a folder to another drive is not possible yet. Nothing was moved."
        )
    return _rename_whole(kind, src, target, contents)


def _rename_whole(kind: str, src: Path, target: Path, contents: Contents) -> str:
    """Move or rename a folder on its own drive in one step."""
    # Asked again at the last moment: on macOS and Linux a rename replaces an
    # empty folder that has taken the name since the preview.
    taken = name_taken(src, target)
    if taken:
        return f"NOT DONE: {taken} since the preview. Nothing was moved."
    try:
        change_id = begin_change(kind, [(src, target)], files=contents.files)
    except HistoryError as e:
        return (
            f"NOT DONE: nothing was moved, because {e}. Without it the move could not be "
            "undone.\nCheck that Digr's settings folder can be written to, then ask again."
        )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, target)
    except OSError as e:
        finish_change(change_id, [])
        if e.errno == errno.EXDEV:
            return "NOT DONE: this turned out to be another drive. Nothing was moved."
        return f"NOT DONE: the folder could not be moved ({e.strerror or e}). Nothing was moved."
    done = "Renamed" if kind == FOLDER_RENAME else "Moved"
    return (
        f"{done} the folder {src}\n   to {target}\n"
        f"({contents.folders} folder(s) and {contents.files} file(s) inside.)\n"
        "\nTo put it back, call undo_change().\n"
    )
