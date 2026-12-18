"""Moves are recorded and can be undone; copies are not recorded.

All four copy and move tools share one move, so most checks run on each of
them. Everything here is made up, in temporary folders; conftest points the
history at a temporary settings folder.
"""

import errno
import os

import pytest

from digr.tools import _rename_log
from digr.tools._rename_log import FILE_MOVE, read_batches
from digr.tools._shared import set_libraries
from digr.tools.organize import copy_samples, rename_with_metadata
from digr.tools.undo import undo_change
from tests.conftest import preview_first
from tests.test_copy_move_places import TOOLS, _send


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


@pytest.fixture
def two_drives(monkeypatch):
    """Make a rename between two folders fail as it does between two drives."""
    real = os.rename

    def rename(old, new, **options):
        if os.path.dirname(old) != os.path.dirname(new):
            raise OSError(errno.EXDEV, "another drive")
        return real(old, new, **options)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr("digr.tools._shared._no_replace_call", False)  # so the stand-in above is used


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_move_then_undo_puts_every_file_back(tool, library, tmp_path):
    """Including one saved under a new name because its own was taken."""
    files = [
        _write(library / "A" / "kick.wav", "ONE"),
        _write(library / "B" / "kick.wav", "TWO"),
    ]
    before = _snapshot(library)

    moved = await _send(tool, files, tmp_path / "dest", move=True, confirm=True)
    assert "Moved 2/2" in moved
    assert "To move these back, call undo_change()." in moved
    (change,) = read_batches()
    assert change["kind"] == FILE_MOVE

    reply = await preview_first(undo_change)

    assert "Restored 2/2" in reply
    assert _snapshot(library) == before
    assert _snapshot(tmp_path / "dest") == {}
    assert read_batches() == []


@pytest.mark.asyncio
async def test_a_move_to_another_drive_is_undone_back_across(library, tmp_path, two_drives):
    kick = _write(library / "kick.wav", "KICK")
    await preview_first(copy_samples, [str(kick)], str(tmp_path / "dest"), move=True)
    assert not kick.exists()

    reply = await preview_first(undo_change)

    assert "Restored 1/1" in reply
    assert kick.read_text() == "KICK"
    assert _snapshot(tmp_path / "dest") == {}


@pytest.mark.asyncio
async def test_a_rename_then_a_move_are_undone_newest_first(library, tmp_path):
    kick = _write(library / "kick.wav", "KICK")
    await preview_first(rename_with_metadata, str(kick), prefix="p")
    await preview_first(
        copy_samples, [str(library / "p_kick.wav")], str(tmp_path / "dest"), move=True
    )

    refused = await undo_change(change=2)
    assert "change 2 can't be undone yet, because change(s) 1 touched" in refused

    await preview_first(undo_change)
    assert (library / "p_kick.wav").exists()
    await preview_first(undo_change)
    assert kick.read_text() == "KICK"
    assert read_batches() == []


@pytest.mark.asyncio
async def test_a_move_that_ended_in_both_places_is_not_recorded(
    library, tmp_path, two_drives, monkeypatch
):
    kick = _write(library / "kick.wav", "KICK")

    def refuse(path, **options):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "unlink", refuse)
    reply = await preview_first(copy_samples, [str(kick)], str(tmp_path / "dest"), move=True)

    assert "now in both places" in reply
    assert read_batches() == []
    assert "undo_change" not in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_copies_are_not_recorded(tool, library, tmp_path):
    kick = _write(library / "kick.wav", "KICK")

    reply = await _send(tool, [kick], tmp_path / "dest", move=False, confirm=True)

    assert "Copied 1/1" in reply
    assert read_batches() == []
    assert "undo_change" not in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_nothing_moves_when_the_history_cannot_be_saved(
    tool, library, tmp_path, monkeypatch
):
    kick = _write(library / "kick.wav", "KICK")

    def refuse(items):
        raise PermissionError("read-only")

    monkeypatch.setattr(_rename_log, "_write_batches", refuse)
    reply = await _send(tool, [kick], tmp_path / "dest", move=True, confirm=True)

    assert reply.startswith("NOT DONE: nothing was moved")
    assert "could not be saved (read-only)" in reply
    assert kick.read_text() == "KICK"
    assert not (tmp_path / "dest").exists()
