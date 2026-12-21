"""Organize tools: collect_samples, copy_samples, collect_search_results, sort_samples, rename_with_metadata."""

import json
import os
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Union

from ._listing import code_line
from ._query import (
    ANALYSIS_SECONDS,
    SOURCE_DETECTED,
    UNREADABLE_AIFF_CODEC_REASON,
    extract_bpm_from_filename,
    file_tokens,
    is_ableton_compressed_aiff,
    match_query,
    nothing_heard,
    parse_query,
)
from ._rename_log import (
    FILE_MOVE,
    FILE_RENAME,
    HistoryError,
    begin_change,
    finish_change,
)
from . import _shared
from ._shared import (
    SAMPLE_SUFFIXES,
    Place,
    ask_for_yes,
    audio_warming_message,
    check_destination,
    choose_place,
    copy_or_move,
    file_state,
    for_assistant,
    get_libraries,
    get_saved_list,
    identify_library,
    installed_program,
    is_leftover,
    is_plain_name,
    note_names,
    parse_filepaths,
    parse_result_numbers,
    same_drive,
    same_folder,
    save_preview,
    search_all_libraries,
    set_last_search_results,
    stays_inside,
    why_not_approved,
)


# Why a file is passed over when it is not the version the preview showed.
_CHANGED = "it changed after the preview, so it was left as it was"
# Why a file is passed over when it has gone since the preview.
_GONE = "no longer there; moved, renamed or deleted after the preview"

# The most file names written out in one list at the end of a message. The
# list's heading always gives the full number.
NAMES_SHOWN = 10


class _Job(NamedTuple):
    """One file and the folder it is headed for.

    ``name`` is a name the user asked for, ``problem`` why the one they asked
    for can't be used (the file then stays where it is).
    """

    src: Path
    dest_dir: Path
    name: str = ""
    problem: str = ""


@dataclass
class _Outcome:
    """What happened to a batch of files, or in a preview what would happen."""

    jobs: list[_Job]
    places: list[Place | None] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # In a plan, the version of each file the preview was about.
    states: list[tuple[int, int] | None] = field(default_factory=list)
    # Why a move was turned down before any file was touched, or "".
    refused: str = ""
    # Whether the undo history was updated with what the move really did.
    history_saved: bool = True

    @property
    def done(self) -> int:
        return len(self.changes)

    @property
    def changes(self) -> list[tuple[Path, Path]]:
        """Each file that does not stay put, with its new path."""
        return [
            (job.src, place.target)
            for job, place in zip(self.jobs, self.places)
            if place and place.target
        ]


def _once(files: list[tuple]) -> tuple[list[tuple], str]:
    """Drop a file listed more than once, and say which. The path comes first in
    each entry. A move would otherwise fail on the second one, and a copy would
    report it as already there."""
    kept: list[tuple] = []
    repeats: list[str] = []
    seen: set[tuple] = set()
    for entry in files:
        path = Path(entry[0]).absolute()
        try:
            key = _listing_key(path)
        except OSError:
            key = (str(path),)
        if key in seen:
            repeats.append(path.name)
        else:
            seen.add(key)
            kept.append(entry)
    return kept, _name_list("Listed more than once, counted once", repeats)


def _place_for(job: _Job, promised: dict[str, Path] | None = None) -> Place:
    """Where one job's file would land, with the name the user asked for."""
    if job.problem:
        return Place(None, problem=job.problem)
    return choose_place(job.src, job.dest_dir, promised, wanted=job.name)


def _plan(jobs: list[_Job]) -> _Outcome:
    """What would happen to each file. Touches nothing."""
    promised: dict[str, Path] = {}
    return _Outcome(
        jobs,
        [_place_for(job, promised) for job in jobs],
        states=[file_state(job.src) for job in jobs],
    )


# A leave_out of numbers alone: "3", "1,4" or "2-5, 7".
_NUMBERS_ONLY = re.compile(r"[\d,\-\s]*\d[\d,\-\s]*")
# One part of it that can be read: a number, or a range of two.
_NUMBER_PART = re.compile(r"\d+(\s*-\s*\d+)?")


def _numbers_text(leave_out) -> str | None:
    """``leave_out`` as text of numbers alone, or None when it is not that.
    A list whose items are all numbers, or numbers-only text, counts too."""
    if isinstance(leave_out, str):
        return leave_out if _NUMBERS_ONLY.fullmatch(leave_out) else None
    if isinstance(leave_out, list) and leave_out and all(
        (isinstance(item, int) and not isinstance(item, bool))
        or (isinstance(item, str) and _NUMBERS_ONLY.fullmatch(item))
        for item in leave_out
    ):
        return ",".join(str(item) for item in leave_out)
    return None


def _leave_out_numbers(text: str, highest: int | None) -> list[str]:
    """Numbers to leave out, each as text, then any part that can't be read
    (such as "5-"), as it was typed, so the preview lists it as ignored."""
    numbers: list[str] = []
    unreadable: list[str] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if _NUMBER_PART.fullmatch(part):
            numbers += [str(n) for n in parse_result_numbers(part, highest)]
        else:
            unreadable.append(part)
    return numbers + unreadable


def _parse_choices(
    new_names, leave_out, numbered: bool = False, highest: int | None = None
) -> tuple[dict[str, str], list[str], str]:
    """``new_names`` as a dict and ``leave_out`` as a list, or why not.

    Where the list is ``numbered``, a leave_out of numbers alone is read as
    result numbers are, ranges included, so "2-4" leaves out three files.
    ``highest`` is the list's last number: a range goes one past it at most.
    """
    names = new_names if new_names not in (None, "") else {}
    if isinstance(names, str):
        try:
            names = json.loads(names)
        except ValueError:
            names = None
    if not isinstance(names, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in names.items()
    ):
        return {}, [], (
            "ERROR: new_names must be a JSON object from each file's full path to the name "
            'it should get, for example {"/Samples/909 Kit/kick.wav": "909 kick"}. '
            "Nothing was copied or moved."
        )
    numbers = _numbers_text(leave_out) if numbered else None
    if numbers is not None:
        return names, _leave_out_numbers(numbers, highest), ""
    return names, parse_filepaths(leave_out) if leave_out else [], ""


