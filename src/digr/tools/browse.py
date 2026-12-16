"""Browse tools: list_folders, list_libraries, add_library, remove_library, count_samples_in_folder, list_all_samples_in_folder."""

import re
import time
from pathlib import Path

from . import _shared
from ._listing import COLLECT_HINT, ListedFile, code_line, render_files, showing
from ._shared import (
    AUDIO_SUFFIXES,
    MIDI_SUFFIXES,
    add_library_entry,
    get_libraries,
    is_junk_path,
    remove_library_entry,
    set_last_search_results,
    walk_samples,
)

# The groups count_samples_in_folder reports, each as the file endings it
# counts. Built from the shared definition of "a sample" so the count and the
# search can never disagree about what one is.
_WAV_ENDINGS = (".wav",)
_AIF_ENDINGS = (".aif", ".aiff")
_OTHER_AUDIO_ENDINGS = tuple(
    sorted(AUDIO_SUFFIXES - set(_WAV_ENDINGS) - set(_AIF_ENDINGS))
)
_MIDI_ENDINGS = tuple(sorted(MIDI_SUFFIXES))

# Said when the walk of a folder hit the same wall-clock ceiling search uses.
LISTING_TRUNCATION_NOTE = (
    "Note: the listing hit its time limit before reading the whole folder, so "
    "some files may be missing and the total is a minimum. Try a more "
    "specific folder, or check whether a drive is cold or on a slow network "
    "mount."
)

_DIGIT_RUNS = re.compile(r"(\d+)")


def _natural_key(text: str) -> tuple:
    """Sort key that reads digit runs as numbers: "Loop 2" before "Loop 10".

    Case-insensitive. The original text is the tie-break, so two names that
    differ only in case or leading zeros still sort the same way every time.

    The split gives text and digit runs in strict alternation, text first, so
    two ``parts`` tuples always hold the same kind of value at the same
    position and can be compared. The tie-break therefore sits OUTSIDE them:
    appended to ``parts`` it would be compared against a number whenever one
    name is another plus digits ("Kicks" and "Kicks2"). ``isdecimal`` is what
    ``\\d`` matches; ``isdigit`` also accepts characters like a superscript 2,
    which ``int`` rejects.
    """
    parts = tuple(
        int(piece) if piece.isdecimal() else piece
        for piece in _DIGIT_RUNS.split(text.lower())
    )
    return parts, text


async def list_libraries() -> str:
    """Show all configured sample library locations and whether they are accessible."""
    libraries = get_libraries()
    if not libraries:
        return (
            "No sample libraries configured.\n\n"
            "Use the add_library tool to add a sample folder. "
            "Just provide a name and the folder path.\n\n"
            "Example: add_library(name='My Samples', path='~/Music/Samples')"
        )

    result = "Configured Sample Libraries:\n\n"
    for i, (name, library) in enumerate(libraries.items(), 1):
        status = "Available" if library.exists() else "Not Found"
        result += f"{i}. [{status}] {name}\n"
        result += f"   Path: {library}\n\n"

    return result


async def add_library(name: str, path: str) -> str:
    """Add a sample library folder so all tools can access it. Saves to config and takes effect immediately.

    Args:
        name: A friendly name for this library (e.g. 'Music Samples', 'Drum Kits').
        path: The full folder path on disk (e.g. '~/Music/Samples' or 'D:/Samples').
    """
    folder = Path(path).expanduser().resolve()

    if not folder.exists():
        return (
            f"Folder not found: {folder}\n\n"
            f"Please check the path and try again. "
            f"Tip: drag the folder from Finder into the chat to paste the exact path."
        )

    if not folder.is_dir():
        return f"'{folder}' is a file, not a folder. Please provide a folder path."

    add_library_entry(name, folder)

    # Quick count of audio files for confirmation (skip macOS junk sidecars)
    audio_count = 0
    for ext in ["*.wav", "*.aif", "*.aiff", "*.mp3", "*.flac", "*.ogg"]:
        audio_count += sum(1 for f in folder.rglob(ext) if not is_junk_path(f))

    midi_count = sum(
        1 for ext in ("*.mid", "*.midi") for f in folder.rglob(ext) if not is_junk_path(f)
    )

    return (
        f"Library '{name}' added successfully!\n\n"
        f"  Path: {folder}\n"
        f"  Audio files found: {audio_count}\n"
        f"  MIDI files found: {midi_count}\n\n"
        f"You can now search, browse, and analyze samples in this library."
    )


async def remove_library(name: str) -> str:
    """Remove a sample library from the configuration. Does not delete any files on disk.

    Args:
        name: The name of the library to remove (as shown by list_libraries).
    """
    if remove_library_entry(name):
        return f"Library '{name}' removed from configuration. No files were deleted."
    else:
        libraries = get_libraries()
        if libraries:
            available = ", ".join(f"'{n}'" for n in libraries)
            return f"Library '{name}' not found. Available libraries: {available}"
        return f"Library '{name}' not found. No libraries are currently configured."


