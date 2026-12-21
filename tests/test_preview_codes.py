"""Moving and renaming never happen without a preview of exactly those files.

Each preview prints a code, and only that code lets the same files go to the
same places, once. Anything else changes nothing and returns a new preview.
Everything here is made up, in temporary folders.
"""

import os
from pathlib import Path

import pytest

from digr.server import create_server
from digr.tools import _shared, organize
from digr.tools._shared import installed_program, set_libraries
from digr.tools.organize import (
    collect_samples,
    collect_search_results,
    copy_samples,
    rename_with_metadata,
    sort_samples,
)
from digr.tools.search import search_samples
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first, search_code

TOOLS = ["collect_samples", "copy_samples", "collect_search_results", "sort_samples", "rename"]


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
    _write(folder / "Pack" / "kick_a.wav", "A")
    _write(folder / "Pack" / "kick_b.wav", "B")
    set_libraries({"Test Library": folder})
    return folder


async def _change(tool, library, **go):
    """Ask one tool to move or rename both kicks."""
    destination = str(library.parent / "dest")
    if tool == "collect_samples":
        return await collect_samples("kick", destination, move=True, **go)
    if tool == "copy_samples":
        files = [str(library / "Pack" / name) for name in ("kick_a.wav", "kick_b.wav")]
        return await copy_samples(files, destination, move=True, **go)
    if tool == "collect_search_results":
        code = search_code(await search_samples("kick"))
        return await collect_search_results("1-2", destination, move=True, search_code=code, **go)
    if tool == "sort_samples":
        return await sort_samples("kick", destination, move=True, **go)
    files = [str(library / "Pack" / name) for name in ("kick_a.wav", "kick_b.wav")]
    return await rename_with_metadata(files, prefix="new", **go)


# ---------------------------------------------------------------------------
# Without the right code nothing changes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code, reason",
    [
        ("", "no preview code was given"),
        ("  ", "no preview code was given"),
        ("zzzzz", "no preview is waiting with the code 'zzzzz'"),
    ],
)
@pytest.mark.parametrize("tool", TOOLS)
async def test_going_straight_ahead_changes_nothing(tool, code, reason, library, tmp_path):
    before = _snapshot(tmp_path)

    reply = await _change(tool, library, confirm=True, preview_code=code)

    assert _snapshot(tmp_path) == before
    assert reply.startswith("NOT DONE: nothing was ")
    assert reason in reply
    assert "PREVIEW" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_code_from_the_preview_goes_ahead(tool, library, tmp_path):
    before = _snapshot(tmp_path)

    preview = await _change(tool, library)
    assert _snapshot(tmp_path) == before
    code = preview_code(preview)
    assert "ask for their go-ahead" in preview
    reply = await _change(tool, library, confirm=True, preview_code=f" {code.upper()} ")

    assert "NOT DONE" not in reply
    assert not (library / "Pack" / "kick_a.wav").exists()
    assert not (library / "Pack" / "kick_b.wav").exists()
    assert sorted(_snapshot(tmp_path).values()) == ["A", "B"]
    assert "Preview code" not in reply


@pytest.mark.asyncio
async def test_a_search_code_is_not_a_preview_code(library, tmp_path):
    """A collect preview prints both, so they are easy to mix up."""
    before = _snapshot(tmp_path)
    preview = await collect_samples("kick", str(tmp_path / "dest"), move=True)
    assert search_code(preview) != preview_code(preview)

    reply = await collect_samples(
        "kick", str(tmp_path / "dest"), move=True, confirm=True, preview_code=search_code(preview)
    )

    assert "NOT DONE" in reply
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_a_copy_preview_does_not_approve_a_move(library, tmp_path):
    before = _snapshot(tmp_path)
    preview = await collect_samples("kick", str(tmp_path / "dest"))
    assert preview_code(preview) == ""

    reply = await collect_samples("kick", str(tmp_path / "dest"), move=True, confirm=True)

    assert "NOT DONE" in reply
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_copying_still_needs_no_preview(library, tmp_path):
    reply = await collect_samples("kick", str(tmp_path / "dest"), flatten=True, confirm=True)

    assert "Copied 2/2" in reply
    assert _snapshot(library) == {"Pack/kick_a.wav": "A", "Pack/kick_b.wav": "B"}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["copy_samples", "rename"])
