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

On one drive a folder moves in one instant rename. To another drive it has to
be copied, which can take longer than the app waits for one reply, so it goes
in steps of about ``STEP_SECONDS``: Digr copies into a hidden "unfinished"
folder in the destination, stops between files when a step's time is up, says
how far it got, and carries on when called with the job code. The folder gets
its real name only when every file has arrived, and the originals are removed
only after that: only the files that were copied, each only if it is still the
version that was copied, then the folders left empty, deepest first. Nothing
is ever deleted with its contents in one go.
"""

import asyncio
import errno
import json
import ntpath
import os
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import _shared
from . import _rename_log
from ._rename_log import FOLDER_MOVE, FOLDER_RENAME, HistoryError, begin_change, finish_change
from ._shared import (
    _PROGRAM_FOLDER_VARIABLES,
    _PROGRAM_FOLDERS,
    PLAIN_FLUSH,
    SAMPLE_SUFFIXES,
    TEMP_PREFIX,
    _copy_whole,
    _name_key,
    check_destination,
    drive_missing,
    file_state,
    get_libraries,
    installed_program,
    is_junk_path,
    is_leftover,
    is_plain_name,
    rename_no_replace,
    same_drive,
    same_folder,
    save_preview,
    why_not_approved,
)
from ..platform_detect import default_config_dir
from .organize import (
    LEFTOVERS_HEADING,
    PROJECTS_LINE,
    WINDOWS_PATH_LIMIT,
    _name_list,
    _turned_down,
)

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
    # Folders inside with another drive mounted on them. Not walked into.
    mounts: list[str] = field(default_factory=list)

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
        here = Path(dirpath)
        for name in [d for d in dirnames if os.path.ismount(here / d)]:
            contents.mounts.append(str(here / name))
            dirnames.remove(name)
        dirnames.sort()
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


def _mounted(contents: Contents) -> str:
    """Why a folder with a drive mounted inside can't move: the move would
    copy or carry off another drive's files."""
    shown = ", ".join(contents.mounts[:3]) + (" ..." if len(contents.mounts) > 3 else "")
    return f"it has another drive mounted inside it ({shown})"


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


def _same_path(one: Path, two: Path) -> bool:
    """True when two paths are one place, however each was typed: asked of
    the disk when both are there, compared as real paths when not.

    When both are there the disk's answer is final: on a disk that tells
    capitals apart, "Kit" and "kit" are two folders.
    """
    if os.path.exists(one) and os.path.exists(two):
        return same_folder(one, two)
    return _name_key(_real(one)) == _name_key(_real(two))


def _is_move(source, target, src: Path, dest: Path) -> bool:
    """True when a saved ``source`` and ``target`` are this move's."""
    return (
        isinstance(source, str)
        and isinstance(target, str)
        and bool(source and target)
        and _same_path(Path(source), src)
        and _same_path(Path(target), dest)
    )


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
    # Folders the computer or Digr itself relies on. Folders inside them may
    # move, unless they hold Digr's settings.
    if _within(default_config_dir(), folder):
        return "it is Digr's own settings folder, or holds it"
    relied_on = []
    if _shared.ON_MAC and os.path.isabs(home):
        relied_on.append(("the Mac's Library folder", Path(home, "Library")))
    if _shared.ON_WINDOWS:
        # AppData first: it holds the other two, so each is named as itself.
        if os.path.isabs(home):
            relied_on.append(("Windows' AppData folder", Path(home, "AppData")))
        relied_on += [(f"Windows' {v} folder", Path(os.environ[v])) for v in ("APPDATA", "LOCALAPPDATA") if os.environ.get(v)]
    for name, place in relied_on:
        if _within(place, folder):
            return f"it is {name} ({place}), or holds it"
    # A copy: a step runs in a worker thread, and add_library may change the
    # libraries meanwhile.
    for name, library in list(get_libraries().items()):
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


def _preview(
    kind: str, folder: Path, target: Path, contents: Contents, same: bool, other_drive: str = ""
) -> str:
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
    else:
        text += other_drive
    text += _folder_warnings(folder, target, contents)
    program = installed_program(folder)
    if program:
        text += (
            f"\nWARNING: this folder is inside an installed program ({program}). Moving it "
            "can break the program, and any project that uses its files.\n"
        )
    if os.path.isdir(target.parent):
        own = _hidden(target).name
        try:
            names = os.listdir(target.parent)
        except OSError:
            # A folder Digr may write in but not list: no leftovers to point out.
            names = []
        leftovers = sorted(str(target.parent / n) for n in names if is_leftover(n) and n != own)
        text += _name_list(LEFTOVERS_HEADING, leftovers)
    text += "\n" + PROJECTS_LINE.format(
        these="samples in this folder", them="them", change="rename" if renaming else "move"
    ) + "\n"
    return text


def _folder_warnings(folder: Path, target: Path, contents: Contents) -> str:
    """What a folder preview must point out, as a file preview does: paths
    Windows may refuse, and shortcuts that will point nowhere after the move."""
    text = ""
    if _shared.ON_WINDOWS:
        long_paths = [
            str(target / entry[0]) for entry in contents.entries
            if len(str(target / entry[0])) >= WINDOWS_PATH_LIMIT
        ]
        text += _name_list(
            f"WARNING: these paths would be {WINDOWS_PATH_LIMIT} characters or longer, "
            "which Windows may refuse. A shorter destination or name avoids it",
            long_paths,
        )
    # Renamed where it is, a shortcut out of the folder still finds its way.
    if not same_folder(folder.parent, target.parent):
        keeps_name = target.name == folder.name
        leaving = [
            str(folder / entry[0]) for entry in contents.entries
            if entry[1] == "shortcut" and _leaves(entry[0], entry[2], folder.name, keeps_name)
        ]
        text += _name_list(
            "WARNING: these shortcuts point to a place relative to their own folder, outside "
            "the folder being moved, so after the move they will point nowhere",
            leaving,
        )
    return text