def _check_name(name: str, src: Path) -> tuple[str, str]:
    """The full name to give ``src``, or why ``name`` can't be one.

    A name without an extension keeps the file's own. A different audio or
    MIDI extension is refused: changing the name does not convert the file.
    """
    name = name.strip()
    if (
        not name
        or not is_plain_name(name)
        or name.startswith(".")
        or any(ord(c) < 32 for c in name)
    ):
        return "", (
            f"'{name}' can't be used as a name: it is empty, starts with a dot, or has "
            "a slash or colon"
        )
    suffix = Path(name).suffix.lower()
    if suffix == src.suffix.lower():
        return name, ""
    if suffix in SAMPLE_SUFFIXES:
        return "", f"renaming {src.suffix} to {suffix} doesn't convert the sound"
    return name + src.suffix, ""


def _path_key(path: Path) -> str:
    """Equal for two spellings of the same full path."""
    full = os.path.normcase(os.path.abspath(os.path.expanduser(str(path).strip())))
    return unicodedata.normalize("NFC", full)


def _choices(
    paths: list[Path], numbers: list[int] | None, names: dict[str, str], leave_out: list[str]
) -> tuple[list[int], list[str], list[str], str]:
    """Apply the user's own names and the files they left out.

    Each file is found by its full path or, where the list is numbered, by its
    number. Returns which files stay (their positions), the name and the
    problem for each of those, and a note for the preview and reply.
    """
    found: dict[str, int] = {}
    for i, path in enumerate(paths):
        found[_path_key(path)] = i
        if numbers:
            found[str(numbers[i])] = i

    def find(key: str) -> int | None:
        key = key.strip()
        if numbers and key.isdigit():
            return found.get(key)
        return found.get(_path_key(Path(key)))

    out: set[int] = set()
    left_out: list[str] = []
    unknown: list[str] = []
    for key in leave_out:
        i = find(key)
        if i is None:
            unknown.append(key)
        elif i not in out:
            out.add(i)
            left_out.append(str(paths[i]))
    given: dict[int, tuple[str, str]] = {}
    for key, name in names.items():
        i = find(key)
        if i is None:
            unknown.append(key)
        elif i not in out:
            given[i] = _check_name(name, paths[i])
    kept = [i for i in range(len(paths)) if i not in out]
    note = _name_list("Left out, as asked", left_out) + _name_list(
        "Not in this list, so ignored", unknown
    )
    return (
        kept,
        [given.get(i, ("", ""))[0] for i in kept],
        [given.get(i, ("", ""))[1] for i in kept],
        note,
    )


def _approve(
    jobs: list[_Job], move: bool, confirm: bool, preview_code: str
) -> tuple[_Outcome | None, str]:
    """The plan, and why a go-ahead is turned down ("" when it is not).

    A copy leaves the originals alone, so it can run without a preview and then
    has no plan.
    """
    if confirm and not move:
        return None, ""
    plan = _plan(jobs)
    if not confirm or not plan.done:
        return plan, ""
    return plan, _turned_down(why_not_approved(preview_code, "move", plan.changes), "moved")


def _turned_down(reason: str, done: str) -> str:
    """What goes above the preview that is shown instead of doing the work."""
    if not reason:
        return ""
    # About the attempt before, so not for the card of the new preview.
    return for_assistant(
        f"NOT DONE: nothing was {done}, because {reason}. "
        "This is the preview of what would happen now.\n\n"
    )


def _transfer(jobs: list[_Job], move: bool, plan: _Outcome | None = None) -> _Outcome:
    """Copy or move each file, recording what really happened to it.

    With a ``plan``, each file goes exactly where the approved preview said or
    stays where it is. Without one, its place is chosen just before it is
    written, so the reply is right even if the folder changed since the preview.
    """
    outcome = _Outcome(jobs)
    # A move is written down before the first file goes, so none ever moves
    # without the record that undoes it. Copies are not recorded: undoing one
    # would mean deleting files, and the reply already says where they went.
    change_id = ""
    if move and plan and plan.changes:
        try:
            change_id = begin_change(FILE_MOVE, plan.changes)
        except HistoryError as e:
            outcome.refused = (
                f"NOT DONE: nothing was moved, because {e}. Without it the move could "
                "not be undone.\nCheck that Digr's settings folder can be written to, "
                "then ask again."
            )
            return outcome
    for i, job in enumerate(jobs):
        try:
            place = plan.places[i] if plan else _place_for(job)
            if place.problem:
                raise ValueError(f"left where it was: {place.problem}")
            if plan:
                _check_still_as_planned(job.src, place, plan.states[i])
            copy_or_move(job.src, job.dest_dir, move=move, place=place)
            outcome.places.append(place)
        except Exception as e:
            outcome.places.append(None)
            outcome.errors.append(f"{job.src.name}: {e}")
    if change_id:
        # Only files that really moved. One left in both places is not undone:
        # its original is still where it was.
        outcome.history_saved = finish_change(change_id, outcome.changes)
    return outcome


def _undo_note(outcome: _Outcome, move: bool) -> str:
    """How the reply to a move ends: the way to reverse it, or why there is none."""
    if not move or not outcome.done:
        return ""
    if not outcome.history_saved:
        return (
            "\nWARNING: The undo history was saved before moving, but could not be "
            "updated afterwards with what happened. undo_change() still checks each "
            "file on the disk before moving it back.\n"
        )
    return "\nTo move these back, call undo_change().\n"


def _check_still_as_planned(src: Path, place: Place, state: tuple[int, int] | None) -> None:
    """Stop one file of an approved move if things are no longer as shown.

    Asked just before each file, because the files before it can take long
    enough for this one or the folder to change, or can fail to arrive.
    """
    if place.target is None:
        if not os.path.lexists(place.existing):
            raise FileNotFoundError(
                f"left where it was. The preview expected {place.existing.name} in that "
                "folder with the same contents, but it is not there"
            )
        return
    if os.path.lexists(place.target):
        raise FileExistsError(
            f"{place.target.name} appeared in that folder after the preview, "
            "so this file was left where it was"
        )
    now = file_state(src)
    if now is None:
        raise FileNotFoundError(_GONE)
    if now != state:
        raise ValueError(_CHANGED)


def _why_left(src: Path, place: Place) -> str:
    if place.problem:
        return place.problem
    if place.existing == src:
        return "already in this folder"
    return f"same contents as {place.existing.name} in that folder"