async def test_a_code_works_once(tool, library, tmp_path):
    files = [library / "Pack" / name for name in ("kick_a.wav", "kick_b.wav")]
    dates = [os.stat(f).st_mtime_ns for f in files]
    code = preview_code(await _change(tool, library))
    await _change(tool, library, confirm=True, preview_code=code)
    # Everything is put back exactly as it was, so only the used code differs.
    for f, text, date in zip(files, "AB", dates):
        moved_to = tmp_path / "dest" / f.name if tool == "copy_samples" else (
            f.parent / f"new_{f.name}"
        )
        assert moved_to.read_text() == text
        moved_to.rename(f)
        os.utime(f, ns=(date, date))
    before = _snapshot(tmp_path)

    reply = await _change(tool, library, confirm=True, preview_code=code)

    assert "NOT DONE" in reply
    assert _snapshot(tmp_path) == before


# ---------------------------------------------------------------------------
# The code stands for exactly what was shown
# ---------------------------------------------------------------------------

DIFFERENT = "are not the ones in that preview"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_file_changed_since_the_preview_needs_a_new_one(tool, library, tmp_path):
    code = preview_code(await _change(tool, library))
    _write(library / "Pack" / "kick_b.wav", "A NEW RECORDING")
    before = _snapshot(tmp_path)

    reply = await _change(tool, library, confirm=True, preview_code=code)

    assert DIFFERENT in reply
    assert _snapshot(tmp_path) == before

    # The preview it came back with is the new one, so its code works.
    await _change(tool, library, confirm=True, preview_code=preview_code(reply))
    assert not (library / "Pack" / "kick_b.wav").exists()


@pytest.mark.asyncio
async def test_a_file_saved_again_at_the_same_size_needs_a_new_preview(library, tmp_path):
    kick = library / "Pack" / "kick_a.wav"
    code = preview_code(await _change("copy_samples", library))
    kick.write_text("Z")
    os.utime(kick, (1, 1))

    reply = await _change("copy_samples", library, confirm=True, preview_code=code)

    assert DIFFERENT in reply
    assert kick.read_text() == "Z"


@pytest.mark.asyncio
async def test_a_file_the_preview_did_not_show_is_never_moved(library, tmp_path):
    code = preview_code(await _change("sort_samples", library))
    _write(library / "Pack" / "kick_c.wav", "C")
    before = _snapshot(tmp_path)

    reply = await _change("sort_samples", library, confirm=True, preview_code=code)

    assert DIFFERENT in reply
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_a_twin_from_another_folder_needs_its_own_preview(library, tmp_path):
    """Same name, size and date: only the folder says it is another file."""
    twins = [_write(library / kit / "tom.wav", kit) for kit in ("ONE", "TWO")]
    for twin in twins:
        os.utime(twin, (1_000_000_000, 1_000_000_000))
    before = _snapshot(tmp_path)
    request = str(tmp_path / "dest")

    code = preview_code(await copy_samples([str(twins[0])], request, move=True))
    reply = await copy_samples(
        [str(twins[1])], request, move=True, confirm=True, preview_code=code
    )

    assert DIFFERENT in reply
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_a_move_preview_warns_that_the_files_leave_their_folders(library, tmp_path):
    kick, dest = str(library / "Pack" / "kick_a.wav"), str(tmp_path / "dest")

    warning = "This moves the files out of their current folders. Digr can undo it."
    assert warning in await copy_samples([kick], dest, move=True)
    assert warning not in await copy_samples([kick], dest)


@pytest.mark.asyncio
async def test_another_destination_needs_its_own_preview(library, tmp_path):
    before = _snapshot(tmp_path)
    code = preview_code(await collect_samples("kick", str(tmp_path / "one"), move=True))

    reply = await collect_samples(
        "kick", str(tmp_path / "two"), move=True, confirm=True, preview_code=code
    )

    assert DIFFERENT in reply
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_another_prefix_needs_its_own_preview(library, tmp_path):
    before = _snapshot(tmp_path)
    kick = str(library / "Pack" / "kick_a.wav")
    code = preview_code(await rename_with_metadata(kick, prefix="one"))

    reply = await rename_with_metadata(kick, prefix="two", confirm=True, preview_code=code)

    assert DIFFERENT in reply
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_a_name_taken_since_the_preview_needs_a_new_one(library, tmp_path):
    """The file would land as kick_a (Pack).wav, which is not the name shown."""
    code = preview_code(await _change("copy_samples", library))
    _write(tmp_path / "dest" / "kick_a.wav", "OTHER")
    before = _snapshot(tmp_path)

    reply = await _change("copy_samples", library, confirm=True, preview_code=code)

    assert DIFFERENT in reply
    assert "will be saved as kick_a (Pack).wav" in reply
    assert _snapshot(tmp_path) == before


