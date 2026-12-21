"""undo_change: put back any recent move or rename, picked from a list.

Every move and rename is recorded in one history (see ``_rename_log``). The
preview lists the newest changes, numbered from 1, and previews the one picked.
An older change can be undone too, unless a newer one still in the history
touched the same files or folders: undoing it first would put files back
underneath what came after, so Digr names the change to undo before it.

Undo never replaces anything. A file moved again since, or whose old name is
taken now, is skipped and reported. A taken name stays in the history so a
later undo can retry it; a file that no longer exists anywhere is removed from
the history with the yes, so one lost file can never block every older change.
"""

import os
from datetime import datetime
from pathlib import Path

from ._rename_log import (
    FILE_MOVE,
    FILE_RENAME,
    FOLDER_MOVE,
    FOLDER_RENAME,
    MAX_BATCHES,
    HistoryError,
    finish_change,
    read_history,
)
from ._shared import (
    Place,
    _name_key,
    copy_or_move,
    drive_missing,
    file_state,
    note_names,
    renamed_drive_hint,
    why_not_approved,
)
from .folders import move_folder, undo_folder
from .organize import _CHANGED, _approval_lines, _turned_down, these_files

# How many changes the preview lists. The rest are counted.
CHANGES_LISTED = 10


def _when(entry: dict) -> str:
    """The time of a change, day first, as the user reads dates."""
    stamp = entry.get("timestamp", "")
    try:
        moment = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return stamp or "an unknown time"
    return f"{moment.day} {moment:%B %Y, %H:%M}"


def describe(entry: dict) -> str:
    """One line saying what a change did."""
    pairs = entry["renames"]
    first_old, first_new = Path(pairs[0]["from"]), Path(pairs[0]["to"])
    kind = entry["kind"]
    if kind == FOLDER_MOVE:
        return f"moved the folder {first_old} to {first_new}"
    if kind == FOLDER_RENAME:
        return f"renamed the folder {first_old} to {first_new.name}"
    count = f"{len(pairs)} file(s)"
    if kind == FILE_MOVE:
        return f"moved {count}, such as {first_old} to {first_new.parent}"
    return f"renamed {count}, such as {first_old.name} -> {first_new.name}"


def _key(path: str) -> str:
    return _name_key(Path(os.path.normpath(path))).replace("\\", "/")


def _overlaps(one: dict, other: dict) -> bool:
    """True when two changes touched the same path, or one inside the other."""
    mine = {_key(p) for pair in one["renames"] for p in (pair["from"], pair["to"])}
    theirs = {_key(p) for pair in other["renames"] for p in (pair["from"], pair["to"])}
    for a in mine:
        for b in theirs:
            if a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/"):
                return True
    return False


def _listing(changes: list[dict], picked: int) -> str:
    note_names(pair[end] for entry in changes for pair in entry["renames"] for end in ("from", "to"))
    text = "Recent changes, newest first:\n"
    for number, entry in enumerate(changes[:CHANGES_LISTED], 1):
        marker = "  <- this one" if number == picked else ""
        text += f"  {number}. {_when(entry)}: {describe(entry)}{marker}\n"
    if len(changes) > CHANGES_LISTED:
        text += f"  ... and {len(changes) - CHANGES_LISTED} older one(s), up to number {len(changes)}\n"
    return text


def _restore(kind: str, current: Path, old: Path) -> None:
    """Put one file back under its old path."""
    if kind == FILE_RENAME:
        current.rename(old)
        return
    if kind == FILE_MOVE:
        # The same safe move as the one being undone: across drives it copies,
        # checks, and only then deletes.
        copy_or_move(current, old.parent, move=True, place=Place(old))
        return
    raise ValueError(f"Digr cannot undo a {kind} yet")