def _mark(src: Path, place: Place) -> str:
    """What a preview adds to a file's own line when it will not simply land."""
    if place.target is None:
        return f" -> will be left alone ({_why_left(src, place)})"
    if place.chosen:
        return f" -> will be saved as {place.target.name} (the name asked for)"
    if place.target.name != src.name:
        return f" -> will be saved as {place.target.name} (a different file has that name)"
    return ""


def _move_list(plan: _Outcome, dest_path: Path, numbers: Sequence[int | None]) -> str:
    """Every file of a move, under the folder it comes from, with where it goes.

    Two files can share a name, so the folder is what tells them apart.
    """
    note_names(job.src for job in plan.jobs)
    text = ""
    folder = None
    for number, job, place in zip(numbers, plan.jobs, plan.places):
        if job.src.parent != folder:
            folder = job.src.parent
            text += f"From {os.path.join(folder, '')}\n"
        text += f"  {f'{number}.' if number else '-'} {job.src.name}"
        if place.target and job.dest_dir != dest_path:
            text += f" -> {job.dest_dir.relative_to(dest_path)}{os.sep}"
        text += f"{_mark(job.src, place)}\n"
    return text


def _by_folder(plan: _Outcome) -> _Outcome:
    """The same plan, with files from one folder side by side."""
    order: dict[Path, list[int]] = {}
    for i, job in enumerate(plan.jobs):
        order.setdefault(job.src.parent, []).append(i)
    together = [i for group in order.values() for i in group]
    return _Outcome([plan.jobs[i] for i in together], [plan.places[i] for i in together])


def _name_list(heading: str, lines: list[str]) -> str:
    """A headed list with its full count, cut off after a few names."""
    if not lines:
        return ""
    text = f"\n{heading} ({len(lines)}):\n"
    for line in lines[:NAMES_SHOWN]:
        text += f"  - {line}\n"
    if len(lines) > NAMES_SHOWN:
        text += f"  ... and {len(lines) - NAMES_SHOWN} more\n"
    return text


def _notes(outcome: _Outcome, dest_path: Path, preview: bool = False) -> str:
    """Name the files that did not simply land under their own name."""
    renamed = []
    as_shown = []
    as_asked = []
    left_alone = []
    for job, place in zip(outcome.jobs, outcome.places):
        if place is None:
            continue
        # The folder is part of the name when the files go to several.
        name = (job.dest_dir.relative_to(dest_path) / job.src.name).as_posix()
        if place.target is None:
            left_alone.append(f"{name}: {_why_left(job.src, place)}")
        elif place.chosen:
            as_asked.append(f"{name} -> {place.target.name}")
        elif place.target.name != job.src.name:
            # The file expected under that name may have failed to arrive.
            taken = preview or os.path.lexists(job.dest_dir / job.src.name)
            (renamed if taken else as_shown).append(f"{name} -> {place.target.name}")
    saved = "Will be saved" if preview else "Saved"
    left = "Will be left where they are" if preview else "Left where they were"
    return _name_list(
        f"{saved} under a new name, because a different file has that name", renamed
    ) + _name_list("Saved under the new name the preview showed", as_shown) + _name_list(
        f"{saved} under the name asked for", as_asked
    ) + _name_list(left, left_alone)


def these_files(changes: list[tuple[Path, Path]]) -> str:
    return "this file" if len(changes) == 1 else f"these {len(changes)} files"


def _approval_lines(
    action: str, changes: list[tuple[Path, Path]], what: str, doing: str = "", button: str = ""
) -> str:
    """What the user needs to know before a yes, and the code that carries it.

    ``what`` ends the instruction to go ahead: "move them", "put this file back".
    The action itself can't: an undo's holds Digr's own number for the change.
    """
    doing = doing or ("Moving" if action == "move" else "Renaming")
    text = ""
    if changes:
        libraries = Counter(identify_library(old) for old, _ in changes)
        text = f"\n{doing} {len(changes)} file(s) from: "
        text += ", ".join(f"{name} ({count})" for name, count in libraries.most_common())
    programs = Counter(filter(None, (installed_program(old) for old, _ in changes)))
    if programs:
        text += (
            f"\nWARNING: {programs.total()} of these files are inside an installed program "
            f"({', '.join(programs)}). {doing} them can break it, and any project that "
            "uses them. Copying is safe."
        )
    files = f"{len(changes)} file{'' if len(changes) == 1 else 's'}"
    code = save_preview(action, changes, button=button or f"{action.capitalize()} {files}")
    return text + "\n\n" + ask_for_yes(
        code, f"call again with confirm=true and this preview_code to {what}."
    )


# Windows refuses a path this long unless long paths have been switched on.
WINDOWS_PATH_LIMIT = 260

# Over a list of Digr's temporary names in a destination. Not "safe to delete":
# one may be a move that is still going, or the only copy after a crash.
LEFTOVERS_HEADING = (
    "Unfinished copies found in the destination. One may belong to a move that is still "
    "going, or be the only copy after a crash: check before deleting it"
)

# Said before every move or rename of files a project could be using.
PROJECTS_LINE = "Projects that use {these} may not find {them} after the {change}."


def _left_alone_line(plan: _Outcome) -> str:
    """Under a preview's heading: how many listed files will not go anywhere."""
    left = len(plan.jobs) - plan.done
    return f"   ({left} more will be left alone, as marked below)\n" if left else ""


def _relative_shortcut(path: Path) -> bool:
    """True for a shortcut that points to a place relative to its own folder."""
    try:
        return os.path.islink(path) and not os.path.isabs(os.readlink(path))
    except OSError:
        return False


def _warnings(plan: _Outcome, move: bool) -> str:
    """What a copy or move preview must point out before the go-ahead."""
    changes = plan.changes
    text = ""

    leftovers = sorted(
        str(folder / name)
        for folder in {target.parent for _, target in changes}
        if os.path.isdir(folder)
        for name in os.listdir(folder)
        if is_leftover(name)
    )
    if leftovers:
        text += _name_list(LEFTOVERS_HEADING, leftovers)

    if _shared.ON_WINDOWS:
        long_paths = [str(t) for _, t in changes if len(str(t)) >= WINDOWS_PATH_LIMIT]
        text += _name_list(
            f"WARNING: these paths would be {WINDOWS_PATH_LIMIT} characters or longer, "
            "which Windows may refuse. A shorter destination folder avoids it",
            long_paths,
        )

    if move:
        shortcuts = [
            str(src) for src, target in changes
            if _relative_shortcut(src) and not same_folder(src.parent, target.parent)
        ]
        text += _name_list(
            "WARNING: these shortcuts point to a place relative to their own folder, "
            "so after the move they will point nowhere",
            shortcuts,
        )

    if _shared.ON_MAC and (
        not move or any(not same_drive(src.parent, t.parent) for src, t in changes)
    ):
        where = "the copies" if not move else "files moved to another drive"
        text += f"\nNote: Finder tags and comments won't come along to {where}.\n"

    if move:
        text += "\n" + PROJECTS_LINE.format(these="these files", them="them", change="move") + "\n"
    return text