def test_a_code_for_moving_does_not_approve_a_rename(library):
    kick = library / "Pack" / "kick_a.wav"
    changes = [(kick, kick.with_name("new.wav"))]
    code = _shared.save_preview("move", changes)

    assert DIFFERENT in _shared.why_not_approved(code, "rename", changes)
    assert _shared.why_not_approved(code, "move", changes) == ""


@pytest.mark.asyncio
async def test_a_name_taken_during_the_move_leaves_that_file_where_it_was(
    library, tmp_path, monkeypatch
):
    """Moving a big batch takes time, and the folder can change meanwhile."""
    real = organize.copy_or_move

    def slow(src, dest_dir, **options):
        landed = real(src, dest_dir, **options)
        _write(tmp_path / "dest" / "kick_b.wav", "ARRIVED")
        return landed

    monkeypatch.setattr(organize, "copy_or_move", slow)

    reply = await preview_first(
        copy_samples,
        [str(library / "Pack" / name) for name in ("kick_a.wav", "kick_b.wav")],
        str(tmp_path / "dest"),
        move=True,
    )

    assert "Moved 1/2" in reply
    assert "kick_b.wav appeared in that folder after the preview" in reply
    assert _snapshot(library) == {"Pack/kick_b.wav": "B"}
    assert _snapshot(tmp_path / "dest") == {"kick_a.wav": "A", "kick_b.wav": "ARRIVED"}


@pytest.mark.asyncio
async def test_only_the_newest_previews_are_kept(library, tmp_path):
    kick = str(library / "Pack" / "kick_a.wav")
    codes = []
    for n in range(_shared.MAX_PREVIEWS + 1):
        codes.append(preview_code(await rename_with_metadata(kick, prefix=f"p{n}")))

    oldest = await rename_with_metadata(kick, prefix="p0", confirm=True, preview_code=codes[0])
    assert "no preview is waiting" in oldest
    # That reply was itself a preview, so it pushed out codes[1]; codes[2] is next.
    kept = await rename_with_metadata(kick, prefix="p2", confirm=True, preview_code=codes[2])
    assert "Renamed 1/1" in kept


@pytest.mark.asyncio
async def test_a_rename_with_nothing_to_do_asks_for_nothing(library):
    _write(library / "Pack" / "p_kick_a.wav", "OLD")

    preview = await rename_with_metadata(str(library / "Pack" / "kick_a.wav"), prefix="p")

    assert "Nothing to rename" in preview
    assert "ACTION REQUIRED" not in preview
    assert preview_code(preview) == ""


# ---------------------------------------------------------------------------
# Putting old names back is a rename too
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["", "zzzzz"])
async def test_undo_going_straight_ahead_changes_nothing(code, library, tmp_path):
    await preview_first(rename_with_metadata, str(library / "Pack" / "kick_a.wav"), prefix="p")
    before = _snapshot(tmp_path)

    reply = await undo_change(confirm=True, preview_code=code)

    assert reply.startswith("NOT DONE: nothing was renamed")
    assert "PREVIEW -- Undo" in reply
    assert _snapshot(tmp_path) == before
    # Still in the history, and the preview that came back can be approved.
    done = await undo_change(confirm=True, preview_code=preview_code(reply))
    assert "Restored 1/1" in done
    assert (library / "Pack" / "kick_a.wav").read_text() == "A"


