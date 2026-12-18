"""move_folder on one drive: what it refuses, what its preview shows, and that
a yes covers exactly what was inside.

Everything here is made up, in temporary folders; the history goes to a
temporary settings folder.
"""

import os
import shutil

import pytest

from digr.tools import _rename_log, folders
from digr.tools._rename_log import FOLDER_MOVE, FOLDER_RENAME, read_batches
from digr.tools._shared import set_libraries
from digr.tools.folders import FOLDERS_LISTED, move_folder
from tests.conftest import preview_code, preview_first


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _snapshot(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in folder.rglob("*")
        if p.is_file() and not p.is_symlink()
    }


@pytest.fixture
def kits(tmp_path):
    """A folder of two kits, outside any library."""
    folder = tmp_path / "Samples" / "Drum Kits"
    _write(folder / "808 Kit" / "kick.wav", "808 KICK")
    _write(folder / "808 Kit" / "notes.txt", "NOTES")
    _write(folder / "909 Kit" / "snare.wav", "909 SNARE")
    _write(folder / "readme.pdf", "README")
    set_libraries({"Library": tmp_path / "Library"})
    (tmp_path / "Library").mkdir()
    return folder


async def _refused(folder, destination="", new_name=""):
    preview = await move_folder(str(folder), destination=str(destination), new_name=new_name)
    reply = await move_folder(
        str(folder), destination=str(destination), new_name=new_name,
        confirm=True, preview_code="zzzzz",
    )
    return preview, reply


# ---------------------------------------------------------------------------
# Moving and renaming on one drive
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_folder_moves_with_everything_in_it(kits, tmp_path, monkeypatch):
    before = _snapshot(kits)

    def refuse(*args, **kwargs):
        raise AssertionError("copied")

    monkeypatch.setattr(shutil, "copyfile", refuse)  # one rename, no copying
    reply = await preview_first(move_folder, str(kits), destination=str(tmp_path / "Drive"))

    assert "Moved the folder" in reply
    assert not kits.exists()
    assert _snapshot(tmp_path / "Drive" / "Drum Kits") == before
    (change,) = read_batches()
    assert change["kind"] == FOLDER_MOVE and change["files"] == 4


@pytest.mark.asyncio
async def test_a_folder_moves_and_takes_a_new_name(kits, tmp_path):
    await preview_first(
        move_folder, str(kits), destination=str(tmp_path / "Drive"), new_name="Drum Kits Drive 2"
    )

    assert (tmp_path / "Drive" / "Drum Kits Drive 2" / "909 Kit" / "snare.wav").exists()


@pytest.mark.asyncio
async def test_a_folder_is_renamed_where_it_is(kits):
    reply = await preview_first(move_folder, str(kits), new_name="Kits")

    assert "Renamed the folder" in reply
    assert (kits.parent / "Kits" / "808 Kit" / "kick.wav").exists()
    (change,) = read_batches()
    assert change["kind"] == FOLDER_RENAME


@pytest.mark.asyncio
async def test_a_rename_that_only_changes_capitals_works(kits):
    await preview_first(move_folder, str(kits), new_name="DRUM KITS")

    assert [p.name for p in kits.parent.iterdir()] == ["DRUM KITS"]


@pytest.mark.asyncio
async def test_nothing_moves_when_the_history_cannot_be_saved(kits, tmp_path, monkeypatch):
    def refuse(items):
        raise PermissionError("read-only")

    monkeypatch.setattr(_rename_log, "_write_batches", refuse)
    reply = await preview_first(move_folder, str(kits), destination=str(tmp_path / "Drive"))

    assert reply.startswith("NOT DONE: nothing was moved")
    assert kits.exists()


# ---------------------------------------------------------------------------
# Always refused, in the preview and on the go-ahead
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["itself", "holder"])
async def test_a_library_or_a_folder_holding_one_is_refused(which, kits, tmp_path):
    library = tmp_path / "Library"
    folder = library if which == "itself" else tmp_path
    for text in await _refused(folder, tmp_path / "Elsewhere"):
        assert "it is the library 'Library', or holds it" in text
    assert library.exists()


@pytest.mark.asyncio
async def test_a_folder_inside_a_library_can_move(kits, tmp_path):
    set_libraries({"Library": kits.parent})

    preview = await move_folder(str(kits), destination=str(tmp_path / "Drive"))

    assert "Preview code:" in preview


