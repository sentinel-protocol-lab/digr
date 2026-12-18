"""A rename never replaces something that took the name at the last moment.

On macOS and Linux a plain rename silently replaces a file, or an empty
folder, that has the new name. Digr checks the name first, but something can
take it between that check and the rename. These tests take the name in that
gap, with the last check stood in for, and run the real rename on the disk.
"""

import os

import pytest

from digr.tools import _shared, folders
from digr.tools._rename_log import read_batches
from digr.tools._shared import Place, copy_or_move, rename_no_replace
from digr.tools.folders import move_folder
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _carry_on,
    _drive,
    _snapshot,
    _start,
    _write,
    kits,
    slow_clock,
    two_drives,
)


@pytest.fixture(params=["system call", "check first"])
def both_ways(request, monkeypatch):
    """Each test runs with the system's own rename that never replaces, and
    with the fallback for systems and drives that have none."""
    if request.param == "check first":
        monkeypatch.setattr(_shared, "_no_replace_call", False)
    return request.param


def _no_last_check(monkeypatch):
    """The name is free at every check, so only the rename itself can refuse."""
    monkeypatch.setattr(folders, "name_taken", lambda folder, target: "")


# ---------------------------------------------------------------------------
# The rename itself
# ---------------------------------------------------------------------------


def test_an_empty_folder_in_the_way_is_never_replaced(tmp_path, both_ways):
    _write(tmp_path / "Kit" / "kick.wav", "KICK")
    (tmp_path / "Taken").mkdir()

    with pytest.raises(FileExistsError):
        rename_no_replace(tmp_path / "Kit", tmp_path / "Taken")

    assert (tmp_path / "Kit" / "kick.wav").read_text() == "KICK"
    assert (tmp_path / "Taken").is_dir()


def test_a_file_in_the_way_is_never_replaced(tmp_path, both_ways):
    _write(tmp_path / "new.wav", "NEW")
    _write(tmp_path / "kick.wav", "SOMEONE ELSE'S")

    with pytest.raises(FileExistsError):
        rename_no_replace(tmp_path / "new.wav", tmp_path / "kick.wav")

    assert (tmp_path / "kick.wav").read_text() == "SOMEONE ELSE'S"
    assert (tmp_path / "new.wav").read_text() == "NEW"


def test_a_free_name_and_a_change_of_capitals_both_rename(tmp_path, both_ways):
    _write(tmp_path / "kit" / "kick.wav", "KICK")

    rename_no_replace(tmp_path / "kit", tmp_path / "Kit 2")
    rename_no_replace(tmp_path / "Kit 2", tmp_path / "KIT 2")

    assert os.listdir(tmp_path) == ["KIT 2"]


# ---------------------------------------------------------------------------
# Where Digr renames
# ---------------------------------------------------------------------------


def test_a_file_move_on_one_drive_never_replaces_a_file_that_took_the_name(tmp_path, both_ways):
    kick = _write(tmp_path / "Samples" / "kick.wav", "KICK")
    taker = _write(tmp_path / "Dest" / "kick.wav", "SOMEONE ELSE'S")

    with pytest.raises(FileExistsError):
        copy_or_move(kick, taker.parent, move=True, place=Place(target=taker))

    assert taker.read_text() == "SOMEONE ELSE'S"
    assert kick.read_text() == "KICK"


def test_a_copy_never_replaces_a_file_that_took_the_name_during_it(tmp_path, both_ways, monkeypatch):
    kick = _write(tmp_path / "Samples" / "kick.wav", "KICK")
    target = tmp_path / "Dest" / "kick.wav"
    target.parent.mkdir()
    real = _shared.shutil.copyfile

    def copy_while_someone_saves(src, dst, **options):
        real(src, dst, **options)
        target.write_text("SOMEONE ELSE'S")

    monkeypatch.setattr(_shared.shutil, "copyfile", copy_while_someone_saves)

    with pytest.raises(FileExistsError, match="appeared in that folder during the copy"):
        copy_or_move(kick, target.parent, place=Place(target=target))

    assert target.read_text() == "SOMEONE ELSE'S"
    assert sorted(os.listdir(target.parent)) == ["kick.wav"]  # no half copy left


@pytest.mark.asyncio
async def test_a_folder_renamed_on_one_drive_never_replaces_an_empty_folder(kits, tmp_path, both_ways, monkeypatch):
    before = _snapshot(kits)
    request = {"destination": str(tmp_path / "Dest")}
    (tmp_path / "Dest").mkdir()
    preview = await move_folder(str(kits), **request)
    (tmp_path / "Dest" / "Drum Kits").mkdir()
    _no_last_check(monkeypatch)

    reply = await move_folder(str(kits), **request, confirm=True, preview_code=preview_code(preview))

    assert reply.startswith("NOT DONE: the name Drum Kits was taken in")
    assert "since the preview" in reply
    assert _snapshot(kits) == before
    assert os.listdir(tmp_path / "Dest" / "Drum Kits") == []
    assert read_batches() == []


@pytest.mark.asyncio
async def test_a_finished_copy_is_never_named_over_an_empty_folder(
    kits, tmp_path, two_drives, slow_clock, both_ways, monkeypatch
):
    before = _snapshot(kits)
    first = await _start(kits, tmp_path)  # one file copied
    (_drive(tmp_path) / "Drum Kits").mkdir()
    _no_last_check(monkeypatch)

    replies = await _carry_on(first)

    assert replies[-1].startswith("NOT DONE: the name Drum Kits was taken in")
    assert _snapshot(kits) == before
    assert os.listdir(_drive(tmp_path) / "Drum Kits") == []
    assert read_batches() == []


@pytest.mark.asyncio
async def test_an_undo_on_one_drive_never_replaces_an_empty_folder(kits, tmp_path, both_ways, monkeypatch):
    await preview_first(move_folder, str(kits), destination=str(tmp_path / "Dest"))
    moved = tmp_path / "Dest" / "Drum Kits"
    before = _snapshot(moved)
    kits.mkdir()  # an empty folder where it is to go back
    _no_last_check(monkeypatch)

    reply = await preview_first(undo_change)

    assert reply.startswith("NOT DONE: the name Drum Kits was taken in")
    assert _snapshot(moved) == before
    assert os.listdir(kits) == []
    assert len(read_batches()) == 1