def _what_next(plan: _Outcome, move: bool) -> str:
    """How a preview ends: ask for the go-ahead, or say there is nothing to do."""
    verb = "move" if move else "copy"
    if not plan.jobs:
        return f"\nNothing to {verb}."
    if not plan.done:
        if any(place.problem for place in plan.places):
            return f"\nNothing to {verb}: see the reasons marked above."
        return f"\nNothing to {verb}: the files are already there."
    warnings = _warnings(plan, move)
    if not move:
        return warnings + "\nACTION REQUIRED: Call again with confirm=true to execute this copy."
    return warnings + _approval_lines("move", plan.changes, "move them") + (
        "\nThis moves the files out of their current folders. Digr can undo it."
    )


def _collect_dir(src: Path, library_name: str, dest_path: Path, flatten: bool) -> Path:
    """The folder a collected file goes to: its own subfolder unless flattened."""
    library = get_libraries().get(library_name)
    if flatten or library is None:
        return dest_path
    try:
        return dest_path / src.parent.relative_to(library)
    except ValueError:
        return dest_path


async def collect_samples(
    keyword: str,
    destination: str,
    max_results: int = 50,
    move: bool = False,
    flatten: bool = False,
    confirm: bool = False,
    preview_code: str = "",
    new_names: dict[str, str] | str | None = None,
    leave_out: list[str] | str | None = None,
) -> str:
    """Copy or move samples matching a keyword into a destination folder.

    destination must be a full folder path, or start with ~ for the home folder.
    First call returns a PREVIEW. Call again with confirm=true to execute.
    A move also needs the preview_code its preview printed: show the user the preview and
    get their yes first. Without that code, or if anything changed since, nothing is moved.
    To take only some of the files in the preview, use collect_search_results with
    their numbers and the search code the preview prints.
    new_names: optional JSON object from a file's full path to the name it should get
    (a name without an extension keeps the file's own). leave_out: optional list of full
    paths to leave out. A name asked for that is taken is refused, never numbered.
    Any other file whose name is taken in the destination is saved as 'name (Folder).ext',
    after the folder it came from. A move can be undone with undo_change; copies are not
    recorded.
    """
    dest_path, dest_error = check_destination(destination)
    if dest_error:
        return dest_error
    names, out, choice_error = _parse_choices(new_names, leave_out)
    if choice_error:
        return choice_error

    matches = search_all_libraries(keyword, max_results)
    if not matches:
        return f"No samples found matching '{keyword}' across all libraries"

    action = "MOVE" if move else "COPY"
    matches, repeat_note = _once(matches)
    if move:
        # In the order they are shown, so the numbers run on from folder to folder.
        groups: dict[Path, list[tuple[str, str]]] = {}
        for match in matches:
            groups.setdefault(Path(match[0]).parent, []).append(match)
        matches = [match for group in groups.values() for match in group]
    kept, given, problems, choice_note = _choices(
        [Path(path) for path, _ in matches], None, names, out
    )
    matches = [matches[i] for i in kept]
    repeat_note += choice_note
    jobs = [
        _Job(
            Path(path), _collect_dir(Path(path), library_name, dest_path, flatten), name, problem
        )
        for (path, library_name), name, problem in zip(matches, given, problems)
    ]

    plan, stop = _approve(jobs, move, confirm, preview_code)
    if not confirm or stop:
        result = stop + f"PREVIEW -- {action} {plan.done} samples to:\n"
        result += f"   {dest_path}\n" + _left_alone_line(plan)
        if flatten:
            result += "   (flatten: all files into one folder)\n"
        if move:
            result += "\n" + _move_list(plan, dest_path, range(1, len(matches) + 1))
        else:
            result += "\nFiles:\n"
            for i, ((path, library_name), place) in enumerate(zip(matches, plan.places), 1):
                result += f"  {i}. {Path(path).name} ({library_name}){_mark(Path(path), place)}\n"
        result += repeat_note
        if plan.done:
            # Saved as printed, so a number picked from this list means the file
            # beside it and not one from an earlier search.
            code = set_last_search_results(matches, f"files found for '{keyword}'")
            result += "\n" + for_assistant(
                f"{code_line(code)}\n"
                "To take only some of these, use collect_search_results with their "
                "numbers and this code. They go straight into the destination folder.\n"
            )
        return result + _what_next(plan, move)

    # Execute mode
    outcome = _transfer(jobs, move, plan)
    if outcome.refused:
        return outcome.refused

    action_past = "moved" if move else "copied"
    result = f"{action_past.capitalize()} {outcome.done}/{len(matches)} samples to {dest_path}\n"
    result += _notes(outcome, dest_path) + repeat_note
    if outcome.errors:
        result += f"\n{len(outcome.errors)} errors:\n"
        for err in outcome.errors:
            result += f"  - {err}\n"
    return result + _undo_note(outcome, move)