@pytest.mark.asyncio
async def test_the_top_of_a_drive_is_refused(kits, tmp_path, monkeypatch):
    real = os.path.ismount
    monkeypatch.setattr(os.path, "ismount", lambda p: os.fspath(p) == str(kits) or real(p))

    for text in await _refused(kits, tmp_path / "Drive"):
        assert "it is the top of a drive" in text
    assert kits.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["itself", "holder"])
async def test_the_home_folder_or_one_holding_it_is_refused(which, kits, tmp_path, monkeypatch):
    home = tmp_path / "Samples"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    folder = home if which == "itself" else tmp_path

    for text in await _refused(folder, tmp_path / "Drive" if which == "itself" else "", "x" if which == "holder" else ""):
        assert "it is the home folder, or holds it" in text
    assert kits.exists()


@pytest.mark.asyncio
async def test_an_app_is_refused(kits, tmp_path):
    app = tmp_path / "Any Player.app"
    _write(app / "Contents" / "Info.plist", "PLIST")

    for text in await _refused(app, tmp_path / "Drive"):
        assert "it is an app" in text
    assert app.exists()


@pytest.mark.asyncio
async def test_a_programs_own_folder_is_refused(kits, tmp_path, monkeypatch):
    programs = tmp_path / "Programs"
    _write(programs / "Any Player" / "player.exe", "EXE")
    monkeypatch.setenv("PROGRAMFILES", str(programs))

    own = await _refused(programs / "Any Player", tmp_path / "Drive")
    holder = await _refused(programs, tmp_path / "Drive")

    for text in own:
        assert "it is an installed program's own folder" in text
    for text in holder:
        assert "it holds the folder where programs are installed" in text
    assert (programs / "Any Player" / "player.exe").exists()


@pytest.mark.asyncio
async def test_a_shortcut_to_a_folder_is_refused(kits, tmp_path):
    link = tmp_path / "Kits link"
    try:
        link.symlink_to(kits, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")

    for text in await _refused(link, tmp_path / "Drive"):
        assert "it is a shortcut to a folder" in text
    assert link.is_symlink() and kits.exists()


@pytest.mark.asyncio
async def test_a_destination_inside_the_folder_is_refused(kits):
    for text in await _refused(kits, kits / "808 Kit"):
        assert "the destination is inside the folder itself" in text
    assert (kits / "808 Kit" / "kick.wav").exists()


@pytest.mark.asyncio
async def test_a_file_is_not_a_folder(kits):
    reply = await move_folder(str(kits / "readme.pdf"), new_name="x")

    assert "is a file, not a folder" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["Drum Kits", "", "./Drum Kits"])
async def test_a_folder_must_be_a_full_path(path, kits):
    reply = await move_folder(path, new_name="x")

    assert "is not a full folder path" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["a/b", "c:d", ".hidden", ".."])
async def test_a_new_name_must_be_a_plain_name(name, kits):
    reply = await move_folder(str(kits), new_name=name)

    assert "can't be a folder name" in reply
    assert kits.exists()


# ---------------------------------------------------------------------------
# A taken name stops it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["folder", "empty folder", "file", "broken shortcut"])
async def test_a_taken_name_stops_it_and_nothing_is_merged_or_replaced(holder, kits, tmp_path):
    taken = tmp_path / "Drive" / "Drum Kits"
    if holder == "folder":
        _write(taken / "other.wav", "OTHER")
    elif holder == "empty folder":
        taken.mkdir(parents=True)
    elif holder == "file":
        _write(taken, "A FILE")
    else:
        taken.parent.mkdir(parents=True)
        try:
            taken.symlink_to(tmp_path / "nowhere")
        except (OSError, NotImplementedError):
            pytest.skip("this system does not allow creating shortcuts here")
    before = _snapshot(tmp_path)

    preview, reply = await _refused(kits, tmp_path / "Drive")

    for text in (preview, reply):
        assert "the name Drum Kits is already taken" in text
        assert "Ask the user for another name" in text
    assert _snapshot(tmp_path) == before
    assert sorted(p.name for p in (tmp_path / "Drive").iterdir()) == ["Drum Kits"]


@pytest.mark.asyncio
async def test_a_name_taken_at_the_last_moment_is_not_replaced(kits, tmp_path, monkeypatch):
    """Taken while the contents were being checked, after the first name check."""
    request = {"destination": str(tmp_path / "Drive")}
    code = preview_code(await move_folder(str(kits), **request))
    real = folders.read_contents

    def read_then_take(folder):
        contents = real(folder)
        (tmp_path / "Drive" / "Drum Kits").mkdir(parents=True)  # empty: a rename would replace it
        return contents

    monkeypatch.setattr(folders, "read_contents", read_then_take)
    reply = await move_folder(str(kits), **request, confirm=True, preview_code=code)

    assert "already taken" in reply
    assert kits.exists()
    assert list((tmp_path / "Drive" / "Drum Kits").iterdir()) == []