@pytest.mark.asyncio
async def test_undo_never_reverses_a_batch_the_preview_did_not_show(library, tmp_path):
    """Another chat can rename files between the preview and the go-ahead, and
    its batch is then the most recent one."""
    await preview_first(rename_with_metadata, str(library / "Pack" / "kick_a.wav"), prefix="p")
    code = preview_code(await undo_change())
    await preview_first(rename_with_metadata, str(library / "Pack" / "kick_b.wav"), prefix="q")
    before = _snapshot(tmp_path)

    reply = await undo_change(confirm=True, preview_code=code)

    assert DIFFERENT in reply
    assert "q_kick_b.wav" in reply
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_an_undo_preview_says_where_the_files_are(library):
    await preview_first(rename_with_metadata, str(library / "Pack" / "kick_a.wav"), prefix="p")

    preview = await undo_change()

    assert "Renaming 1 file(s) from: Test Library (1)" in preview
    assert "ask for their go-ahead" in preview


# ---------------------------------------------------------------------------
# The preview says where the files come from
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_preview_counts_the_files_from_each_library(tool, library):
    set_libraries({"Factory": library / "Pack", "Mine": library / "Other"})
    if tool in ("copy_samples", "rename"):
        expected = "Factory (2)"
    else:
        _write(library / "Other" / "kick_c.wav", "C")
        expected = "Factory (2), Mine (1)"
    if tool == "collect_search_results":
        expected = None  # picks two of the three, checked below

    preview = await _change(tool, library)

    doing = "Renaming" if tool == "rename" else "Moving"
    if expected is None:
        assert f"{doing} 2 file(s) from: " in preview
    else:
        count = 2 if tool in ("copy_samples", "rename") else 3
        assert f"{doing} {count} file(s) from: {expected}\n" in preview


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_files_inside_a_program_are_pointed_out(tool, tmp_path):
    """No product is named anywhere: being inside the program is what counts."""
    inside = tmp_path / "Any Player.app" / "Contents" / "Samples"
    _write(inside / "Pack" / "kick_a.wav", "A")
    _write(inside / "Pack" / "kick_b.wav", "B")
    set_libraries({"Found by itself": inside})
    before = _snapshot(tmp_path)

    reply = await _change(tool, inside, confirm=True)

    assert _snapshot(tmp_path) == before
    assert "WARNING: 2 of these files are inside an installed program" in reply
    assert "Any Player.app" in reply


@pytest.mark.asyncio
async def test_ordinary_files_and_copies_get_no_program_warning(library, tmp_path):
    inside = tmp_path / "Any Player.app" / "Samples"
    _write(inside / "tom.wav", "T")
    set_libraries({"Mine": library, "Player": inside})

    assert "installed program" not in await _change("collect_samples", library)
    assert "installed program" not in await collect_samples("tom", str(tmp_path / "dest"))


def test_a_shortcut_into_a_program_is_seen_through(tmp_path):
    inside = tmp_path / "Any Player.app" / "Samples"
    inside.mkdir(parents=True)
    link = tmp_path / "My Samples"
    try:
        link.symlink_to(inside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")

    assert installed_program(link / "kick.wav").endswith("Any Player.app")


@pytest.mark.parametrize("variable", _shared._PROGRAM_FOLDER_VARIABLES)
def test_windows_program_folders_count_as_programs(variable, tmp_path, monkeypatch):
    programs = tmp_path / "Programs"
    monkeypatch.setenv(variable, str(programs))

    found = installed_program(programs / "Any Player" / "Library" / "kick.wav")

    assert Path(found) == programs / "Any Player"
    # Beside the programs, not inside one.
    assert installed_program(programs / "kick.wav") == ""
    assert installed_program(tmp_path / "Programs Samples" / "Pack" / "kick.wav") == ""


@pytest.mark.skipif(os.name == "nt", reason="these folders are not used on Windows")
@pytest.mark.parametrize("root", _shared._PROGRAM_FOLDERS)
def test_mac_and_linux_program_folders_count_as_programs(root):
    found = installed_program(Path(root) / "Any Player" / "Library" / "kick.wav")

    assert found == f"{root}/Any Player"


# ---------------------------------------------------------------------------
# The assistant is told about it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_tool_that_moves_or_renames_offers_the_code():
    tools = {tool.name: tool for tool in await create_server().list_tools()}
    for name in (
        "collect_samples",
        "copy_samples",
        "collect_search_results",
        "sort_samples",
        "rename_with_metadata",
        "undo_change",
    ):
        assert "preview_code" in tools[name].input_schema["properties"], name
        assert "preview_code" in tools[name].description, name