async def copy_samples(
    filepaths: Union[list[str], str],
    destination: str,
    move: bool = False,
    confirm: bool = False,
    preview_code: str = "",
    new_names: dict[str, str] | str | None = None,
    leave_out: list[str] | str | None = None,
) -> str:
    """Copy or move specific audio files by their exact file paths into a destination folder.

    destination must be a full folder path, or start with ~ for the home folder.
    First call returns a PREVIEW. Call again with confirm=true to execute.
    A move also needs the preview_code its preview printed: show the user the preview and
    get their yes first. Without that code, or if anything changed since, nothing is moved.
    Accepts filepaths as a JSON array of strings.
    new_names: optional JSON object from a file's full path to the name it should get
    (a name without an extension keeps the file's own). leave_out: optional list of full
    paths to leave out. A name asked for that is taken is refused, never numbered.
    Any other file whose name is taken in the destination is saved as 'name (Folder).ext',
    after the folder it came from. A move can be undone with undo_change; copies are not
    recorded.
    """
    paths = parse_filepaths(filepaths)
    if not paths:
        return "ERROR: No file paths provided"

    dest_path, dest_error = check_destination(destination)
    if dest_error:
        return dest_error
    names, out, choice_error = _parse_choices(new_names, leave_out)
    if choice_error:
        return choice_error

    action = "MOVE" if move else "COPY"

    # Validate all paths and identify their libraries
    file_info: list[tuple[Path, str]] = []
    missing: list[str] = []
    folders: list[str] = []
    for filepath in paths:
        # In full, so the preview never shows a folder as "./".
        src = Path(filepath).absolute()
        if not src.exists():
            missing.append(filepath)
            continue
        if src.is_dir():
            folders.append(str(src))
            continue
        library_name = identify_library(src)
        file_info.append((src, library_name))

    folder_note = _name_list("Folders, not files, so left alone", folders)
    if folders:
        folder_note += (
            "List what is in a folder with list_all_samples_in_folder, then choose files "
            "from that list.\n"
        )
    if not file_info and missing:
        return (
            "ERROR: None of the provided files exist:\n"
            + "\n".join(f"  - {m}" for m in missing)
            + ("\n" + folder_note if folders else "")
        )
    if not file_info:
        return f"ERROR: Nothing was copied or moved.\n{folder_note}"

    file_info, repeat_note = _once(file_info)
    kept, given, problems, choice_note = _choices(
        [src for src, _ in file_info], None, names, out
    )
    file_info = [file_info[i] for i in kept]
    repeat_note += choice_note + folder_note
    jobs = [
        _Job(src, dest_path, name, problem)
        for (src, _), name, problem in zip(file_info, given, problems)
    ]

    plan, stop = _approve(jobs, move, confirm, preview_code)
    if not confirm or stop:
        result = stop + f"PREVIEW -- {action} {plan.done} file(s) to:\n"
        result += f"   {dest_path}\n" + _left_alone_line(plan) + "\n"
        if move:
            result += _move_list(plan, dest_path, range(1, len(file_info) + 1))
        else:
            result += "Files:\n"
            for i, ((src, lib_name), place) in enumerate(zip(file_info, plan.places), 1):
                result += f"  {i}. {src.name} ({lib_name}){_mark(src, place)}\n"
        if missing:
            result += f"\n{len(missing)} file(s) not found (will be skipped):\n"
            for m in missing:
                result += f"  - {m}\n"
        return result + repeat_note + _what_next(plan, move)

    # Execute mode
    outcome = _transfer(jobs, move, plan)
    if outcome.refused:
        return outcome.refused

    action_past = "moved" if move else "copied"
    result = f"{action_past.capitalize()} {outcome.done}/{len(file_info)} file(s) to {dest_path}\n"
    if missing:
        result += f"Skipped {len(missing)} missing file(s)\n"
    result += _notes(outcome, dest_path) + repeat_note
    if outcome.errors:
        result += f"\n{len(outcome.errors)} error(s):\n"
        for err in outcome.errors:
            result += f"  - {err}\n"
    return result + _undo_note(outcome, move)


async def collect_search_results(
    result_numbers: str,
    destination: str,
    move: bool = False,
    confirm: bool = False,
    search_code: str = "",
    preview_code: str = "",
    new_names: dict[str, str] | str | None = None,
    leave_out: list[str] | str | None = None,
) -> str:
    """Copy or move specific samples from a search or folder listing by result number.

    Call search_samples (or search_samples_by_bpm, or list_all_samples_in_folder) first, then
    use the result numbers it printed (e.g., '1,3,7' or '1-5') to select files. Each number
    means the file printed beside it; a file's full path is the folder line above it plus
    its name.
    search_code is REQUIRED: the "Search code" printed under that same list. Without it
    nothing is copied, because the numbers could belong to another chat's search.
    destination must be a full folder path, or start with ~ for the home folder.
    First call returns a PREVIEW. Call again with confirm=true to execute.
    A move also needs the preview_code its preview printed: show the user the preview and
    get their yes first. Without that code, or if anything changed since, nothing is moved.
    new_names: optional JSON object from a result number or full path to the name it should get
    (a name without an extension keeps the file's own). leave_out: optional list of result numbers or full
    paths to leave out. A name asked for that is taken is refused, never numbered.
    Any other file whose name is taken in the destination is saved as 'name (Folder).ext',
    after the folder it came from. A move can be undone with undo_change; copies are not
    recorded.
    """
    saved = get_saved_list(search_code)
    names, out, choice_error = _parse_choices(
        new_names, leave_out, numbered=True, highest=len(saved.results) if saved else None
    )
    if choice_error:
        return choice_error
    if saved is None:
        # Never offers a code here: the newest one may be another chat's.
        problem = (
            f"There is no saved list with the search code '{search_code.strip()}'"
            if search_code.strip()
            else "No search code was given, so there is no telling which list these "
            "numbers are from"
        )
        return (
            f"ERROR: {problem}. Nothing was copied or moved.\n"
            "Hint: Use the code printed under the list the numbers came from. If it is "
            "gone, run search_samples(keyword=\"your keyword\") (or "
            "list_all_samples_in_folder) again and use the numbers and code it prints."
        )
    listed = saved.results
    source = f"From: {saved.label}\n" if saved.label else ""

    dest_path, dest_error = check_destination(destination)
    if dest_error:
        return dest_error

    indices = parse_result_numbers(result_numbers, highest=len(listed))
    if not indices:
        return (
            f"ERROR: Could not parse result numbers from '{result_numbers}'. "
            "Use comma-separated numbers like '1,3,7' or ranges like '1-5'."
        )

    # Each file keeps the number it was printed with, so the preview shows the
    # same numbers as the list.
    selected: list[tuple[str, str, int]] = []
    invalid: list[int] = []
    for num in indices:
        idx = num - 1
        if 0 <= idx < len(listed):
            selected.append((*listed[idx], num))
        else:
            invalid.append(num)

    if not selected:
        return (
            f"ERROR: None of the result numbers are valid. "
            f"That list has {len(listed)} results (1-{len(listed)})."
        )

    action = "MOVE" if move else "COPY"

    selected, repeat_note = _once(selected)
    if invalid:
        numbers = ", ".join(str(n) for n in invalid)
        repeat_note = f"\nInvalid result numbers (skipped): {numbers}\n" + repeat_note
    # The list can be older than the folder it describes.
    gone = [
        (f"{number}. {Path(p).name}", "a broken shortcut: what it points to is gone"
         if os.path.islink(p) else "no longer there")
        for p, _, number in selected
        if not os.path.isfile(p)
    ]
    selected = [entry for entry in selected if os.path.isfile(entry[0])]
    kept, given, problems, choice_note = _choices(
        [Path(path) for path, _, _ in selected], [n for _, _, n in selected], names, out
    )
    selected = [selected[i] for i in kept]
    repeat_note += choice_note
    jobs = [
        _Job(Path(path), dest_path, name, problem)
        for (path, _, _), name, problem in zip(selected, given, problems)
    ]

    plan, stop = _approve(jobs, move, confirm, preview_code)
    if not confirm or stop:
        result = stop + f"PREVIEW -- {action} {plan.done} file(s) to:\n"
        result += f"   {dest_path}\n" + _left_alone_line(plan) + f"{source}\n"
        if move:
            result += _move_list(plan, dest_path, [number for _, _, number in selected])
        else:
            result += "Files:\n"
            for (path, library_name, number), place in zip(selected, plan.places):
                name = f"{Path(path).name} ({library_name})"
                result += f"  {number}. {name}{_mark(Path(path), place)}\n"
        result += _name_list(
            "No longer there, so they will be skipped",
            [name for name, why in gone if why == "no longer there"],
        ) + _name_list(
            "Broken shortcuts (what they point to is gone), so they will be skipped",
            [name for name, why in gone if why != "no longer there"],
        )
        return result + repeat_note + _what_next(plan, move)

    # Execute mode
    outcome = _transfer(jobs, move, plan)
    if outcome.refused:
        return outcome.refused
    outcome.errors += [f"{name}: {why}" for name, why in gone]

    action_past = "moved" if move else "copied"
    total = len(selected) + len(gone)
    result = f"{action_past.capitalize()} {outcome.done}/{total} file(s) to {dest_path}\n"
    result += source
    result += _notes(outcome, dest_path) + repeat_note
    if outcome.errors:
        result += f"\n{len(outcome.errors)} error(s):\n"
        for err in outcome.errors:
            result += f"  - {err}\n"
    return result + _undo_note(outcome, move)