def _leaves(relative: str, points_to: str, name: str, keeps_name: bool) -> bool:
    """True for a shortcut at ``relative`` whose relative target is outside
    the folder being moved, called ``name``. One with a full path never is:
    joined to a folder, a full path stays itself.

    ``keeps_name``: the move keeps the folder's name, so a target that goes up
    and straight back in by that name ("../Drum Kits/x") still finds it.
    """
    where = os.path.normpath(os.path.join(os.path.dirname(relative), points_to))
    if keeps_name:
        back_in = os.path.join(os.pardir, name)
        if where == back_in or where.startswith(back_in + os.sep):
            return False
    return where == os.pardir or where.startswith(os.pardir + os.sep)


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
    folder: str = "",
    destination: str = "",
    new_name: str = "",
    confirm: bool = False,
    preview_code: str = "",
    job_code: str = "",
    cancel: bool = False,
) -> str:
    """Move a whole folder and everything in it, rename it on the way, or rename it in place.

    folder is the folder's full path. destination is the folder to move it into; new_name
    gives it a new name. With a destination only, it keeps its name; with new_name only,
    it is renamed where it is.
    The first call returns a PREVIEW: what is inside (counted and listed), where it goes,
    and the preview_code. Show it to the user. Only after they say yes, call again with
    the same arguments, confirm=true and that preview_code. If anything inside changed
    since the preview, nothing moves and a new preview comes back.
    Never moved: a library, Digr's settings folder, the Mac's ~/Library or Windows'
    AppData folders, or a folder holding any of them; the top of a drive, the home folder,
    an app or a program's own folder, a shortcut, a folder with another drive mounted
    inside it, or into the folder itself. If the name
    is taken, nothing moves: ask the user for another new_name. A folder is never merged
    or numbered. Undo with undo_change.
    To another drive it goes in steps of about 45 seconds: each reply says how far it got
    and prints a job_code. Tell the user, and when they say carry on, call
    move_folder(job_code=..., confirm=true). One very large file can take longer than a
    step. To stop and remove Digr's unfinished copy (never the original), call with
    cancel=true (and the job_code, or the same folder and destination); it previews first.
    """
    # The step's time runs from here, so reading and comparing the folder count too.
    start = _clock()
    if job_code.strip():
        job = _find_job(job_code.strip().lower())
        if job is None:
            elsewhere = (
                " It may have been finished or cancelled in another chat."
                if job_code.strip().lower() in _ended_elsewhere else ""
            )
            return (
                f"ERROR: There is no unfinished move with the job code '{job_code.strip()}'."
                f"{elsewhere} Ask for a new preview of the same move: it finds what was "
                "already copied and reuses it."
            )
        if job.code in _working:
            return STILL_WORKING
        if cancel:
            return _cancel(job.src, job.target, confirm, preview_code)
        if not confirm:
            return _progress(job) + _carry_on(job)
        return await _run_apart(job, start)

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
    # The same folder, however the destination was typed, and exactly the same
    # name. A name whose capitals change is a rename, and goes ahead.
    if target.name == src.name and (target.parent == src.parent or same_folder(target.parent, src.parent)):
        return f"Nothing to do: {src} already has that name in that place."
    if cancel:
        if _working_on(src, target):
            return STILL_WORKING
        return _cancel(src, target, confirm, preview_code)

    why = refusal(src, target)
    if why:
        return f"NOT DONE: {src} can't be moved, because {why}. Nothing was moved."
    taken = name_taken(src, target)
    if taken:
        pending = _removing(lambda job: not job.undo_of and _same_path(job.src, src) and _same_path(job.target, target))
        if pending:
            return _finish_hint(pending)
        return (
            f"NOT DONE: {taken}. Nothing was moved. A folder is never merged into another, "
            "numbered or put in place of one.\nAsk the user for another name and pass it "
            "as new_name."
        )

    contents = read_contents(src)
    if contents.mounts:
        return f"NOT DONE: {src} can't be moved, because {_mounted(contents)}. Nothing was moved."
    if contents.unreadable:
        return (
            f"NOT DONE: Digr could not read everything inside {src}, so it can't promise "
            "to move all of it. Nothing was moved." + _name_list("Could not be read", contents.unreadable)
        )
    same = same_drive(src.parent, target.parent)
    other_drive = ""
    if not same:
        other_drive, blocked = _other_drive_lines(src, target, contents)
        if blocked:
            return _preview(kind, src, target, contents, same, other_drive) + blocked

    stop = ""
    if confirm:
        reason = why_not_approved(
            preview_code, _what_is_approved(kind, src, target), [], contents.entries
        )
        stop = _turned_down(reason, "moved")
    if not confirm or stop:
        return stop + _preview(kind, src, target, contents, same, other_drive) + _approval(
            kind, src, target, contents
        )

    if not same:
        if _working_on(src, target):
            return STILL_WORKING
        return await _run_apart(_start(kind, src, target, contents), start)
    return _rename_whole(kind, src, target, contents)


# Said when a move that was recorded didn't happen, and the record couldn't
# be taken back out either.
HISTORY_STILL_LISTS = (
    "\nWARNING: the undo history still lists this move, which didn't happen. "
    "undo_change will show it as gone; removing it is safe."
)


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
        rename_no_replace(src, target)
    except OSError as e:
        warning = "" if finish_change(change_id, []) else HISTORY_STILL_LISTS
        if isinstance(e, FileExistsError):
            return f"NOT DONE: the name {target.name} was taken in {target.parent} since the preview. Nothing was moved." + warning
        if e.errno == errno.EXDEV:
            return (
                "NOT DONE: this turned out to be another drive. Nothing was moved. Ask for "
                "a new preview: it will move the folder in steps." + warning
            )
        return f"NOT DONE: the folder could not be moved ({e.strerror or e}). Nothing was moved." + warning
    done = "Renamed" if kind == FOLDER_RENAME else "Moved"
    return (
        f"{done} the folder {src}\n   to {target}\n"
        f"({contents.folders} folder(s) and {contents.files} file(s) inside.)\n"
        "\nTo put it back, call undo_change().\n"
    )


# ---------------------------------------------------------------------------
# Another drive, in steps
# ---------------------------------------------------------------------------

# How long one reply copies or removes before it stops and says how far it got.
# An app is not obliged to wait longer for a reply because progress is reported,
# and how long Claude Desktop waits has not been measured, so this stays well
# inside the shortest limit users report (about 60 seconds). Checked between
# files, so one very large file can take longer.
STEP_SECONDS = 45

# Read where it is checked, so tests can make the clock jump.
_clock = time.monotonic

# The file inside the hidden folder that says which move, and which job of it,
# it belongs to.
MARKER = ".digr-move.json"

# While a step copies, the marker's list of what was written is saved again at
# most this often, so a forced quit loses no more than a few seconds of it.
MARKER_SECONDS = 5

# How far a copy's date may be from the original's and still be the copy Digr
# made: FAT-family drives store dates only to the nearest 2 seconds.
DATE_SLACK_NS = 2_000_000_000

# Unfinished jobs by their carry-on code, kept in memory like preview codes.
_jobs: dict[str, "FolderJob"] = {}
MAX_JOBS = 20

_CODE_LETTERS = "bcdfghjkmnpqrstvwxz"


# The longest name most drives take, in bytes. The hidden folder's name is
# the real one with 17 more, so a long name can fit and its hidden one not.
NAME_BYTES = 255


def _hidden(target: Path) -> Path:
    """Where the copy is made until every file has arrived."""
    return target.parent / f".{target.name}.digr-unfinished"


