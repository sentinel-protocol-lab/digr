"""undo_change for folder moves and renames: on one drive, back across drives
in steps, and what it says when the folder has changed or can't go back.
"""

import errno
import os
import re

import pytest

from digr.tools import folders
from digr.tools._rename_log import read_batches
from digr.tools._shared import set_libraries
from digr.tools.folders import move_folder
from digr.tools.undo import undo_change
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


def _job_code(text):
    codes = re.findall(r"^Job code: (\w+)$", text, re.MULTILINE)
    return codes[0] if codes else ""


@pytest.fixture
def kits(tmp_path):
    folder = tmp_path / "Samples" / "Drum Kits"
    _write(folder / "808 Kit" / "kick.wav", "808 KICK")
    _write(folder / "808 Kit" / "notes.txt", "NOTES")
    _write(folder / "909 Kit" / "snare.wav", "909 SNARE")
    set_libraries({"Library": tmp_path / "Library"})
    (tmp_path / "Library").mkdir()
    folders._jobs.clear()
    return folder


@pytest.fixture
def two_drives(monkeypatch):
    real = os.rename

    def rename(old, new, **options):
        if os.path.dirname(os.fspath(old)) != os.path.dirname(os.fspath(new)):
            raise OSError(errno.EXDEV, "another drive")
        return real(old, new, **options)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(folders, "same_drive", lambda one, two: False)


@pytest.fixture
def slow_clock(monkeypatch):
    now = [0.0]

    def clock():
        now[0] += 30
        return now[0]

    monkeypatch.setattr(folders, "_clock", clock)


async def _move(kits, tmp_path, **choices):
    return await preview_first(move_folder, str(kits), **choices)


# ---------------------------------------------------------------------------
# One drive
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_folder_move_is_undone(kits, tmp_path):
    before = _snapshot(kits)
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))

    reply = await preview_first(undo_change)

    assert "Moved the folder back" in reply
    assert _snapshot(kits) == before
    assert not (tmp_path / "Drive" / "Drum Kits").exists()
    assert read_batches() == []


@pytest.mark.asyncio
async def test_a_folder_rename_is_undone(kits, tmp_path):
    await _move(kits, tmp_path, new_name="Kits")

    preview = await undo_change()
    reply = await undo_change(confirm=True, preview_code=preview_code(preview))

    assert "renamed the folder" in preview and "renamed back" in preview
    assert "Moved the folder back" in reply
    assert (kits / "808 Kit" / "kick.wav").exists()


@pytest.mark.asyncio
async def test_a_capitals_only_rename_is_undone(kits, tmp_path):
    await _move(kits, tmp_path, new_name="DRUM KITS")

    await preview_first(undo_change)

    assert [p.name for p in kits.parent.iterdir()] == ["Drum Kits"]


@pytest.mark.asyncio
async def test_the_preview_says_how_the_contents_differ(kits, tmp_path):
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    _write(tmp_path / "Drive" / "Drum Kits" / "909 Kit" / "hat.wav", "HAT")

    preview = await undo_change()

    assert "That is now 4 files, 3 when it was moved." in preview
    assert "Inside now: 2 folder(s), 3 sample file(s), 1 other file(s)" in preview


@pytest.mark.asyncio
async def test_the_preview_says_nothing_about_differences_when_there_are_none(kits, tmp_path):
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))

    preview = await undo_change()

    assert "when it was moved" not in preview


@pytest.mark.asyncio
async def test_a_change_inside_after_the_undo_preview_stops_it(kits, tmp_path):
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    code = preview_code(await undo_change())
    _write(tmp_path / "Drive" / "Drum Kits" / "new.wav", "NEW")

    reply = await undo_change(confirm=True, preview_code=code)

    assert reply.startswith("NOT DONE: nothing was moved")
    assert (tmp_path / "Drive" / "Drum Kits" / "new.wav").exists()
    assert not kits.exists()


@pytest.mark.asyncio
async def test_a_taken_old_name_is_kept_for_later(kits, tmp_path):
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    _write(kits / "someone else.wav", "THEIRS")  # a new folder in the old place

    preview = await undo_change()

    assert "Can't be undone now" in preview and "is taken there" in preview
    assert preview_code(preview) == ""
    assert len(read_batches()) == 1
    assert _snapshot(kits) == {"someone else.wav": "THEIRS"}