def _listing_key(path: Path) -> tuple:
    """Equal for two spellings of one file, different for two files.

    The disk's own numbers for the file and its folder see through a folder
    shortcut. The name is part of the key because a linked copy shares the
    file number while having a name of its own to change; capitals and accent
    encoding are evened out because many disks ignore them.
    """
    info = os.lstat(path)
    folder = os.stat(path.parent)
    if not (info.st_ino and folder.st_ino):
        # Some disks have no file numbers, which would make every file look alike.
        return (os.path.normcase(path),)
    name = unicodedata.normalize("NFC", path.name).casefold()
    return (info.st_dev, info.st_ino, folder.st_dev, folder.st_ino, name)


async def rename_with_metadata(
    filepaths: Union[list[str], str],
    prefix: str | None = None,
    include_bpm: bool = False,
    include_key: bool = False,
    confirm: bool = False,
    preview_code: str = "",
) -> str:
    """Rename audio samples by adding a prefix and/or appending detected BPM and musical key.

    First call returns a PREVIEW of old -> new names. Show it to the user. Once they say yes,
    call again with confirm=true and the preview_code it printed. Without that code, or if
    anything changed since, nothing is renamed and a new preview comes back.
    Prefix-only renaming needs no audio analysis. BPM/key detection requires the [audio] extras.
    A file is never renamed onto a name that is already taken: it is skipped and listed.
    Every rename can be undone with undo_change.

    include_bpm and include_key default to FALSE and must be asked for. Both
    write a permanent, un-typed-back change to the user's filenames on the
    strength of an estimate, so they are opt-in rather than assumed. A tempo
    the filename already states is kept as-is and never overwritten; a tempo
    or key already present is not appended a second time.
    """
    needs_audio = include_bpm or include_key

    if needs_audio:
        # If the heavy audio stack is still cold-loading in the background,
        # return a fast note instead of blocking past Claude's 240s timeout.
        warming = audio_warming_message()
        if warming:
            return warming

    audio_engine = None
    if needs_audio:
        try:
            from . import _audio_analysis as audio_engine
        except ImportError:
            return (
                "ERROR: Audio analysis requires the 'audio' extras. "
                "Install with: pip install digr[audio]"
            )

    import warnings

    warnings.filterwarnings("ignore")

    paths = parse_filepaths(filepaths)
    if not paths:
        return "ERROR: No file paths provided"

    if not needs_audio and not prefix:
        return "ERROR: Nothing to do. Provide a prefix, or set include_bpm/include_key to true."

    if prefix and not is_plain_name(prefix):
        return (
            f"ERROR: The prefix '{prefix}' contains a slash or a colon. A prefix only "
            "changes the file's name, never its folder. Nothing was renamed.\n"
            "Ask for a prefix without '/', '\\' or ':'."
        )

    # Analyze all files and build rename plan
    plan: list[tuple[Path, Path, str]] = []
    # New names already promised to an earlier file in this batch, so two files
    # cannot be sent to the same name.
    claimed: dict[str, str] = {}
    listed: set[tuple] = set()
    repeats: list[str] = []
    for filepath in paths:
        # A full path, because the undo log outlives the folder Digr is
        # running from now.
        src = Path(filepath).absolute()
        if not src.exists():
            plan.append((src, src, "FILE NOT FOUND"))
            continue
        if src.is_dir():
            plan.append((src, src, "A FOLDER, NOT A FILE"))
            continue

        try:
            key = _listing_key(src)
            if key in listed:
                repeats.append(src.name)
                continue
            listed.add(key)

            parts = []
            # Tags the file already carries. Reported so the preview explains
            # why it is shorter than the caller asked for, rather than looking
            # as though detection silently failed.
            already: list[str] = []
            stem = src.stem

            if needs_audio and is_ableton_compressed_aiff(str(src)):
                # Never worth a decode attempt -- it can only ever fail --
                # so BPM/key are simply left off rather than raising the raw
                # decode error into the preview.
                already.append(f"BPM/key not available — {UNREADABLE_AIFF_CODEC_REASON}")
            elif needs_audio:
                y, sr = audio_engine.load_audio(str(src), duration=ANALYSIS_SECONDS)
                # Less than the limit loaded means that was all of it.
                whole_file = audio_engine.get_duration(y, sr) < ANALYSIS_SECONDS

                if include_bpm:
                    tempo_result = audio_engine.detect_tempo_with_hint(
                        y, sr=sr, filename=src.name
                    )
                    tempo = tempo_result.tempo
                    if tempo > 0:
                        # Compare as whole numbers: a stem saying "112" and a
                        # result of 112.0 are the same statement.
                        existing_bpm = extract_bpm_from_filename(src.name)
                        if existing_bpm is not None and round(existing_bpm) == round(tempo):
                            already.append(f"{tempo:.0f}bpm already labelled")
                        else:
                            parts.append(f"{tempo:.0f}bpm")
                            # A label-sourced tempo normally dedups above,
                            # since the label came off this same name. If one
                            # reaches here the stem said it in a form the
                            # dedup could not match, so the preview has to say
                            # the number was read rather than measured.
                            if tempo_result.source != SOURCE_DETECTED:
                                already.append("from the filename, not measured")
                    else:
                        labelled = extract_bpm_from_filename(src.name)
                        if labelled is not None:
                            already.append(f"{labelled:.0f}bpm already labelled")
                        else:
                            reason = nothing_heard("rhythm heard", whole_file)
                            already.append(f"no BPM: {reason}")

                if include_key:
                    key_result = audio_engine.detect_key_with_hint(
                        y, sr=sr, filename=src.name
                    )
                    key_names = [
                        "C", "Cs", "D", "Ds", "E", "F",
                        "Fs", "G", "Gs", "A", "As", "B",
                    ]
                    # A key that came off the name is already ON the name.
                    # Appending it back would restate it, and appending a
                    # DETECTED key next to a stated one would sit our estimate
                    # beside the producer's own answer as though both were
                    # findings. Enharmonics normalise, so a stem ending "D#m"
                    # counts as already stating what would append as "Ds".
                    if key_result.pitch is None:
                        reason = nothing_heard("pitched sound", whole_file)
                        already.append(f"no key: {reason}")
                    elif key_result.source != SOURCE_DETECTED:
                        already.append(
                            f"{key_names[key_result.pitch]} already labelled"
                        )
                    else:
                        parts.append(key_names[key_result.pitch])

            suffix = src.suffix
            new_name = prefix + "_" + stem if prefix else stem
            if parts:
                new_name += "_" + "_".join(parts)
            new_name += suffix
            new_path = src.parent / new_name
            if new_path != src:
                # lexists, not exists: a broken shortcut sitting on the name is
                # still a name that rename would replace.
                claim = os.path.normcase(os.path.abspath(new_path))
                if os.path.lexists(new_path):
                    reason = f"{new_name} already exists"
                elif claim in claimed:
                    reason = f"{new_name} is already the new name of {claimed[claim]}"
                else:
                    reason = None
                    claimed[claim] = src.name
                if reason:
                    plan.append((src, src, reason))
                    continue
            info_parts = []
            if prefix:
                info_parts.append(f"prefix: {prefix}")
            if parts:
                info_parts.extend(parts)
            info_parts.extend(already)
            info = " + ".join(info_parts) if info_parts else "no changes"
            plan.append((src, new_path, info))

        except Exception as e:
            plan.append((src, src, f"ANALYSIS ERROR: {e}"))

    repeat_note = (
        f"\nListed more than once, counted once: {', '.join(repeats)}\n" if repeats else ""
    )

    changes = [(old, new) for old, new, _ in plan if old != new]
    states = {old: file_state(old) for old, _ in changes}
    stop = ""
    if confirm and changes:
        stop = _turned_down(why_not_approved(preview_code, "rename", changes), "renamed")

    if not confirm or stop:
        result = stop + "PREVIEW -- Rename plan:\n\n"
        note_names(old for old, _, _ in plan)
        folder = None
        for old, new, info in plan:
            # Two files can share a name, so the folder is what tells them apart.
            if old.parent != folder:
                folder = old.parent
                result += f"In {os.path.join(folder, '')}\n"
            if old == new:
                result += f"  {old.name} -- {info} (SKIPPED)\n"
            else:
                result += f"  {old.name}\n  -> {new.name} ({info})\n\n"
        if repeat_note:
            result += repeat_note + "\n"
        if not changes:
            return result + "Nothing to rename."
        result += PROJECTS_LINE.format(these="these files", them="them", change="rename") + "\n\n"
        result += _approval_lines("rename", changes, f"rename {these_files(changes)}").lstrip("\n")
        result += "\nThis changes the names of the files. Digr can undo it."
        return result

    # Execute mode. Written down before the first file changes, so no rename
    # ever happens without the record that undoes it.
    try:
        change_id = begin_change(FILE_RENAME, changes)
    except HistoryError as e:
        return (
            f"NOT DONE: nothing was renamed, because {e}. Without it the rename "
            "could not be undone.\nCheck that Digr's settings folder can be written "
            "to, then ask again."
        )

    renamed = 0
    errors = []
    # Every file left as it was, with the reason, so the reply accounts for
    # each one and not only for a total.
    not_renamed: list[str] = []
    # Only the renames that actually landed, so the undo log never claims one
    # that did not happen.
    performed: list[tuple[Path, Path]] = []
    for old, new, info in plan:
        if old == new:
            not_renamed.append(f"{old.name}: {info}")
            continue
        # Checked again here, not only in the plan: analysing the other files
        # can take long enough for the name to be taken in the meantime. On
        # macOS and Linux rename would replace that file without a word.
        if os.path.lexists(new):
            not_renamed.append(f"{old.name}: {new.name} already exists")
            continue
        now = file_state(old)
        if now is None:
            not_renamed.append(f"{old.name}: {_GONE}")
            continue
        if now != states[old]:
            not_renamed.append(f"{old.name}: {_CHANGED}")
            continue
        try:
            old.rename(new)
            renamed += 1
            performed.append((old, new))
        except Exception as e:
            errors.append(f"{old.name}: {e}")

    # Recorded for EVERY rename, prefix-only included. A typo in a prefix
    # applied to 500 files needs undo exactly as much as a wrong BPM does.
    saved = finish_change(change_id, performed)

    result = f"Renamed {renamed}/{len(plan)} files\n"
    if not_renamed:
        result += f"\nNot renamed ({len(not_renamed)}):\n"
        for note in not_renamed:
            result += f"  - {note}\n"
    if errors:
        result += f"\n{len(errors)} errors:\n"
        for err in errors:
            result += f"  - {err}\n"
    result += repeat_note
    if renamed and not saved:
        result += (
            "\nWARNING: The undo history was saved before renaming, but could not be "
            "updated afterwards with what happened. undo_change() still checks each file "
            "on the disk before putting it back.\n"
        )
    elif renamed:
        result += "\nTo reverse this, call undo_change().\n"
    else:
        # undo_change would offer the change before this one.
        result += "\nNothing was renamed, so there is nothing new to undo.\n"
    return result