# ---------------------------------------------------------------------------
# The yes covers exactly what was inside
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["added", "removed", "changed", "folder added"])
async def test_a_change_inside_after_the_preview_stops_the_move(change, kits, tmp_path):
    request = {"destination": str(tmp_path / "Drive")}
    code = preview_code(await move_folder(str(kits), **request))
    if change == "added":
        _write(kits / "909 Kit" / "hat.wav", "HAT")
    elif change == "removed":
        (kits / "808 Kit" / "notes.txt").unlink()
    elif change == "changed":
        (kits / "808 Kit" / "kick.wav").write_text("A LONGER NEW VERSION")
    else:
        (kits / "New Kit").mkdir()

    reply = await move_folder(str(kits), **request, confirm=True, preview_code=code)

    assert reply.startswith("NOT DONE: nothing was moved")
    assert "added, removed or changed" in reply
    assert preview_code(reply)  # a new preview to approve
    assert kits.exists() and not (tmp_path / "Drive").exists()


@pytest.mark.asyncio
async def test_finder_rewriting_its_own_file_does_not_stop_the_move(kits, tmp_path):
    _write(kits / ".DS_Store", "FINDER")
    request = {"destination": str(tmp_path / "Drive")}
    code = preview_code(await move_folder(str(kits), **request))
    (kits / ".DS_Store").write_text("FINDER, REWRITTEN AND LONGER")

    reply = await move_folder(str(kits), **request, confirm=True, preview_code=code)

    assert "Moved the folder" in reply
    assert (tmp_path / "Drive" / "Drum Kits" / ".DS_Store").exists()


# ---------------------------------------------------------------------------
# What the preview says
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_preview_counts_samples_and_other_files_apart(kits, tmp_path):
    preview = await move_folder(str(kits), destination=str(tmp_path / "Drive"), new_name="New")

    assert f"Now:   {kits}" in preview
    assert f"After: {tmp_path / 'Drive' / 'New'}" in preview
    assert "New name: New" in preview
    assert "Inside: 2 folder(s), 2 sample file(s), 2 other file(s)" in preview
    assert "  (the folder itself): 0 sample(s), 1 other file(s)" in preview
    assert "  808 Kit/: 1 sample(s), 1 other file(s)" in preview
    assert "  909 Kit/: 1 sample(s), 0 other file(s)" in preview
    assert "Same drive" in preview
    assert "Projects that use samples in this folder may not find them after the move" in preview


@pytest.mark.asyncio
async def test_a_long_list_of_folders_is_cut_but_the_totals_cover_everything(tmp_path):
    big = tmp_path / "Big"
    for n in range(FOLDERS_LISTED + 5):
        _write(big / f"Kit {n:02d}" / "kick.wav", "K")

    preview = await move_folder(str(big), destination=str(tmp_path / "Drive"))

    assert f"Inside: {FOLDERS_LISTED + 5} folder(s), {FOLDERS_LISTED + 5} sample file(s)" in preview
    assert preview.count(": 1 sample(s), 0 other file(s)") == FOLDERS_LISTED
    assert "... and 5 more folder(s)" in preview


@pytest.mark.asyncio
async def test_a_folder_inside_a_program_is_warned_about(tmp_path):
    inside = tmp_path / "Any Player.app" / "Contents" / "Kits"
    _write(inside / "kick.wav", "K")

    preview = await move_folder(str(inside), destination=str(tmp_path / "Drive"))

    assert "WARNING: this folder is inside an installed program" in preview


@pytest.mark.asyncio
async def test_leftover_temporary_files_in_the_destination_are_pointed_out(kits, tmp_path):
    leftover = _write(tmp_path / "Drive" / ".digr-k3j9x2", "HALF")

    preview = await move_folder(str(kits), destination=str(tmp_path / "Drive"))

    assert str(leftover) in preview


@pytest.mark.asyncio
async def test_a_code_for_one_destination_does_not_approve_another(kits, tmp_path):
    code = preview_code(await move_folder(str(kits), destination=str(tmp_path / "One")))

    reply = await move_folder(
        str(kits), destination=str(tmp_path / "Two"), confirm=True, preview_code=code
    )

    assert reply.startswith("NOT DONE: nothing was moved")
    assert kits.exists() and not (tmp_path / "Two").exists()