async def list_folders() -> str:
    """List all top-level folders across all configured sample libraries."""
    libraries = get_libraries()
    all_folders = []

    for library_name, library in libraries.items():
        if not library.exists():
            continue

        try:
            folders = [
                f
                for f in library.iterdir()
                if f.is_dir() and not f.name.startswith(".") and f.name != "__MACOSX"
            ]
            for folder in folders:
                all_folders.append((library_name, folder.name))
        except (PermissionError, OSError):
            continue

    if not all_folders:
        return "No accessible folders found in any library"

    result = f"Found {len(all_folders)} folders across all libraries:\n\n"

    current_library = None
    for library_name, folder_name in sorted(all_folders):
        if current_library != library_name:
            current_library = library_name
            result += f"\n{library_name}:\n"
        result += f"   - {folder_name}\n"

    return result


async def count_samples_in_folder(folder_name: str) -> str:
    """Count how many audio samples and MIDI files are in a specific folder across all libraries."""
    libraries = get_libraries()

    total_wav = 0
    total_aif = 0
    total_mp3 = 0
    total_mid = 0
    found_in = []

    for library_name, library in libraries.items():
        if not library.exists():
            continue

        folder_path = library / folder_name

        if folder_path.exists():
            wav_count = aif_count = mp3_count = mid_count = 0
            # The same walk search uses, so a name ending in capitals (.WAV) is
            # counted here exactly as it is found there. macOS junk sidecars
            # (._*) and __MACOSX folders are skipped.
            for file_path, _relative in walk_samples(folder_path):
                if is_junk_path(file_path):
                    continue
                name = file_path.name.lower()
                if name.endswith(_WAV_ENDINGS):
                    wav_count += 1
                elif name.endswith(_AIF_ENDINGS):
                    aif_count += 1
                elif name.endswith(_OTHER_AUDIO_ENDINGS):
                    mp3_count += 1
                elif name.endswith(_MIDI_ENDINGS):
                    mid_count += 1

            total_files = wav_count + aif_count + mp3_count + mid_count
            if total_files > 0:
                total_wav += wav_count
                total_aif += aif_count
                total_mp3 += mp3_count
                total_mid += mid_count
                found_in.append(f"{library_name}: {total_files} files")

    if not found_in:
        return f"Folder '{folder_name}' not found in any library"

    result = f"Sample count for '{folder_name}':\n\n"
    for location in found_in:
        result += f"  {location}\n"
    result += "\nTotal across all libraries:\n"
    result += f"WAV files: {total_wav}\n"
    result += f"AIF/AIFF files: {total_aif}\n"
    result += f"MP3/FLAC/OGG files: {total_mp3}\n"
    result += f"MIDI files: {total_mid}\n"
    result += f"Grand Total: {total_wav + total_aif + total_mp3 + total_mid} files\n"

    return result


async def list_all_samples_in_folder(folder_name: str, max_results: int = 100) -> str:
    """List the sample files (audio and MIDI) in a specific folder across all libraries.

    The whole folder is read, sorted by library, then folder, then name (numbers
    in natural order, so "Loop 2" comes before "Loop 10"), and the first
    max_results are shown with the true total. The numbers and the search code
    work with collect_search_results, like search results.
    """
    libraries = get_libraries()
    max_results = max(1, max_results)
    found: list[tuple[tuple, str, str]] = []
    deadline = time.monotonic() + _shared.SEARCH_DEADLINE_SECONDS
    cut_short = False

    for order, (library_name, library) in enumerate(libraries.items()):
        if not library.exists():
            continue

        folder_path = library / folder_name

        if not folder_path.exists():
            continue

        for file_path, _relative in walk_samples(folder_path):
            if not is_junk_path(file_path):
                *folders, name = file_path.relative_to(folder_path).parts
                key = (
                    order,
                    tuple(_natural_key(part) for part in folders),
                    _natural_key(name),
                )
                found.append((key, str(file_path), library_name))
            # Checked after every file, so a ceiling that has already passed
            # still yields what was read instead of a false "nothing here".
            if time.monotonic() >= deadline:
                cut_short = True
                break
        if cut_short:
            break

    if not found:
        set_last_search_results([])
        if cut_short:
            # The ceiling can fire on a junk file before any sample is seen;
            # "nothing here" would then read as a complete answer.
            return (
                f"No samples found in folder '{folder_name}' yet.\n"
                f"{LISTING_TRUNCATION_NOTE}"
            )
        return f"No samples found in folder '{folder_name}' across any library"

    found.sort(key=lambda entry: entry[0])
    text, shown = render_files(
        [ListedFile(path, library_name) for _, path, library_name in found[:max_results]]
    )
    # Saved from what render_files printed, so these numbers work with
    # collect_search_results and mean the file printed beside them.
    code = set_last_search_results(shown, f"folder listing of '{folder_name}'")

    sections = [
        f"Listing samples in '{folder_name}' "
        f"({showing(len(shown), len(found), cut_short)}):",
        text,
    ]
    if cut_short:
        sections.append(LISTING_TRUNCATION_NOTE)
    elif len(shown) < len(found):
        sections.append("Increase max_results to see more.")
    sections.append(code_line(code))
    sections.append(COLLECT_HINT)

    return "\n\n".join(sections)