async def sort_samples(
    source_keyword: str,
    destination: str,
    categories: str | None = None,
    max_results: int = 100,
    move: bool = False,
    confirm: bool = False,
    preview_code: str = "",
    new_names: dict[str, str] | str | None = None,
    leave_out: list[str] | str | None = None,
) -> str:
    """Sort samples matching a keyword into categorized subfolders.

    destination must be a full folder path, or start with ~ for the home folder.
    Default categories: Kicks, Snares, Claps, HiHats, Percussion, Bass, FX, Loops, Other.
    First call returns a PREVIEW. Call again with confirm=true to execute.
    A move also needs the preview_code its preview printed: show the user the preview and
    get their yes first. Without that code, or if anything changed since, nothing is moved.
    new_names: optional JSON object from a file's full path to the name it should get
    (a name without an extension keeps the file's own). leave_out: optional list of full
    paths to leave out. A name asked for that is taken is refused, never numbered.
    Any other file whose name is taken in the destination is saved as 'name (Folder).ext',
    after the folder it came from. A move can be undone with undo_change; copies are not
    recorded.
    """
    dest_path, dest_error = check_destination(destination)
    if dest_error:
        return dest_error
    names, out, choice_error = _parse_choices(new_names, leave_out)
    if choice_error:
        return choice_error

    cat_list = [
        c.strip()
        for c in (
            categories or "Kicks,Snares,Claps,HiHats,Percussion,Bass,FX,Loops,Other"
        ).split(",")
    ]
    outside = [c for c in cat_list if not stays_inside(c)]
    if outside:
        return (
            f"ERROR: These categories would put files outside {dest_path}: "
            + ", ".join(f"'{c}'" for c in outside)
            + ". Nothing was copied or moved.\n"
            "Use folder names such as Kicks, or Drums/Kicks for a folder inside another."
        )

    matches = search_all_libraries(source_keyword, max_results)
    if not matches:
        return f"No samples found matching '{source_keyword}' across all libraries"
    matches, repeat_note = _once(matches)
    kept, given, problems, choice_note = _choices(
        [Path(path) for path, _ in matches], None, names, out
    )
    asked = {matches[i][0]: (name, problem) for i, name, problem in zip(kept, given, problems)}
    matches = [matches[i] for i in kept]
    repeat_note += choice_note

    if "Other" in cat_list:
        cat_list.remove("Other")
    cat_list.append("Other")

    # Categorize each file through the same match engine search_samples uses,
    # rather than a raw substring test -- a raw substring test only finds
    # "Kicks" as a path component, so a real file named "kick.wav" (singular,
    # the overwhelmingly common convention) fell through to Other.
    cat_specs = {cat: parse_query(cat) for cat in cat_list if cat != "Other"}
    sorted_files: dict[str, list[tuple[str, str]]] = {cat: [] for cat in cat_list}
    folder_cache: dict = {}
    for path, library_name in matches:
        root = get_libraries().get(library_name)
        bag = file_tokens(path, root=root, folder_cache=folder_cache)
        matched_cat = "Other"
        for cat, spec in cat_specs.items():
            if match_query(spec, bag).matched:
                matched_cat = cat
                break
        sorted_files[matched_cat].append((path, library_name))

    jobs = [
        _Job(Path(path), dest_path / cat, *asked[path])
        for cat, files in sorted_files.items()
        for path, _ in files
    ]

    plan, stop = _approve(jobs, move, confirm, preview_code)
    if not confirm or stop:
        result = stop + f"PREVIEW -- Sort {plan.done} samples into {dest_path}:\n"
        result += _left_alone_line(plan) + "\n"
        for cat, files in sorted_files.items():
            if not files:
                continue
            result += f"  {cat}/ ({len(files)} files)\n"
            if move:
                continue
            for path, lib_name in files[:5]:
                result += f"   - {Path(path).name} ({lib_name})\n"
            if len(files) > 5:
                result += f"   ... and {len(files) - 5} more\n"
            result += "\n"
        if move:
            result += "\n" + _move_list(_by_folder(plan), dest_path, [None] * len(jobs)) + "\n"

        empty_cats = [c for c, f in sorted_files.items() if not f]
        if empty_cats:
            result += f"(Empty categories skipped: {', '.join(empty_cats)})\n\n"

        result = result.rstrip("\n") + "\n"
        if not move:
            # Only a few names per category are listed above, so the files that will
            # not simply land are named here instead of on their own lines.
            result += _notes(plan, dest_path, preview=True)
        return result + repeat_note + _what_next(plan, move)

    # Execute mode
    outcome = _transfer(jobs, move, plan)
    if outcome.refused:
        return outcome.refused
    summary = {cat: 0 for cat, files in sorted_files.items() if files}
    cat_of_job = [cat for cat, files in sorted_files.items() for _ in files]
    for cat, place in zip(cat_of_job, outcome.places):
        if place and place.target:
            summary[cat] += 1

    action_past = "moved" if move else "copied"
    result = (
        f"{action_past.capitalize()} {outcome.done}/{len(matches)} samples into {dest_path}:\n\n"
    )
    for cat, count in summary.items():
        result += f"  {cat}/: {count} files\n"
    result += _notes(outcome, dest_path) + repeat_note
    if outcome.errors:
        result += f"\n{len(outcome.errors)} errors:\n"
        for err in outcome.errors:
            result += f"  - {err}\n"
    return result + _undo_note(outcome, move)