@pytest.mark.asyncio
async def test_a_folder_that_has_become_a_library_is_not_moved_back(kits, tmp_path):
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    set_libraries({"Kits": tmp_path / "Drive" / "Drum Kits"})

    preview = await undo_change()

    assert "it is the library 'Kits'" in preview
    assert preview_code(preview) == ""


@pytest.mark.asyncio
async def test_a_folder_gone_since_is_removed_from_the_history_with_a_yes(kits, tmp_path):
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    (tmp_path / "Drive" / "Drum Kits").rename(tmp_path / "Drive" / "Elsewhere")

    preview = await undo_change()
    assert len(read_batches()) == 1
    reply = await undo_change(confirm=True, preview_code=preview_code(preview))

    assert "will be removed from the history" in preview
    assert "Removed from the history (1)" in reply
    assert read_batches() == []
    assert (tmp_path / "Drive" / "Elsewhere" / "808 Kit" / "kick.wav").exists()


@pytest.mark.asyncio
async def test_an_old_folder_that_no_longer_exists_is_made_again(kits, tmp_path):
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    kits.parent.rmdir()

    await preview_first(undo_change)

    assert (kits / "909 Kit" / "snare.wav").exists()


@pytest.mark.asyncio
async def test_an_older_file_move_inside_a_moved_folder_waits_for_the_folder(kits, tmp_path):
    from digr.tools.organize import copy_samples

    await preview_first(copy_samples, [str(kits / "808 Kit" / "kick.wav")], str(kits / "909 Kit"), move=True)
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))

    reply = await undo_change(change=2)

    assert "change 2 can't be undone yet, because change(s) 1" in reply


# ---------------------------------------------------------------------------
# Back across drives, in steps
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_move_to_another_drive_is_undone_back_across(kits, tmp_path, two_drives):
    before = _snapshot(kits)
    await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    assert not kits.exists()

    preview = await undo_change()
    reply = await undo_change(confirm=True, preview_code=preview_code(preview))

    assert "Another drive:" in preview
    assert "Moved the folder back" in reply
    assert "To put it back" not in reply
    assert _snapshot(kits) == before
    assert not (tmp_path / "Drive" / "Drum Kits").exists()
    assert read_batches() == []


@pytest.mark.asyncio
async def test_undo_across_drives_goes_in_steps_carried_on_by_undo_change(kits, tmp_path, two_drives, slow_clock):
    before = _snapshot(kits)
    reply = await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    for _ in range(30):
        if not _job_code(reply):
            break
        reply = await move_folder(job_code=_job_code(reply), confirm=True)
    assert not kits.exists()

    reply = await preview_first(undo_change)
    first = reply
    for _ in range(30):
        if not _job_code(reply):
            break
        assert "undo_change(job_code=" in reply
        assert len(read_batches()) == 1  # still listed until it is all back
        reply = await undo_change(job_code=_job_code(reply), confirm=True)

    assert first.startswith("Copied 1 of 3 files")
    assert "Moved the folder back" in reply
    assert _snapshot(kits) == before
    assert read_batches() == []


@pytest.mark.asyncio
async def test_undo_across_drives_that_stops_keeps_the_change(kits, tmp_path, two_drives, slow_clock, monkeypatch):
    reply = await _move(kits, tmp_path, destination=str(tmp_path / "Drive"))
    for _ in range(30):
        if not _job_code(reply):
            break
        reply = await move_folder(job_code=_job_code(reply), confirm=True)
    first = await preview_first(undo_change)
    (tmp_path / "Drive" / "Drum Kits" / "909 Kit" / "snare.wav").write_text("CHANGED, AND LONGER")

    reply = await undo_change(job_code=_job_code(first), confirm=True)
    for _ in range(30):
        if not _job_code(reply):
            break
        reply = await undo_change(job_code=_job_code(reply), confirm=True)

    assert reply.startswith("NOT DONE:")
    assert len(read_batches()) == 1
    assert (tmp_path / "Drive" / "Drum Kits" / "808 Kit" / "kick.wav").exists()

