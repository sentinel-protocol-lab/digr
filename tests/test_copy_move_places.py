"""Where a copied or moved file lands, and what the preview and reply say about it.

The four tools share one rule for choosing a place, so most checks run on all
of them, as a copy and as a move. Every file holds its own text, so a file that
was replaced or mixed up with another is caught by reading it back.
"""

import os

import pytest

from digr.tools import _shared, organize
from digr.tools._shared import same_folder, set_libraries
from digr.tools.organize import (
    collect_samples,
    collect_search_results,
    copy_samples,
    sort_samples,
)
from digr.tools.search import search_samples
from tests.conftest import preview_first, search_code

TOOLS = ["collect_samples", "copy_samples", "collect_search_results", "sort_samples"]


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _snapshot(folder):
    """Every file under ``folder`` with its contents."""
    return {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in folder.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def library(tmp_path):
    """A library in its own folder, beside an empty place to copy to."""
    folder = tmp_path / "library"
    folder.mkdir()
    set_libraries({"Test Library": folder})
    return folder


async def _send(tool, files, destination, move, confirm):
    """Send ``files``, which must be everything a search for "kick" finds, to
    ``destination`` with one of the four tools. sort_samples files them under
    Kicks, inside the destination. Going ahead includes the preview it needs."""
    destination = str(destination)
    options = {"move": move}
    if tool == "collect_samples":
        call, first = collect_samples, "kick"
        options["flatten"] = True
    elif tool == "copy_samples":
        call, first = copy_samples, [str(f) for f in files]
    elif tool == "collect_search_results":
        call, first = collect_search_results, f"1-{len(files)}"
        options["search_code"] = search_code(await search_samples("kick"))
    else:
        call, first = sort_samples, "kick"
        options["categories"] = "Kicks"
    if confirm:
        return await preview_first(call, first, destination, **options)
    return await call(first, destination, **options)


# ---------------------------------------------------------------------------
# A file that is already in the folder is left alone
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_file_already_in_the_folder_is_left_alone(tool, move, library):
    kick = _write(library / "Kicks" / "kick.wav", "KICK")
    destination = library if tool == "sort_samples" else kick.parent
    before = _snapshot(library)

    preview = await _send(tool, [kick], destination, move, confirm=False)
    reply = await _send(tool, [kick], destination, move, confirm=True)

    assert _snapshot(library) == before
    assert "already in this folder" in preview
    assert f"Nothing to {'move' if move else 'copy'}" in preview
    assert "ACTION REQUIRED" not in preview
    assert f"{'Moved' if move else 'Copied'} 0/1" in reply
    assert "kick.wav: already in this folder" in reply


@pytest.mark.asyncio
async def test_only_the_files_already_there_are_left_alone(library):
    here = _write(library / "Kicks" / "kick_a.wav", "A")
    elsewhere = _write(library / "New" / "kick_b.wav", "B")

    preview = await copy_samples([str(here), str(elsewhere)], str(here.parent), move=True)
    reply = await preview_first(
        copy_samples, [str(here), str(elsewhere)], str(here.parent), move=True
    )

    lines = preview.splitlines()
    assert "  1. kick_a.wav -> will be left alone (already in this folder)" in lines
    assert "  2. kick_b.wav" in lines
    assert "ACTION REQUIRED" in preview
    assert "Moved 1/2" in reply
    assert _snapshot(library) == {"Kicks/kick_a.wav": "A", "Kicks/kick_b.wav": "B"}


@pytest.mark.asyncio
async def test_sorting_twice_with_move_changes_nothing_the_second_time(library, tmp_path):
    _write(library / "Pack" / "kick.wav", "KICK")
    _write(library / "Pack" / "snare.wav", "SNARE")
    sorted_into = library / "Sorted"

    await preview_first(sort_samples, "pack", str(sorted_into), move=True)
    once = _snapshot(library)
    assert once == {"Sorted/Kicks/kick.wav": "KICK", "Sorted/Snares/snare.wav": "SNARE"}

    # The files now sit under "Sorted", so that is what finds them again.
    reply = await preview_first(sort_samples, "sorted", str(sorted_into), move=True)

    assert _snapshot(library) == once
    assert "Moved 0/2" in reply
    assert "Kicks/kick.wav: already in this folder" in reply
    assert "Snares/snare.wav: already in this folder" in reply


@pytest.mark.asyncio
async def test_collecting_into_the_library_itself_leaves_every_file_alone(library):
    """Without flatten each file keeps its subfolder, which here is its own."""
    _write(library / "Pack A" / "kick_a.wav", "A")
    _write(library / "Pack B" / "kick_b.wav", "B")
    before = _snapshot(library)

    reply = await preview_first(collect_samples, "kick", str(library), move=True)

    assert _snapshot(library) == before
    assert "Moved 0/2" in reply
    assert "Pack A/kick_a.wav: already in this folder" in reply


@pytest.mark.asyncio
async def test_a_shortcut_to_the_folder_counts_as_the_folder(library, tmp_path):
    kick = _write(library / "Kicks" / "kick.wav", "KICK")
    shortcut = tmp_path / "shortcut"
    try:
        shortcut.symlink_to(kick.parent, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")

    reply = await preview_first(copy_samples, [str(kick)], str(shortcut), move=True)

    assert "Moved 0/1" in reply
    assert "already in this folder" in reply
    assert _snapshot(library) == {"Kicks/kick.wav": "KICK"}


@pytest.mark.asyncio
async def test_the_folder_typed_in_other_capitals_counts_as_the_folder(library):
    kick = _write(library / "Kicks" / "kick.wav", "KICK")
    shouted = library / "KICKS"
    if not shouted.exists():
        pytest.skip("this disk tells capitals apart, so that is another folder")

    reply = await preview_first(copy_samples, [str(kick)], str(shouted), move=True)

    assert "Moved 0/1" in reply
    assert "already in this folder" in reply
    assert _snapshot(library) == {"Kicks/kick.wav": "KICK"}


def test_folders_on_a_disk_without_file_numbers_are_told_apart(tmp_path, monkeypatch):
    """Some disks report 0 for every file number. Comparing those alone would
    call every folder the same, and then nothing would ever be copied."""
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    real_stat = os.stat

    def numberless(path, *args, **kwargs):
        info = list(real_stat(path, *args, **kwargs))
        info[1] = 0
        return os.stat_result(info)

    monkeypatch.setattr(_shared.os, "stat", numberless)

    assert same_folder(one, one / ".." / "one")
    assert not same_folder(one, two)


@pytest.mark.asyncio
async def test_a_file_that_has_gone_is_an_error_not_already_there(library):
    kick = _write(library / "Kicks" / "kick.wav", "KICK")
    code = search_code(await search_samples("kick"))
    kick.unlink()

    reply = await collect_search_results(
        "1", str(kick.parent), confirm=True, search_code=code
    )

    assert "already in this folder" not in reply
    assert "1 error(s)" in reply


# ---------------------------------------------------------------------------
# A name that is taken: the same file is left alone, a different one is kept too
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_different_file_with_the_name_keeps_both_and_says_so(
    tool, move, library, tmp_path
):
    kick = _write(library / "Pack" / "kick.wav", "MINE")
    destination = tmp_path / "dest"
    folder = destination / "Kicks" if tool == "sort_samples" else destination
    _write(folder / "kick.wav", "OTHER")

    preview = await _send(tool, [kick], destination, move, confirm=False)
    assert _snapshot(folder) == {"kick.wav": "OTHER"}
    reply = await _send(tool, [kick], destination, move, confirm=True)

    assert _snapshot(folder) == {"kick.wav": "OTHER", "kick (Pack).wav": "MINE"}
    assert kick.exists() is not move
    assert "kick (Pack).wav" in preview and "a different file has that name" in preview
    assert f"{'Moved' if move else 'Copied'} 1/1" in reply
    assert "Saved under a new name, because a different file has that name (1):" in reply
    assert "kick.wav -> kick (Pack).wav" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_same_file_already_there_is_left_alone(tool, move, library, tmp_path):
    kick = _write(library / "Pack" / "kick.wav", "SAME")
    destination = tmp_path / "dest"
    folder = destination / "Kicks" if tool == "sort_samples" else destination
    _write(folder / "kick.wav", "SAME")

    preview = await _send(tool, [kick], destination, move, confirm=False)
    reply = await _send(tool, [kick], destination, move, confirm=True)

    assert _snapshot(folder) == {"kick.wav": "SAME"}
    assert kick.read_text() == "SAME"  # a move leaves it where it was
    assert "same contents as kick.wav in that folder" in preview
    assert "ACTION REQUIRED" not in preview
    assert f"{'Moved' if move else 'Copied'} 0/1" in reply
    assert "Left where they were (1):" in reply
    assert "same contents as kick.wav in that folder" in reply


@pytest.mark.asyncio
async def test_running_the_same_copy_again_adds_nothing(library, tmp_path):
    """The second run has to recognise its own kick (Pack).wav, not only kick.wav."""
    kick = _write(library / "Pack" / "kick.wav", "MINE")
    destination = tmp_path / "dest"
    _write(destination / "kick.wav", "OTHER")

    await copy_samples([str(kick)], str(destination), confirm=True)
    reply = await copy_samples([str(kick)], str(destination), confirm=True)

    assert _snapshot(destination) == {"kick.wav": "OTHER", "kick (Pack).wav": "MINE"}
    assert "same contents as kick (Pack).wav in that folder" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_preview_foresees_names_taken_within_the_batch(
    tool, move, library, tmp_path
):
    """Nothing is in the way yet when the preview runs: the first kick.wav of
    the batch is what takes the name from the second, and from its twin."""
    files = [
        _write(library / "A" / "kick.wav", "ONE"),
        _write(library / "BB" / "kick.wav", "TWO"),
        _write(library / "CCC" / "kick.wav", "ONE"),
    ]
    destination = tmp_path / "dest"
    folder = destination / "Kicks" if tool == "sort_samples" else destination

    preview = await _send(tool, files, destination, move, confirm=False)
    assert not destination.exists()
    reply = await _send(tool, files, destination, move, confirm=True)

    assert _snapshot(folder) == {"kick.wav": "ONE", "kick (BB).wav": "TWO"}
    assert "2/3" in reply
    for text in (preview, reply):
        assert text.count("kick (BB).wav") == 1
        assert text.count("same contents as kick.wav in that folder") == 1


@pytest.mark.parametrize("second", ["KICK.wav", "kićk.wav"])
def test_names_most_disks_treat_as_one_clash_in_a_preview(second, tmp_path):
    """Capitals, and an accent stored as one character or as two."""
    first = {"KICK.wav": "kick.wav", "kićk.wav": "kićk.wav"}[second]
    one = _write(tmp_path / "A" / first, "ONE")
    two = _write(tmp_path / "B" / second, "TWO")

    plan = organize._plan(
        [organize._Job(f, tmp_path / "dest") for f in (one, two)]
    )

    assert plan.places[0].target.name == first
    assert plan.places[1].target.stem.endswith("(B)")


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_read_is_kept_beside_the_other(
    library, tmp_path, monkeypatch
):
    """No way to tell if they match, and "the same" would leave one behind."""
    _write(library / "Pack" / "kick.wav", "SAME")
    _write(tmp_path / "dest" / "kick.wav", "SAME")

    def refuse(*args, **kwargs):
        raise PermissionError("not allowed")

    monkeypatch.setattr(_shared, "open", refuse, raising=False)
    preview = await collect_samples("kick", str(tmp_path / "dest"), flatten=True)

    assert "will be saved as kick (Pack).wav" in preview


def test_files_of_the_same_length_are_compared_by_contents(tmp_path):
    big = 3 * 1024 * 1024
    one, two, twin = (tmp_path / n for n in ("one", "two", "twin"))
    one.write_bytes(b"a" * big + b"x")
    two.write_bytes(b"a" * big + b"y")
    twin.write_bytes(b"a" * big + b"x")

    assert _shared.same_contents(one, twin)
    assert not _shared.same_contents(one, two)


@pytest.mark.asyncio
async def test_a_long_list_of_new_names_is_cut_but_counted(library, tmp_path):
    names = [f"kick_{n:02d}x.wav" for n in range(14)]
    for name in names:
        _write(library / "Pack" / name, "MINE")
        _write(tmp_path / "dest" / name, "OTHER")

    reply = await collect_samples("kick", str(tmp_path / "dest"), flatten=True, confirm=True)

    assert "because a different file has that name (14):" in reply
    assert reply.count(" -> ") == organize.NAMES_SHOWN == 10
    assert "... and 4 more" in reply


@pytest.mark.asyncio
async def test_the_sort_preview_names_files_beyond_the_ones_it_lists(library, tmp_path):
    """It lists five per category, so a new name further down needs the note."""
    for n in range(7):
        _write(library / "Pack" / f"kick_{n}x.wav", "MINE")
    _write(tmp_path / "dest" / "Kicks" / "kick_6x.wav", "OTHER")

    preview = await sort_samples("kick", str(tmp_path / "dest"), categories="Kicks")

    assert "Will be saved under a new name, because a different file has that name (1):" in preview
    assert "Kicks/kick_6x.wav -> kick_6x (Pack).wav" in preview
    assert "ACTION REQUIRED" in preview


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_a_file_listed_twice_is_counted_once(move, library, tmp_path):
    kick = str(_write(library / "Pack" / "kick.wav", "KICK"))
    destination = str(tmp_path / "dest")

    preview = await copy_samples([kick, kick], destination, move=move)
    reply = await preview_first(copy_samples, [kick, kick], destination, move=move)

    assert _snapshot(tmp_path / "dest") == {"kick.wav": "KICK"}
    assert "1/1 file(s)" in reply
    assert "error" not in reply
    for text in (preview, reply):
        assert "Listed more than once, counted once (1):\n  - kick.wav" in text