def _read_marker(hidden: Path) -> dict | None:
    try:
        marker = json.loads((hidden / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return marker if isinstance(marker, dict) else None


def _ours(hidden: Path, src: Path, target: Path) -> dict | None:
    """The marker of an unfinished copy of exactly this move, or None."""
    marker = _read_marker(hidden)
    if marker and _is_move(marker.get("source"), marker.get("target"), src, target):
        return marker
    return None


def _state(path: Path, kind: str):
    """What tells one version of an entry from another."""
    if kind == "shortcut":
        try:
            return os.readlink(path)
        except OSError:
            return None
    return file_state(path)


def _copy_matches(copy: Path, kind: str, copied) -> bool:
    """True when ``copy`` is still the copy Digr made of that version.

    A file: the same size, and a date within ``DATE_SLACK_NS``, which every
    copy is given. A shortcut: pointing to the same place.
    """
    if kind == "shortcut":
        return os.path.islink(copy) and _state(copy, "shortcut") == copied
    if os.path.islink(copy) or not os.path.isfile(copy) or not copied:
        return False
    now = file_state(copy)
    return now is not None and now[0] == copied[0] and abs(now[1] - copied[1]) <= DATE_SLACK_NS


def _looks_copied(copy: Path, kind: str, original) -> bool:
    """True for a file in the hidden folder that matches the original, as
    ``original`` is now, the way Digr's copy of it does: one Digr wrote but
    didn't get to list (a forced quit, a flush that failed after the rename)."""
    return kind == "file" and original is not None and _copy_matches(copy, kind, original)


def _is_temp_file(name: str) -> bool:
    """A temporary file Digr's copying writes (``.digr-`` and six letters)."""
    return name != MARKER and name.startswith(TEMP_PREFIX) and len(name) == len(TEMP_PREFIX) + 6


def _items(src: Path, entries: tuple) -> list[tuple]:
    """Everything to copy: each folder, file and shortcut the yes covers, then
    Finder's own files, which move too but were never part of the yes."""
    items = list(entries)
    for dirpath, _dirnames, filenames in os.walk(src):
        if FINDER_FILE in filenames:
            relative = Path(os.path.relpath(dirpath, src), FINDER_FILE).as_posix()
            items.append((relative.removeprefix("./"), "finder"))
    return items


def _expected(item: tuple):
    """The approved version of an item, or None when any version will do."""
    if item[1] == "file":
        return (item[2], item[3])
    if item[1] == "shortcut":
        return item[2]
    return None


def _reusable(hidden: Path, src: Path, items: list[tuple]) -> dict[str, tuple]:
    """Files an earlier run already copied that still match their originals."""
    found = {}
    for item in items:
        if item[1] != "file":
            continue
        original = file_state(src / item[0])
        copy = file_state(hidden / item[0])
        # The size, and the date, which every copy is given.
        if original is not None and original == copy and original == _expected(item):
            found[item[0]] = original
    return found


@dataclass
class FolderJob:
    """One folder on its way to another drive."""

    code: str
    kind: str
    src: Path
    target: Path
    entries: tuple
    files: int
    size: int
    items: list[tuple]
    # Set when this job undoes the change with that id, instead of being a move.
    undo_of: str = ""
    phase: str = "copy"
    # Each item copied, with the version of the original that was copied.
    done: dict[str, object] = field(default_factory=dict)
    # Files this job (or an earlier run of the same move) wrote into the hidden folder.
    written: list[str] = field(default_factory=list)
    copied_bytes: int = 0
    change_id: str = ""
    removed: int = 0
    # Originals kept that are still in both places, with why.
    kept: list[str] = field(default_factory=list)
    # Originals kept because there is no good copy: only in the original folder.
    missing: list[str] = field(default_factory=list)
    # Written into the marker: a hidden folder whose marker has another value
    # was deleted, replaced or taken over by another job since the last step.
    job_id: str = field(default_factory=lambda: secrets.token_hex(8))
    # True when the store holds this copy's latest state. Not stored: a copy
    # that couldn't be saved is newer than the store, so it wins over it.
    saved: bool = False

    @property
    def hidden(self) -> Path:
        return _hidden(self.target)

    @property
    def to_copy(self) -> int:
        return sum(1 for item in self.items if item[1] in ("file", "shortcut"))

    @property
    def copied(self) -> int:
        return sum(1 for item in self.items if item[1] in ("file", "shortcut") and item[0] in self.done)


def _saved(job: FolderJob) -> dict:
    """A job as the store keeps it."""
    return {
        "code": job.code,
        "kind": job.kind,
        "source": str(job.src),
        "target": str(job.target),
        "items": [list(item) for item in job.items],
        "files": job.files,
        "size": job.size,
        "undo_of": job.undo_of,
        "phase": job.phase,
        "done": {k: list(v) if isinstance(v, tuple) else v for k, v in job.done.items()},
        "written": job.written,
        "copied_bytes": job.copied_bytes,
        "change_id": job.change_id,
        "removed": job.removed,
        "kept": job.kept,
        "missing": job.missing,
        "job": job.job_id,
    }


def _from_saved(data: dict) -> FolderJob | None:
    """A job read back from the store, or None when it can't be one."""
    try:
        items = [tuple(item) for item in data["items"]]
        job = FolderJob(
            code=str(data["code"]),
            kind=data["kind"],
            src=Path(data["source"]),
            target=Path(data["target"]),
            # The yes covered everything but Finder's own files, in the same order.
            entries=tuple(item for item in items if item[1] != "finder"),
            files=int(data["files"]),
            size=int(data["size"]),
            items=items,
            undo_of=str(data.get("undo_of", "")),
            phase=data["phase"],
            done={k: tuple(v) if isinstance(v, list) else v for k, v in data["done"].items()},
            written=[w for w in data["written"] if isinstance(w, str)],
            copied_bytes=int(data["copied_bytes"]),
            change_id=str(data["change_id"]),
            removed=int(data["removed"]),
            kept=[k for k in data["kept"] if isinstance(k, str)],
            missing=[m for m in data.get("missing", []) if isinstance(m, str)],
            job_id=str(data["job"]),
        )
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return None
    if job.kind not in (FOLDER_MOVE, FOLDER_RENAME) or job.phase not in ("copy", "remove"):
        return None
    return job


def _keep(job: FolderJob) -> None:
    """Keep a job in memory, dropping the oldest past ``MAX_JOBS``.

    Trimmed through a copy of the codes, and never by ``del``: a step's
    worker thread and the chat's own thread may both be trimming.
    """
    _jobs.pop(job.code, None)
    _jobs[job.code] = job
    while len(_jobs) > MAX_JOBS:
        _jobs.pop(next(iter(list(_jobs))), None)


def _remember(job: FolderJob) -> None:
    """Keep a job in memory and in the store, dropping the oldest past ``MAX_JOBS``."""
    _keep(job)
    try:
        dropped = _rename_log.save_folder_job(job.code, _saved(job), MAX_JOBS)
    except (OSError, HistoryError):
        # Carrying on still works until Digr restarts; a new preview reuses the copy after.
        job.saved = False
        return
    job.saved = True
    for code in dropped:
        _jobs.pop(code, None)


def _drop(code: str) -> None:
    """Forget a job that finished, stopped or was cancelled, in memory and in the store."""
    _jobs.pop(code, None)
    try:
        _rename_log.forget_folder_job(code)
    except (OSError, HistoryError):
        pass


# Codes this Digr knew whose job the store no longer holds: another Digr
# (Claude Desktop's or Claude Code's) finished or cancelled it.
_ended_elsewhere: set[str] = set()


def _find_job(code: str) -> FolderJob | None:
    """The unfinished job with this code.

    The store wins over memory: Claude Desktop's and Claude Code's Digr share
    it, and either may have carried the job on since. Memory wins only when
    its copy is newer (it couldn't be saved), or the store can't be read.
    A job part way through a step here is that very job.
    """
    working = _working.get(code)
    if working is not None:
        return working
    mine = _jobs.get(code)
    try:
        stored = _rename_log.read_folder_jobs()
    except HistoryError:
        return mine
    data = stored.get(code)
    if data is None:
        if mine is not None and mine.saved:
            # Saved once and gone from the store since: finished or cancelled elsewhere.
            _jobs.pop(code, None)
            _ended_elsewhere.add(code)
            return None
        return mine
    if mine is not None and not mine.saved:
        return mine
    job = _from_saved(data)
    if job is None:
        return mine
    job.saved = True
    _keep(job)
    return job


def _removing(matches) -> FolderJob | None:
    """A job, in memory or saved, that has its real name and is removing
    originals, for which ``matches(job)`` is true."""
    jobs = list(_jobs.values())
    for code, data in _rename_log.saved_folder_jobs().items():
        if code not in _jobs:
            job = _from_saved(data)
            if job is not None:
                jobs.append(job)
    return next((job for job in jobs if job.phase == "remove" and matches(job)), None)


def _job_for(src: Path, target: Path) -> FolderJob | None:
    """The unfinished job of this move: in memory, else saved before a restart."""
    job = next((j for j in list(_jobs.values()) if _is_move(str(j.src), str(j.target), src, target)), None)
    if job is None:
        for code, data in _rename_log.saved_folder_jobs().items():
            if _is_move(data.get("source"), data.get("target"), src, target):
                return _find_job(code)
    return job


def _left_to_remove(job: FolderJob) -> int:
    return sum(1 for item in job.items if item[1] in ("file", "shortcut") and item[0] in job.done)


def _finish_hint(job: FolderJob, undoing: bool = False) -> str:
    """Why a name is taken when the taker is this very move, part way.
    ``undoing``: asked by an undo of the move itself, which can go once the
    move has finished."""
    what, tool = ("undo", "undo_change") if job.undo_of else ("move", "move_folder")
    then = ", then undo_change() can move it back" if undoing and not job.undo_of else ""
    return (
        f"NOT DONE: This {what} already has its real name at {job.target}; "
        f"{_left_to_remove(job):,} original(s) are still to be removed from {job.src}. "
        f'Nothing else was moved.\nTo finish, call {tool}(job_code="{job.code}", confirm=true){then}.'
    )


def _new_job_code() -> str:
    """A code no job in memory or in the store has: after a restart memory is
    empty, and a saved job with the same code would be replaced."""
    saved = _rename_log.saved_folder_jobs()
    code = ""
    while not code or code in _jobs or code in saved:
        code = "".join(secrets.choice(_CODE_LETTERS) for _ in range(5))
    return code


# Used when the drive won't say how big its blocks are: the most common size.
DEFAULT_BLOCK = 4096


def _block_size(path: Path) -> int:
    """The smallest piece of the drive at ``path`` a file takes up, in bytes.

    A 1-byte file still takes a whole block, so a folder of many small files
    needs more room than its sizes add up to.
    """
    while True:
        try:
            if _shared.ON_WINDOWS:
                size = _windows_cluster(path)
            else:
                size = os.statvfs(path).f_frsize
            return size if size > 0 else DEFAULT_BLOCK
        except (OSError, AttributeError, ValueError):
            if path.parent == path:
                return DEFAULT_BLOCK
            path = path.parent


def _windows_cluster(path: Path) -> int:
    """The cluster size of the Windows drive ``path`` is on."""
    import ctypes

    drive = ntpath.splitdrive(os.path.abspath(path))[0]
    sectors, sector_bytes, free, total = (ctypes.c_ulong() for _ in range(4))
    if not ctypes.windll.kernel32.GetDiskFreeSpaceW(
        ctypes.c_wchar_p(drive + "\\"),
        ctypes.byref(sectors), ctypes.byref(sector_bytes), ctypes.byref(free), ctypes.byref(total),
    ):
        raise OSError("the drive did not say its cluster size")
    return sectors.value * sector_bytes.value


def _space_needed(contents: Contents, reuse: dict, block: int) -> int:
    """Room the copy takes on a drive with ``block``-byte blocks: each file
    not already copied, rounded up to whole blocks."""
    return sum(
        -(-entry[2] // block) * block
        for entry in contents.entries
        if entry[1] == "file" and entry[0] not in reuse
    )


def _free_space(path: Path) -> int | None:
    while True:
        try:
            return shutil.disk_usage(path).free
        except OSError:
            if path.parent == path:
                return None
            path = path.parent


def _other_drive_lines(src: Path, target: Path, contents: Contents, undo: bool = False) -> tuple[str, str]:
    """What a preview says about going to another drive, and why it can't, or "".

    ``undo``: the preview of an undo, which has no new_name to ask for.
    """
    hidden = _hidden(target)
    items = _items(src, contents.entries)
    reuse: dict[str, tuple] = {}
    text = "\nAnother drive: "
    if len(os.fsencode(hidden.name)) > NAME_BYTES and undo:
        return text + "\n", (
            f"\nNOT DONE: Digr can't move it back across drives: its hidden folder for the "
            f"name {target.name} would pass {NAME_BYTES} bytes. Move it back by hand in Finder; "
            "the change stays in the history."
        )
    if len(os.fsencode(hidden.name)) > NAME_BYTES:
        return text + "\n", (
            f"\nNOT DONE: the name {target.name} is too long to copy to another drive in steps "
            f"(Digr's hidden folder for it, {hidden.name}, would pass {NAME_BYTES} bytes). "
            "Nothing was moved. Ask the user for a shorter new_name."
        )
    if os.path.lexists(hidden):
        if _ours(hidden, src, target) is None:
            return text + "\n", (
                f"\nNOT DONE: {hidden} is in the way, and it is not an unfinished copy of "
                "this move. Digr never touches it. Nothing was moved."
            )
        reuse = _reusable(hidden, src, items)
    needed = _space_needed(contents, reuse, _block_size(target.parent))
    free = _free_space(target.parent)
    text += f"{human_size(free) if free is not None else 'unknown'} free there"
    text += f", {human_size(needed)} needed.\n"
    text += (
        f"Digr copies into a hidden folder, {hidden.name}, about {STEP_SECONDS} seconds at "
        "a time. After each step it says how far it got; the user says carry on. The "
        "folder gets its real name only when every file has arrived, and the originals "
        "are removed only after that.\n"
    )
    if reuse:
        text += f"{len(reuse)} file(s) copied by an earlier run still match and will be reused.\n"
    if _shared.ON_MAC:
        text += "Note: Finder tags and comments won't come along to the other drive.\n"
    if free is not None and free < needed:
        return text, (
            f"\nNOT DONE: there isn't enough free space on the other drive "
            f"({human_size(free)} free, {human_size(needed)} needed). Nothing was moved."
        )
    return text, ""


def _write_marker(job: FolderJob) -> None:
    marker = {
        "digr": "unfinished folder move",
        "source": str(job.src),
        "target": str(job.target),
        "job": job.job_id,
        "written": job.written,
    }
    (job.hidden / MARKER).write_text(json.dumps(marker), encoding="utf-8")


def _still_ours(job: FolderJob) -> bool:
    """True when the hidden folder is still there and still this job's."""
    if os.path.islink(job.hidden) or not os.path.isdir(job.hidden):
        return False
    marker = _ours(job.hidden, job.src, job.target)
    return marker is not None and marker.get("job") == job.job_id


def _mark_again(job: FolderJob) -> bool:
    """Save the marker's list again, only while the hidden folder is still
    this job's: never over a marker another job has taken over."""
    if not _still_ours(job):
        return False
    _write_marker(job)
    return True


def _start(kind: str, src: Path, target: Path, contents: Contents, undo_of: str = "") -> FolderJob:
    """A new job, picking up what an earlier run of the same move copied."""
    items = _items(src, contents.entries)
    job = FolderJob(
        code=_new_job_code(),
        kind=kind,
        src=src,
        target=target,
        entries=contents.entries,
        files=contents.files,
        size=contents.size,
        items=items,
        undo_of=undo_of,
    )
    # A second go-ahead for the same move replaces the first job, so two
    # never write into one hidden folder.
    for code, other in list(_jobs.items()):
        if _is_move(str(other.src), str(other.target), src, target):
            _drop(code)
    for code, data in _rename_log.saved_folder_jobs().items():
        if _is_move(data.get("source"), data.get("target"), src, target):
            _drop(code)
    marker = _ours(job.hidden, src, target)
    if marker:
        # Written into the marker with this job's value, so the earlier run's
        # files stay known as Digr's.
        job.written = [w for w in marker.get("written", []) if isinstance(w, str)]
        try:
            # Taken over: from here the marker names this job, so any other
            # job of the same move stops at its next step.
            _write_marker(job)
        except OSError:
            # Not taken over: nothing from the earlier run is reused, and the
            # first step goes on as a new copy.
            job.written = []
        else:
            for relative, state in _reusable(job.hidden, src, items).items():
                job.done[relative] = state
                job.copied_bytes += state[0]
    _remember(job)
    return job


def _progress(job: FolderJob) -> str:
    if job.phase == "copy":
        return (
            f"Copied {job.copied:,} of {job.to_copy:,} files "
            f"({human_size(job.copied_bytes)} of {human_size(job.size)}) to the other drive. "
            "Nothing has been removed from the original.\n"
        )
    return (
        f"Every file has arrived and the folder has its real name: {job.target}\n"
        f"Removed {job.removed:,} of {job.to_copy:,} originals so far from {job.src}.\n"
    )


def _carry_on(job: FolderJob) -> str:
    tool = "undo_change" if job.undo_of else "move_folder"
    text = (
        f"\nJob code: {job.code}\n"
        "ACTION REQUIRED: Tell the user how far it got. When they say carry on, call "
        f'{tool}(job_code="{job.code}", confirm=true).'
    )
    if job.phase == "copy":
        text += (
            f' To stop and remove Digr\'s unfinished copy, call move_folder(job_code="{job.code}", '
            "cancel=true)."
        )
    return text


def _stop(job: FolderJob, why: str, details: str = "", mark: bool = True) -> str:
    """End a job early. The hidden copy stays, so a new preview can reuse it.

    ``mark`` False leaves the marker alone: the hidden folder is no longer
    this job's to write in. Even with ``mark``, a marker another job has
    taken over is never written over.
    """
    _jobs.pop(job.code, None)
    if mark:
        try:
            _mark_again(job)
        except OSError:
            pass
    return (
        f"NOT DONE: {why}. Nothing was removed from the original, and the copy made so far "
        f"stays in {job.hidden}.{details}\nAsk for a new preview of the same move: it reuses "
        "every file already copied that still matches."
    )


def _gone(job: FolderJob) -> str:
    """End a job whose hidden folder is no longer its own."""
    _jobs.pop(job.code, None)
    return (
        f"NOT DONE: Digr's unfinished copy at {job.hidden} was deleted, moved or taken over "
        "since the last step, so Digr stopped. Nothing was removed from the original.\n"
        "Ask for a new preview of the same move."
    )


def _refused_now(job: FolderJob, why: str) -> str:
    """A job whose folder may no longer be moved there.

    Still copying: it stops, as any other stop. Already named: the job is
    kept, with every original not yet removed, so it can finish once the
    reason is cleared; dropped, nothing could finish it.
    """
    verb = "moved back" if job.undo_of else "moved"
    if job.phase == "copy":
        return _stop(job, f"{job.src} can't be {verb} now, because {why}")
    return (
        f"NOT DONE: {job.src} can't be {verb} now, because {why}. Nothing more was removed "
        f"from it: {_left_to_remove(job):,} original(s) are still there, and the folder has its "
        f"real name at {job.target}.\nOnce that is cleared, carry on to finish."
        + _carry_on(job)
    )


def _copy_step(job: FolderJob, start: float) -> str:
    """Copy until every file has arrived or the step's time is up. Returns a
    reply when the job stops here, or "" when every file has arrived.

    A drive that won't let Digr make its hidden folder, write its marker or
    clear an old copy stops the job with the reason, keeping every original.
    """
    try:
        return _copy_items(job, start)
    except OSError as e:
        return _stop(job, f"Digr's unfinished copy in {job.hidden} could not be made or updated ({e.strerror or e})")


def _copy_items(job: FolderJob, start: float) -> str:
    if job.done or job.written:
        # Made again, the folder would be named without what was copied
        # into the one that is gone, and every original then removed.
        if not _still_ours(job):
            return _gone(job)
    elif not os.path.isdir(job.hidden):
        job.hidden.mkdir(parents=True)
    _write_marker(job)
    marked = start
    for item in job.items:
        if item[1] == "folder":
            (job.hidden / item[0]).mkdir(parents=True, exist_ok=True)
    for item in job.items:
        relative, kind = item[0], item[1]
        if kind == "folder" or relative in job.done:
            continue
        now_time = _clock()
        if now_time - start >= STEP_SECONDS:
            if not _mark_again(job):
                return _gone(job)
            return _progress(job) + _carry_on(job)
        if now_time - marked >= MARKER_SECONDS:
            if not _mark_again(job):
                return _gone(job)
            marked = now_time
        original = job.src / relative
        now = _state(original, "shortcut" if kind == "shortcut" else "file")
        if now is None and kind == "finder":
            continue
        if now is None or (_expected(item) is not None and now != _expected(item)):
            return _stop(job, f"{relative} changed after the preview")
        copy = job.hidden / relative
        try:
            if os.path.lexists(copy):
                # Replaced through a shortcut on the way, the "copy" could be
                # anything, the original itself included.
                if not _inside(job.hidden, relative):
                    return _stop(job, f"{copy} is reached through a shortcut that leads out of the hidden folder")
                # Finder writes its own file wherever it looks; that one is replaced.
                # A file that matches the original as Digr's copy does is one it
                # wrote but didn't get to list: replacing it loses nothing.
                if relative not in job.written and kind != "finder" and not _looks_copied(copy, kind, now):
                    return _stop(job, f"{copy} is in the hidden folder, and Digr did not put it there")
                # Ours from an earlier run, but no longer matching: copied again.
                os.unlink(copy)
            # Listed before the copy, so one that fails after its rename is still Digr's.
            if relative not in job.written:
                job.written.append(relative)
            copy.parent.mkdir(parents=True, exist_ok=True)
            if kind == "shortcut":
                os.symlink(now, copy)
            else:
                # An ordinary flush each: the drive gets one full flush before naming.
                _copy_whole(original, copy, force=PLAIN_FLUSH)
        except OSError as e:
            return _stop(job, f"{relative} could not be copied ({e})")
        job.done[relative] = now if kind == "shortcut" else file_state(original)
        if kind == "file" and not _copy_matches(copy, kind, job.done[relative]):
            # Checked again before naming and before each original goes, so a
            # copy that can't keep its date would stop the move every time.
            return _stop(job, f"the copy of {relative} did not keep the file's date on the other drive")
        if kind != "shortcut":
            job.copied_bytes += now[0]
    if not _mark_again(job):
        return _gone(job)
    return ""


def _check_copy(job: FolderJob) -> list[str]:
    """Look at the hidden folder before it is named. Returns what is wrong.

    Every approved item must be there as it was copied. Digr's own extras are
    removed: files it wrote that are no longer approved (the original was
    renamed or removed between runs), its temporary files, and folders left
    empty. Anything else is a problem. Finder's files and the marker are ignored.
    """
    items = {item[0]: item for item in job.items}
    problems: list[str] = []
    for item in job.items:
        relative, kind = item[0], item[1]
        copy = job.hidden / relative
        if kind == "folder":
            if os.path.islink(copy) or not os.path.isdir(copy):
                problems.append(f"{copy}: a folder that should be there is missing")
        elif kind in ("file", "shortcut"):
            if not os.path.lexists(copy):
                problems.append(f"{copy}: missing")
            elif relative not in job.done or not _copy_matches(copy, kind, job.done[relative]):
                problems.append(f"{copy}: not the version that was copied")
    for dirpath, dirnames, filenames in os.walk(job.hidden):
        here = Path(dirpath)
        inside = os.path.relpath(dirpath, job.hidden)
        for name in filenames + [d for d in dirnames if os.path.islink(here / d)]:
            path = here / name
            relative = Path(inside, name).as_posix() if inside != "." else name
            if relative in items or name == FINDER_FILE or relative == MARKER:
                continue
            if relative in job.written or _is_temp_file(name):
                try:
                    os.unlink(path)
                except OSError as e:
                    problems.append(f"{path}: Digr's own, but it could not be removed ({e.strerror or e})")
                    continue
                if relative in job.written:
                    job.written.remove(relative)
                continue
            problems.append(f"{path}: Digr did not put it there")
    approved = {item[0] for item in job.items if item[1] == "folder"}
    for dirpath, _dirnames, _filenames in sorted(
        os.walk(job.hidden), key=lambda walked: walked[0].count(os.sep), reverse=True
    ):
        relative = Path(os.path.relpath(dirpath, job.hidden)).as_posix()
        if relative != "." and relative not in approved:
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
    return problems


def _name_it(job: FolderJob) -> str:
    """Give the finished copy its real name. Returns a reply when it can't."""
    if read_contents(job.src).entries != job.entries:
        return _stop(job, "something inside the original changed during the move")
    # Asked again here because the check below removes Digr's own extras,
    # which it may only do in a folder that is still this job's.
    if not _still_ours(job):
        return _gone(job)
    problems = _check_copy(job)
    if problems:
        return _stop(
            job,
            "Digr's unfinished copy is not what it copied",
            _name_list("Found in the hidden folder", problems),
        )
    try:
        # One full flush of the drive covers every file copied with an ordinary one.
        _shared.force_folder_to_disk(job.hidden)
    except OSError as e:
        return _stop(job, f"the other drive did not confirm the copy was saved ({e.strerror or e})")
    taken = name_taken(job.src, job.target)
    if taken:
        return _stop(job, f"{taken} since the preview")
    if not job.undo_of:
        try:
            job.change_id = begin_change(job.kind, [(job.src, job.target)], files=job.files)
        except HistoryError as e:
            return _stop(job, f"{e}, and without it the move could not be undone")
    try:
        rename_no_replace(job.hidden, job.target)
    except OSError as e:
        warning = ""
        if job.change_id and not finish_change(job.change_id, []):
            warning = HISTORY_STILL_LISTS
        if isinstance(e, FileExistsError):
            return _stop(job, f"the name {job.target.name} was taken in {job.target.parent} since the preview", warning)
        return _stop(job, f"the finished copy could not be given its name ({e.strerror or e})", warning)
    job.phase = "remove"
    # Saved at once, not at the end of the step: killed while removing, a job
    # still saved as copying would find no hidden folder after a restart and
    # call itself gone, with originals already removed.
    _remember(job)
    # Only after the name: a forced quit between the two leaves the copy named
    # and in sight, with this one small file in it, never a finished copy
    # hidden with no marker to say whose it is.
    try:
        (job.target / MARKER).unlink()
    except OSError:
        pass
    return ""


def _remove_step(job: FolderJob, start: float) -> str:
    """Remove the originals that were copied. Returns a reply when the step's
    time is up, or "" when they are all dealt with."""
    # Swapped for a shortcut since it was named, every "copy" in it could be
    # the original itself.
    if os.path.islink(job.target):
        return _refused_now(job, f"the folder at {job.target} is now a shortcut")
    try:
        # The new name, forced to the drive before any original goes. Asked at
        # every removal step, so one the drive didn't confirm is asked again.
        _shared.force_folder_to_disk(job.target.parent)
    except OSError as e:
        return (
            f"The folder has its real name, {job.target}, but the drive did not confirm "
            f"the name was saved ({e.strerror or e}). Nothing was removed from the "
            "original in this step.\n" + _carry_on(job)
        )
    for item in reversed(job.items):
        relative, kind = item[0], item[1]
        if kind == "folder" or relative not in job.done:
            continue
        if _clock() - start >= STEP_SECONDS:
            return _progress(job) + _carry_on(job)
        original = job.src / relative
        copied = job.done.pop(relative)
        if not os.path.lexists(original):
            continue
        # Finder's own file is rewritten whenever someone looks in the folder,
        # and was never part of the yes, so any version of it goes.
        if kind != "finder" and _state(original, "shortcut" if kind == "shortcut" else "file") != copied:
            job.kept.append(f"{original}: it changed after it was copied")
            continue
        # Looked at on the drive, not taken from what Digr remembers copying.
        copy = job.target / relative
        if kind != "finder" and _is_itself(copy, original):
            # A folder in the copy swapped for a shortcut back to the original's.
            job.missing.append(f"{original}: its copy at {copy} is the original itself, so it was kept")
            continue
        if kind != "finder" and not _copy_matches(copy, kind, copied):
            job.missing.append(f"{original}: its copy at {copy} is missing or different, so the original was kept")
            continue
        try:
            os.unlink(original)
            # Finder's own files are never counted, here or in what was copied.
            if kind != "finder":
                job.removed += 1
        except OSError as e:
            job.kept.append(f"{original}: {e.strerror or e}")
    return ""


def _is_itself(copy: Path, original: Path) -> bool:
    """True when ``copy`` is the very entry ``original`` is, reached another
    way. Each is looked at as itself, so two shortcuts that point to one
    place are still two."""
    try:
        return os.path.samestat(os.lstat(copy), os.lstat(original))
    except OSError:
        return False


def _clean_up(folder: Path) -> list[str]:
    """Remove the folders inside ``folder``, and ``folder`` itself, that are
    left empty, deepest first. Finder's own file goes only where it is all
    that is left: in a folder that keeps other files it holds that folder's
    view settings. A drive mounted inside is never walked into or touched.
    Returns what is still there, besides folders and Finder's files."""
    found: list[Path] = []
    left: list[str] = []
    for dirpath, dirnames, _filenames in os.walk(folder):
        here = Path(dirpath)
        found.append(here)
        for name in list(dirnames):
            if os.path.ismount(here / name):
                dirnames.remove(name)
                left.append(str(here / name))
    # Walked from the top, so every folder comes before what is inside it.
    for here in reversed(found):
        try:
            names = os.listdir(here)
        except OSError:
            continue
        if names == [FINDER_FILE] and not os.path.islink(here / FINDER_FILE):
            try:
                os.unlink(here / FINDER_FILE)
            except OSError:
                continue
            names = []
        if not names:
            try:
                os.rmdir(here)
            except OSError:
                pass
    for here in found:
        try:
            names = sorted(os.listdir(here))
        except OSError:
            continue
        # A shortcut to a folder is listed with the files, never walked into.
        left += [
            str(here / name) for name in names
            if name != FINDER_FILE and (os.path.islink(here / name) or not os.path.isdir(here / name))
        ]
    return left


# Jobs part way through a step, by code. Kept apart from ``_jobs``, which a
# step may leave (a stop) before it is over.
_working: dict[str, FolderJob] = {}

STILL_WORKING = (
    "NOT DONE: Digr is still working on the last step of this move; ask again in a minute. "
    "Nothing else was done."
)


def _working_on(src: Path, target: Path) -> bool:
    """True when a job of this move is part way through a step."""
    return any(_is_move(str(job.src), str(job.target), src, target) for job in list(_working.values()))


def _not_working(job: FolderJob) -> None:
    if _working.get(job.code) is job:
        _working.pop(job.code, None)


async def _run_apart(job: FolderJob, start: float) -> str:
    """Run one step in a worker thread, so other chats aren't held up while
    files are copied. A second call for the job meanwhile is turned away.

    The thread, not the chat, says when the step is over: an app that gives
    up waiting cancels the chat's wait, but the thread copies on, and a
    carry-on then must not start a second one in the same hidden folder. A
    cancel before the thread starts means it never will, so the job is free.
    """
    lock = threading.Lock()
    state = {"started": False, "abandoned": False}

    def in_thread() -> str:
        with lock:
            if state["abandoned"]:
                return ""
            state["started"] = True
        try:
            return _run(job, start)
        finally:
            _not_working(job)

    _working[job.code] = job
    try:
        return await asyncio.to_thread(in_thread)
    except BaseException:
        # A cancel, or a thread that could not be started at all.
        with lock:
            state["abandoned"] = True
            started = state["started"]
        if not started:
            _not_working(job)
        raise


def _run(job: FolderJob, start: float) -> str:
    """Carry a job on for one step, then save how far it got. A job that
    finished, stopped or was cancelled is no longer in ``_jobs``, and goes from
    the store too: its hidden copy and marker carry what a new preview needs.
    ``start`` is when the call began; the step stops ``STEP_SECONDS`` after."""
    reply = _step(job, start)
    if _jobs.get(job.code) is job:
        _remember(job)
    else:
        _drop(job.code)
    return reply


def _step(job: FolderJob, start: float) -> str:
    """One step of a job."""
    # Asked again at every step: a library added over the folder, or the
    # folder swapped for a shortcut, since the last one.
    why = refusal(job.src, job.target)
    if why:
        return _refused_now(job, why)
    if job.phase == "copy":
        stopped = _copy_step(job, start)
        if stopped:
            return stopped
        # Naming checks every copy and flushes the drive; it waits for the
        # next step rather than run past this one's time.
        if _clock() - start >= STEP_SECONDS:
            return _progress(job) + _carry_on(job)
        stopped = _name_it(job)
        if stopped:
            return stopped
    stopped = _remove_step(job, start)
    if stopped:
        return stopped
    _jobs.pop(job.code, None)

    # Finder may have written its file in the original since the list was made.
    left = _clean_up(job.src) if os.path.isdir(job.src) and not os.path.islink(job.src) else []
    kept = set(job.kept + job.missing)
    added = [path for path in left if not any(note.startswith(path + ":") for note in kept)]
    if job.undo_of:
        saved = finish_change(job.undo_of, [])
        done = "Moved the folder back"
    else:
        saved = finish_change(job.change_id, [(job.src, job.target)], files=job.files)
        done = "Renamed the folder" if job.kind == FOLDER_RENAME else "Moved the folder"
    if job.missing:
        done += f", except {len(job.missing):,} file(s) kept in the original:"
    text = f"{done} {job.src}\n   to {job.target}\n({job.to_copy:,} file(s) copied.)\n"
    text += _name_list(
        "Kept in the original folder: their copy on the other drive is missing, so they "
        "are only here",
        job.missing,
    )
    text += _name_list(
        "Now in both places: copied, but the original could not be removed", job.kept
    )
    text += _name_list(
        "Added to the original folder during the move, so left there", added
    )
    if not saved:
        text += (
            "\nWARNING: The undo history could not be updated with what happened. "
            "undo_change() still checks the folder on the disk.\n"
        )
    elif not job.undo_of:
        text += "\nTo put it back, call undo_change().\n"
    return text


def _cancel(src: Path, target: Path, confirm: bool, preview_code: str) -> str:
    """Preview, then remove, Digr's own unfinished copy of a move. The original
    is never touched."""
    hidden = _hidden(target)
    job = _job_for(src, target)
    if job is not None and job.phase != "copy":
        return (
            "NOT DONE: every file has already arrived and the folder has its real name, so "
            "there is no unfinished copy to remove. Carry on to finish, then undo_change() "
            "can move it back."
        )
    marker = _ours(hidden, src, target)
    if marker is None:
        return (
            f"NOT DONE: there is no unfinished copy of this move at {hidden}. Nothing was "
            "removed."
        )
    listed = job.written if job else marker.get("written", [])
    written = sorted({w for w in listed if isinstance(w, str)} if isinstance(listed, list) else set())
    # The marker is a file on the drive anyone can change: only paths that stay
    # inside the hidden folder are ever removed.
    outside = [w for w in written if not _inside(hidden, w)]
    # Files Digr wrote but didn't get to list, found by matching the originals.
    for relative in _approved_files(job, src):
        if (
            relative not in written
            and _inside(hidden, relative)
            and _looks_copied(hidden / relative, "file", file_state(src / relative))
        ):
            written.append(relative)
    # A shortcut to a folder goes as a shortcut; never what it points to.
    removable = [
        w for w in sorted(written)
        if w not in outside and os.path.lexists(hidden / w)
        and (os.path.islink(hidden / w) or not os.path.isdir(hidden / w))
    ]
    skipped = _name_list("Listed in the marker but not inside the hidden folder, so never removed", outside)
    action = f"cancel|{src}|{target}"
    reason = why_not_approved(preview_code, action, [], tuple(removable)) if confirm else ""
    if not confirm or reason:
        code = save_preview(action, [], tuple(removable))
        text = _turned_down(reason, "removed")
        text += (
            f"PREVIEW -- CANCEL the unfinished move of {src}\n"
            f"Remove Digr's unfinished copy in {hidden}: {len(removable)} file(s) it wrote "
            "there, then any Finder files and the folders left empty. The original folder "
            "is not touched.\n"
            + skipped
            + f"\nPreview code: {code}\n"
            "ACTION REQUIRED: Show the user this preview and ask for their go-ahead. Only "
            "after they say yes, call again with cancel=true, confirm=true and this "
            "preview_code."
        )
        return text
    if job is not None:
        _drop(job.code)
    for relative in removable:
        try:
            os.unlink(hidden / relative)
        except OSError:
            pass
    try:
        (hidden / MARKER).unlink()
    except OSError:
        pass
    left = _clean_up(hidden) if os.path.isdir(hidden) and not os.path.islink(hidden) else []
    text = f"Removed Digr's unfinished copy of {src}. The original was not touched.\n"
    return text + _name_list(f"Not written by Digr, so left in {hidden}", left) + skipped


def _approved_files(job: FolderJob | None, src: Path) -> list[str]:
    """The files a move covers: the job's, else the original folder's now."""
    if job is not None:
        entries = job.entries
    elif os.path.isdir(src) and not os.path.islink(src):
        entries = read_contents(src).entries
    else:
        return []
    return [entry[0] for entry in entries if entry[1] == "file"]


def _inside(hidden: Path, relative: str) -> bool:
    """True when ``relative`` names a place inside ``hidden``: no drive, no
    root, no "..", and no shortcut on the way that leads out. The last part
    may itself be a shortcut: removing one removes the shortcut, never what
    it points to."""
    path = Path(relative)
    if not relative or path.is_absolute() or path.drive or path.root or ".." in path.parts:
        return False
    return _within((hidden / path).parent, hidden)


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------


async def undo_folder(entry: dict, change: int, listing: str, when: str, confirm: bool, preview_code: str) -> str:
    """Preview, then put back, a folder move or rename from the history.

    The same checks and the same ways of moving as the move being undone: one
    rename on a drive, steps across drives. Whatever is inside the folder now
    goes back with it, and the preview says when that differs from the move.
    """
    start = _clock()
    pair = entry["renames"][0]
    old, current = Path(pair["from"]), Path(pair["to"])
    kind = entry["kind"]
    head = listing + f"\nPREVIEW -- Undo change {change}, from {when}:\n\n"

    # Not gone: unplugged. Called gone, the change would be removed with a yes,
    # and the folder could never be put back once the drive is plugged in again.
    unplugged = next((p for p in (current, old) if drive_missing(p)), None)
    if unplugged is not None:
        return head + (
            f"Can't be undone now: the drive {unplugged} is on isn't connected. Plug it in "
            f"and ask again. {_shared.renamed_drive_hint(unplugged)} Nothing was moved; the "
            "change stays in the history."
        )

    if not os.path.isdir(current) or os.path.islink(current):
        # Gone for good: removed with a yes, so it never blocks older changes.
        action = f"undo {entry['id']}|gone"
        note = f"  - {current} -- no longer there; moved, renamed or deleted since\n"
        if confirm and not why_not_approved(preview_code, action, []):
            saved = finish_change(entry["id"], [])
            text = f"Removed from the history (1): change {change}, from {when}.\n" + note
            if not saved:
                text += "\nWARNING: The undo history could not be updated, so it still lists it.\n"
            return text
        stop = _turned_down(why_not_approved(preview_code, action, []), "removed") if confirm else ""
        return stop + head + (
            "The folder can't be put back and this change will be removed from the history:\n"
            + note
            + f"\nPreview code: {save_preview(action, [])}\n"
            "ACTION REQUIRED: Show the user this preview and ask for their go-ahead. Only after "
            "they say yes, call again with the same change, confirm=true and this preview_code "
            "to remove it from the history."
        )

    taken = name_taken(current, old)
    if taken:
        # This undo part way, or the move itself still removing its originals.
        pending = _removing(
            lambda job: job.undo_of == entry["id"] or (not job.undo_of and job.change_id == entry["id"])
        )
        if pending:
            return head + _finish_hint(pending, undoing=True)
    why = refusal(current, old) or (f"the name {old.name} is taken there ({taken})" if taken else "")
    if why:
        return head + (
            f"Can't be undone now, because {why}. Nothing was moved. The change stays in the "
            "history, so undo_change() can try again once that is cleared."
        )
    contents = read_contents(current)
    if contents.mounts:
        return head + (
            f"Can't be undone now, because {_mounted(contents)}. Nothing was moved. The "
            "change stays in the history, so undo_change() can try again once it is unmounted."
        )
    if contents.unreadable:
        return head + (
            f"NOT DONE: Digr could not read everything inside {current}, so it can't promise "
            "to move all of it back. Nothing was moved."
            + _name_list("Could not be read", contents.unreadable)
        )
    same = same_drive(current.parent, old.parent)
    other_drive = ""
    if not same:
        other_drive, blocked = _other_drive_lines(current, old, contents, undo=True)
        if blocked:
            return head + other_drive.lstrip("\n") + blocked

    action = f"undo {entry['id']}|{current}|{old}|{os.path.realpath(old.parent)}"
    stop = ""
    if confirm:
        reason = why_not_approved(preview_code, action, [], contents.entries)
        stop = _turned_down(reason, "moved")
    if not confirm or stop:
        verb = "renamed back" if kind == FOLDER_RENAME else "moved back"
        text = stop + head + f"  {current}\n  -> {old}\n\nThe folder is {verb}, with everything in it now.\n"
        text += (
            f"Inside now: {contents.folders} folder(s), {contents.samples} sample file(s), "
            f"{contents.others} other file(s), {human_size(contents.size)} in all\n"
        )
        recorded = entry.get("files")
        if isinstance(recorded, int) and recorded != contents.files:
            text += f"That is now {contents.files:,} files, {recorded:,} when it was moved.\n"
        if same:
            text += "Same drive: the folder is renamed in one step, so no file is copied.\n"
        else:
            text += other_drive
        text += _folder_warnings(current, old, contents)
        text += "\n" + PROJECTS_LINE.format(
            these="samples in this folder", them="them",
            change="rename" if kind == FOLDER_RENAME else "move",
        ) + "\n"
        return text + (
            f"\nPreview code: {save_preview(action, [], contents.entries)}\n"
            "ACTION REQUIRED: Show the user this preview and ask for their go-ahead. Only after "
            "they say yes, call again with the same change, confirm=true and this preview_code "
            "to put the folder back."
        )

    try:
        old.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return f"NOT DONE: {old.parent} could not be made ({e.strerror or e}). Nothing was moved."
    if not same:
        if _working_on(current, old):
            return STILL_WORKING
        return await _run_apart(_start(kind, current, old, contents, undo_of=entry["id"]), start)
    taken = name_taken(current, old)
    if taken:
        return f"NOT DONE: {taken} since the preview. Nothing was moved; the change stays in the history."
    try:
        rename_no_replace(current, old)
    except OSError as e:
        if isinstance(e, FileExistsError):
            return (
                f"NOT DONE: the name {old.name} was taken in {old.parent} since the preview. "
                "Nothing was moved; the change stays in the history."
            )
        if e.errno == errno.EXDEV:
            return (
                "NOT DONE: this turned out to be another drive. Nothing was moved. Ask for "
                "a new preview: it will move the folder back in steps."
            )
        return f"NOT DONE: the folder could not be moved back ({e.strerror or e}). Nothing was moved."
    saved = finish_change(entry["id"], [])
    text = f"Moved the folder back: {current}\n   to {old}\n"
    if not saved:
        text += (
            "\nWARNING: The undo history could not be updated, so it still lists this change. "
            "A later undo checks the folder on the disk and finds it already back.\n"
        )
    return text