async def undo_change(
    change: int = 1, confirm: bool = False, preview_code: str = "", job_code: str = ""
) -> str:
    """Undo a recent move or rename, putting files back under their old names and folders.

    The first call returns a PREVIEW: the recent changes, numbered from 1 (the newest),
    and what undoing the chosen one would do. change picks one from that list. Show the
    preview to the user. Once they say yes, call again with the same change, confirm=true
    and the preview_code it printed. Without that code, or if anything changed since,
    nothing is undone and a new preview comes back.
    An older change cannot be undone while a newer one still touches the same files; the
    preview says which to undo first. Nothing is ever replaced: a file whose old name is
    taken is skipped and kept for a later try. Copies are not recorded, so they cannot
    be undone.
    A folder moved to another drive goes back in steps of about 45 seconds: each reply
    prints a job_code. When the user says carry on, call undo_change(job_code=...,
    confirm=true).
    """
    if job_code.strip():
        return await move_folder(job_code=job_code, confirm=confirm)
    try:
        history = read_history()
    except HistoryError as e:
        return f"ERROR: Nothing can be undone, because {e}."
    if not history:
        return (
            "ERROR: No renames or moves to undo.\n"
            "Digr has no record of a move or rename in this config. Only the most "
            f"recent {MAX_BATCHES} changes are kept, and copies are never recorded."
        )

    changes = list(reversed(history))
    if not 1 <= change <= len(changes):
        return (
            f"ERROR: There is no change number {change}. The list has {len(changes)} "
            "(1 is the newest).\n\n" + _listing(changes, 0)
        )
    entry = changes[change - 1]
    listing = _listing(changes, change)

    newer = [n for n, other in enumerate(changes[: change - 1], 1) if _overlaps(entry, other)]
    if newer:
        first = ", ".join(str(n) for n in newer)
        return (
            f"NOT DONE: change {change} can't be undone yet, because change(s) {first} "
            "touched the same files or folders after it. Undo "
            f"{'that one' if len(newer) == 1 else 'those'} first, newest first.\n\n"
            + listing
        )

    kind = entry["kind"]
    when = _when(entry)
    pairs = entry["renames"]
    if kind in (FOLDER_MOVE, FOLDER_RENAME):
        return await undo_folder(entry, change, listing, when, confirm, preview_code)

    # Checked BEFORE anything moves, so the preview tells the truth about what
    # confirm would do. lexists, not exists: a shortcut is checked itself, not
    # the file it points to, which may be part of the same change.
    restorable: list[tuple[Path, Path, dict]] = []
    taken: list[tuple[str, dict]] = []
    gone: list[str] = []
    # Not gone: kept, so they can be put back once the drive is plugged in again.
    unplugged: list[tuple[str, dict]] = []
    drive_hint = ""
    for pair in pairs:
        old, new = Path(pair["from"]), Path(pair["to"])
        if drive_missing(new) or drive_missing(old):
            where = new if drive_missing(new) else old
            unplugged.append((f"{new.name} -- the drive {where} is on isn't connected", pair))
            drive_hint = drive_hint or renamed_drive_hint(where)
        elif not os.path.lexists(new):
            gone.append(f"{new} -- no longer there; moved, renamed or deleted since")
        elif os.path.lexists(old):
            taken.append((f"{new.name} -- cannot restore, {old.name} already exists", pair))
        else:
            restorable.append((old, new, pair))

    restores = [(new, old) for old, new, _ in restorable]
    # The files that would leave the history are part of the yes too: one that
    # goes missing after the preview was shown there as staying.
    action = "\n".join([f"undo {entry['id']}", *gone])
    states = {new: file_state(new) for new, _ in restores}
    done_word = "moved" if kind in (FILE_MOVE, FOLDER_MOVE) else "renamed"
    stop = ""
    if confirm and (restores or gone):
        stop = _turned_down(why_not_approved(preview_code, action, restores), done_word)

    if not confirm or stop:
        result = stop + listing + f"\nPREVIEW -- Undo change {change}, from {when}:\n\n"
        folder = None
        for old, new, _ in restorable:
            if kind == FILE_RENAME:
                if new.parent != folder:
                    folder = new.parent
                    result += f"In {os.path.join(folder, '')}\n"
                result += f"  {new.name}\n  -> {old.name}\n\n"
            else:
                result += f"  {new}\n  -> {old}\n\n"
        if taken:
            result += f"{len(taken)} file(s) CANNOT be restored now and will be skipped:\n"
            result += "".join(f"  - {note}\n" for note, _ in taken)
            result += "  They stay in the history, so a later undo can try them again.\n\n"
        if unplugged:
            result += (
                f"{len(unplugged)} file(s) are on a drive that isn't connected; kept in the "
                "history:\n"
            )
            result += "".join(f"  - {note}\n" for note, _ in unplugged)
            result += "  Plug the drive in and ask again to put them back. "
            result += drive_hint + "\n\n"
        if gone:
            result += (
                f"{len(gone)} file(s) can't be restored and will be removed from the history:\n"
            )
            result += "".join(f"  - {note}\n" for note in gone)
            result += "\n"
        if not restores and not gone:
            return result + "Nothing can be restored from this change now."
        if not restores:
            # Still a yes to ask for: removing them is what stops undo getting stuck.
            return result + _approval_lines(
                action, [], "remove these from the history", button="Remove from the history"
            ).lstrip("\n")
        doing = "Renaming" if kind == FILE_RENAME else "Moving"
        return result + _approval_lines(
            action, restores, f"put {these_files(restores)} back", doing, "Undo this change"
        ).lstrip("\n")

    restored = 0
    errors: list[str] = []
    # Anything not put back stays so a later undo can retry it; files that are
    # gone are dropped, so they never block the changes before them.
    unreversed = [pair for _, pair in taken] + [pair for _, pair in unplugged]
    for old, new, pair in restorable:
        try:
            # Asked again for each file: on macOS and Linux a rename replaces
            # whatever has taken the old name since the check above.
            if os.path.lexists(old):
                raise FileExistsError(f"cannot restore, {old.name} already exists")
            state = file_state(new)
            if state is None:
                raise FileNotFoundError("no longer there")
            if state != states[new]:
                raise ValueError(_CHANGED)
            _restore(kind, new, old)
            restored += 1
        except Exception as e:
            errors.append(f"{new.name}: {e}")
            unreversed.append(pair)

    saved = finish_change(entry["id"], unreversed)

    result = f"Restored {restored}/{len(pairs)} file(s) from the change made at {when}\n"
    if taken:
        result += f"\n{len(taken)} skipped:\n" + "".join(f"  - {note}\n" for note, _ in taken)
    if unplugged:
        result += f"\nOn a drive that isn't connected, so kept in the history ({len(unplugged)}):\n"
        result += "".join(f"  - {note}\n" for note, _ in unplugged)
    if gone:
        result += f"\nRemoved from the history ({len(gone)}):\n"
        result += "".join(f"  - {note}\n" for note in gone)
    if errors:
        result += f"\n{len(errors)} error(s):\n" + "".join(f"  - {err}\n" for err in errors)
    if not saved:
        result += (
            "\nWARNING: The undo history could not be updated, so it still lists the "
            "files put back. A later undo checks each file on the disk and skips them.\n"
        )
    elif unreversed:
        result += (
            "\nThe entries that could not be restored are kept in the history, "
            "so undo_change() can retry them once the obstruction is cleared.\n"
        )
    return result
