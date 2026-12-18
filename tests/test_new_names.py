"""New names for copied and moved files: a clash takes its folder's name, and
the user can give a file a name of their own or leave it out.

All four copy and move tools share these rules, so most checks run on each.
Everything here is made up, in temporary folders.
"""

import json
import sys

import pytest

from digr.tools._shared import choose_place, folder_label, set_libraries
from digr.tools.organize import (
    collect_samples,
    collect_search_results,
    copy_samples,
    sort_samples,
)
from digr.tools.search import search_samples
from tests.conftest import preview_code, search_code

TOOLS = ["collect_samples", "copy_samples", "collect_search_results", "sort_samples"]


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _snapshot(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in folder.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def library(tmp_path):
    folder = tmp_path / "library"
    folder.mkdir()
    set_libraries({"Test Library": folder})
    return folder


async def _send(tool, files, destination, move, confirm, **choices):
    """Send ``files`` (everything a search for "kick" finds) with one of the four
    tools; sort_samples files them under Kicks. ``choices`` are new_names and
    leave_out, keyed by full path."""
    destination = str(destination)
    options = {"move": move, **choices}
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
    preview = await call(first, destination, **options)
    if not confirm:
        return preview
    return await call(first, destination, **options, confirm=True, preview_code=preview_code(preview))


def _folder(tool, destination):
    return destination / "Kicks" if tool == "sort_samples" else destination


# ---------------------------------------------------------------------------
# A clash takes the name of the folder the file came from
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_clash_takes_its_folders_name_then_a_number(tool, move, library, tmp_path):
    files = [
        _write(library / "808 Kit" / "kick.wav", "ONE"),
        _write(library / "909 Kit" / "kick.wav", "TWO"),
    ]
    folder = _folder(tool, tmp_path / "dest")
    _write(folder / "kick (909 Kit).wav", "OLDER")

    reply = await _send(tool, files, tmp_path / "dest", move, confirm=True)

    assert _snapshot(folder) == {
        "kick.wav": "ONE",
        "kick (909 Kit).wav": "OLDER",
        "kick (909 Kit) 2.wav": "TWO",
    }
    assert "kick.wav -> kick (909 Kit) 2.wav" in reply


@pytest.mark.asyncio
async def test_a_repeat_copy_adds_nothing_and_same_contents_stay_alone(library, tmp_path):
    files = [
        _write(library / "808 Kit" / "kick.wav", "ONE"),
        _write(library / "909 Kit" / "kick.wav", "TWO"),
    ]
    request = [str(f) for f in files], str(tmp_path / "dest")

    await copy_samples(*request, confirm=True)
    again = await copy_samples(*request, confirm=True)

    assert _snapshot(tmp_path / "dest") == {"kick.wav": "ONE", "kick (909 Kit).wav": "TWO"}
    assert "Copied 0/2" in again
    assert "same contents as kick (909 Kit).wav in that folder" in again


def test_a_folder_name_is_made_safe_and_short(tmp_path):
    assert folder_label(tmp_path / 'Kit?*"<>|') == "Kit______"
    long = folder_label(tmp_path / ("Long Folder Name " * 5))
    assert len(long) <= 40 and long.startswith("Long Folder Name")
    assert not long.endswith(" ")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows can't make a folder named with ? or *")
def test_a_clash_from_a_folder_with_odd_characters_gets_a_safe_name(tmp_path):
    src = _write(tmp_path / "Kit?*" / "kick.wav", "TWO")
    _write(tmp_path / "dest" / "kick.wav", "ONE")

    place = choose_place(src, tmp_path / "dest")

    assert place.target.name == "kick (Kit__).wav"


# ---------------------------------------------------------------------------
# A name of the user's own, or a file left out
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_file_can_be_given_a_name_of_its_own(tool, move, library, tmp_path):
    kick = _write(library / "Pack" / "kick.wav", "KICK")

    preview = await _send(
        tool, [kick], tmp_path / "dest", move, confirm=False, new_names={str(kick): "Big kick"}
    )
    reply = await _send(
        tool, [kick], tmp_path / "dest", move, confirm=True, new_names={str(kick): "Big kick"}
    )

    # A sort copy lists only a few names per category, so it says so in a note.
    if tool == "sort_samples" and not move:
        assert "Will be saved under the name asked for (1):\n  - Kicks/kick.wav -> Big kick.wav" in preview
    else:
        assert "will be saved as Big kick.wav (the name asked for)" in preview
    assert _snapshot(_folder(tool, tmp_path / "dest")) == {"Big kick.wav": "KICK"}
    assert "Saved under the name asked for (1):" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_file_can_be_left_out(tool, move, library, tmp_path):
    kick = _write(library / "Pack" / "kick_a.wav", "A")
    other = _write(library / "Pack" / "kick_b.wav", "B")

    reply = await _send(
        tool, [kick, other], tmp_path / "dest", move, confirm=True, leave_out=[str(other)]
    )

    assert _snapshot(_folder(tool, tmp_path / "dest")) == {"kick_a.wav": "A"}
    assert other.read_text() == "B"
    assert f"Left out, as asked (1):\n  - {other}" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_result_numbers_work_for_names_and_leaving_out(move, library, tmp_path):
    kick = _write(library / "Pack" / "kick_a.wav", "A")
    other = _write(library / "Pack" / "kick_b.wav", "B")
    code = search_code(await search_samples("kick"))
    options = {"move": move, "search_code": code, "new_names": {"1": "First"}, "leave_out": "2"}

    preview = await collect_search_results("1-2", str(tmp_path / "dest"), **options)
    await collect_search_results(
        "1-2", str(tmp_path / "dest"), **options, confirm=True, preview_code=preview_code(preview)
    )

    assert _snapshot(tmp_path / "dest") == {"First.wav": "A"}
    assert other.read_text() == "B" and kick.exists() is not move


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_name_asked_for_that_is_taken_is_refused_never_numbered(
    tool, move, library, tmp_path
):
    kick = _write(library / "Pack" / "kick.wav", "KICK")
    folder = _folder(tool, tmp_path / "dest")
    _write(folder / "Big kick.wav", "OTHER")

    preview = await _send(
        tool, [kick], tmp_path / "dest", move, confirm=False, new_names={str(kick): "Big kick"}
    )
    reply = await _send(
        tool, [kick], tmp_path / "dest", move, confirm=True, new_names={str(kick): "Big kick"}
    )

    assert "the name asked for, Big kick.wav, is taken in that folder" in preview
    assert "ACTION REQUIRED" not in preview
    assert _snapshot(folder) == {"Big kick.wav": "OTHER"}
    assert kick.read_text() == "KICK"
    assert "Big kick" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_different_audio_extension_is_refused(tool, library, tmp_path):
    kick = _write(library / "Pack" / "kick.wav", "KICK")

    preview = await _send(
        tool, [kick], tmp_path / "dest", True, confirm=False, new_names={str(kick): "kick.mp3"}
    )

    assert "renaming .wav to .mp3 doesn't convert the sound" in preview
    assert preview_code(preview) == ""


@pytest.mark.asyncio
async def test_a_name_with_a_dot_that_is_not_an_extension_keeps_the_files_own(
    library, tmp_path
):
    kick = _write(library / "Pack" / "kick.wav", "KICK")

    await copy_samples(
        [str(kick)], str(tmp_path / "dest"), confirm=True, new_names={str(kick): "kick v1.2"}
    )

    assert _snapshot(tmp_path / "dest") == {"kick v1.2.wav": "KICK"}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", "a/b", "c:d", ".hidden"])
async def test_a_name_that_cannot_be_a_name_is_refused(name, library, tmp_path):
    kick = _write(library / "Pack" / "kick.wav", "KICK")

    preview = await copy_samples([str(kick)], str(tmp_path / "dest"), new_names={str(kick): name})

    assert "can't be used as a name" in preview
    assert not (tmp_path / "dest").exists()


@pytest.mark.asyncio
async def test_the_go_ahead_must_match_the_preview_with_its_names(library, tmp_path):
    kick = _write(library / "Pack" / "kick.wav", "KICK")
    request = [str(kick)], str(tmp_path / "dest")
    plain = preview_code(await copy_samples(*request, move=True))

    reply = await copy_samples(
        *request, move=True, confirm=True, preview_code=plain, new_names={str(kick): "Big kick"}
    )

    assert reply.startswith("NOT DONE: nothing was moved")
    assert "Big kick.wav (the name asked for)" in reply
    assert kick.read_text() == "KICK"


@pytest.mark.asyncio
async def test_names_for_files_not_in_the_list_are_pointed_out(library, tmp_path):
    kick = _write(library / "Pack" / "kick.wav", "KICK")

    preview = await copy_samples(
        [str(kick)],
        str(tmp_path / "dest"),
        new_names={"/elsewhere/snare.wav": "x"},
        leave_out=["/elsewhere/hat.wav"],
    )

    assert "Not in this list, so ignored (2):" in preview


@pytest.mark.asyncio
async def test_new_names_that_are_not_an_object_are_refused(library, tmp_path):
    kick = _write(library / "Pack" / "kick.wav", "KICK")

    reply = await copy_samples([str(kick)], str(tmp_path / "dest"), new_names='["Big kick"]')

    assert reply.startswith("ERROR: new_names must be a JSON object")


@pytest.mark.asyncio
async def test_new_names_can_arrive_as_json_text(library, tmp_path):
    kick = _write(library / "Pack" / "kick.wav", "KICK")

    await copy_samples(
        [str(kick)],
        str(tmp_path / "dest"),
        confirm=True,
        new_names=json.dumps({str(kick): "Big kick"}),
    )

    assert _snapshot(tmp_path / "dest") == {"Big kick.wav": "KICK"}
