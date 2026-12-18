"""The undo history stays honest when the drive or the lock lets it down,
drives are judged by what is mounted, and undo's replies say what can be done.
"""

import errno
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from digr.tools import _rename_log, _shared, folders, undo
from digr.tools._rename_log import FILE_RENAME, HistoryError, begin_change, finish_change, history_path, read_batches
from digr.tools._shared import drive_missing, renamed_drive_hint, set_libraries
from digr.tools.folders import move_folder
from digr.tools.organize import copy_samples
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _drive,
    _job_code,
    _start,
    _until_removing,
    _write,
    kits,
    slow_clock,
    two_drives,
)


# ---------------------------------------------------------------------------
# A history swapped in that the drive didn't confirm (#7)
# ---------------------------------------------------------------------------


def _flush_fails(monkeypatch, times):
    """The drive won't confirm the next ``times`` flushes of a folder."""
    real = _shared.force_folder_to_disk
    calls = []

    def flush(folder, full=True):
        calls.append(folder)
        if len(calls) <= times:
            raise OSError(errno.EIO, "Input/output error")
        return real(folder, full)

    monkeypatch.setattr(_shared, "force_folder_to_disk", flush)


async def _rename_with_history_unconfirmed(tmp_path, monkeypatch, times):
    folder = _write(tmp_path / "Kits" / "kick.wav", "KICK").parent
    begin_change(FILE_RENAME, [(tmp_path / "a.wav", tmp_path / "b.wav")])  # an earlier change
    before = history_path().read_text()
    preview = await move_folder(str(folder), new_name="Renamed")
    _flush_fails(monkeypatch, times)
    reply = await move_folder(str(folder), new_name="Renamed", confirm=True, preview_code=preview_code(preview))
    return folder, before, reply


@pytest.mark.asyncio
async def test_a_history_the_drive_did_not_confirm_is_put_back_and_nothing_moves(tmp_path, monkeypatch):
    folder, before, reply = await _rename_with_history_unconfirmed(tmp_path, monkeypatch, times=1)

    assert reply.startswith("NOT DONE: nothing was moved, because the undo history")
    assert "could not be saved" in reply
    assert "may now list" not in reply
    assert history_path().read_text() == before
    assert folder.is_dir() and not (tmp_path / "Renamed").exists()


@pytest.mark.asyncio
async def test_a_history_that_cannot_be_put_back_either_says_it_may_list_the_change(tmp_path, monkeypatch):
    folder, _before, reply = await _rename_with_history_unconfirmed(tmp_path, monkeypatch, times=2)

    assert reply.startswith("NOT DONE: nothing was moved, because the undo history")
    assert "it may now list this change, which was not made" in reply
    assert folder.is_dir() and not (tmp_path / "Renamed").exists()


def test_finishing_a_change_the_drive_did_not_confirm_puts_the_history_back(tmp_path, monkeypatch):
    change_id = begin_change(FILE_RENAME, [(tmp_path / "a.wav", tmp_path / "b.wav")])
    before = history_path().read_text()
    _flush_fails(monkeypatch, times=1)

    assert finish_change(change_id, []) is False
    assert history_path().read_text() == before


# ---------------------------------------------------------------------------
# A settings folder the lock doesn't work on (#19)
# ---------------------------------------------------------------------------


def _flock_says(monkeypatch, code):
    def flock(fd, operation):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(_rename_log, "fcntl", SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=flock))


def test_a_settings_folder_that_cannot_be_locked_lets_the_change_through_at_once(tmp_path, monkeypatch):
    _flock_says(monkeypatch, errno.ENOLCK)

    started = time.monotonic()
    change_id = begin_change(FILE_RENAME, [(tmp_path / "a.wav", tmp_path / "b.wav")])

    assert time.monotonic() - started < 1  # no 5-second wait
    assert [change["id"] for change in read_batches()] == [change_id]


def test_any_other_locking_error_refuses_with_that_error(tmp_path, monkeypatch):
    _flock_says(monkeypatch, errno.EBADF)

    started = time.monotonic()
    with pytest.raises(HistoryError) as refused:
        begin_change(FILE_RENAME, [(tmp_path / "a.wav", tmp_path / "b.wav")])

    assert time.monotonic() - started < 1
    assert os.strerror(errno.EBADF) in str(refused.value)
    assert "busy" not in str(refused.value)
    assert read_batches() == []


# ---------------------------------------------------------------------------
# A drive counts as connected only when it is mounted (#3)
# ---------------------------------------------------------------------------


def _platform(monkeypatch, name, present=(), mounted=(), shortcuts=()):
    monkeypatch.setattr(_shared, "ON_MAC", name == "mac")
    monkeypatch.setattr(_shared, "ON_WINDOWS", name == "windows")
    monkeypatch.setattr(os.path, "isdir", lambda path: str(path) in present)
    monkeypatch.setattr(os.path, "ismount", lambda path: str(path) in mounted)
    monkeypatch.setattr(os.path, "islink", lambda path: str(path) in shortcuts)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows splits these Mac and Linux paths differently")
@pytest.mark.parametrize(
    "system, root",
    [("mac", "/Volumes/Kits"), ("linux", "/mnt/Kits"), ("linux", "/media/someone/Kits")],
)
def test_a_folder_left_where_a_drive_was_counts_as_unplugged(system, root, monkeypatch):
    _platform(monkeypatch, system, present={root})

    assert drive_missing(Path(root, "Samples", "kick.wav")) is True


def test_a_drive_top_that_is_a_shortcut_counts_as_connected(monkeypatch):
    root = "/Volumes/Macintosh HD"
    _platform(monkeypatch, "mac", present={root}, shortcuts={root})

    assert drive_missing(Path(root, "Users", "kick.wav")) is False


@pytest.mark.skipif(sys.platform == "win32", reason="Windows splits these Mac and Linux paths differently")
def test_an_unplugged_drive_says_how_to_bring_back_one_with_another_name(monkeypatch):
    _platform(monkeypatch, "mac")

    assert renamed_drive_hint(Path("/Volumes/Kits/Samples/kick.wav")) == (
        'If it now shows under another name (such as "Kits 1"), eject it and plug it in again.'
    )


@pytest.mark.asyncio
async def test_both_undo_previews_give_the_hint(tmp_path, monkeypatch):
    kick = _write(tmp_path / "Loose" / "kick.wav", "KICK")
    kits = _write(tmp_path / "Samples" / "Kits" / "snare.wav", "SNARE").parent
    set_libraries({})
    await preview_first(copy_samples, [str(kick)], str(tmp_path / "Drive"), move=True)
    real = undo.drive_missing
    monkeypatch.setattr(undo, "drive_missing", lambda path: "Drive" in str(path))
    file_preview = await undo_change()
    monkeypatch.setattr(undo, "drive_missing", real)
    await preview_first(move_folder, str(kits), new_name="Moved Kits")
    monkeypatch.setattr(folders, "drive_missing", lambda path: "Moved Kits" in str(path))
    folder_preview = await undo_change()

    for preview in (file_preview, folder_preview):
        assert "isn't connected" in preview
        assert "eject it and plug it in again" in preview


# ---------------------------------------------------------------------------
# Undo's replies (#8, #11)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_undoing_a_move_still_removing_its_originals_gives_the_moves_job(kits, tmp_path, two_drives, slow_clock):
    code = _job_code(await _until_removing(await _start(kits, tmp_path)))

    preview = await undo_change()

    assert "This move already has its real name at" in preview
    assert f'move_folder(job_code="{code}", confirm=true), then undo_change() can move it back.' in preview


@pytest.mark.asyncio
async def test_an_undo_across_drives_too_long_for_its_hidden_folder_says_to_move_it_by_hand(
    tmp_path, two_drives
):
    long_name = "K" * 240
    folder = _write(tmp_path / "Samples" / long_name / "kick.wav", "KICK").parent
    await preview_first(move_folder, str(folder), destination=str(_drive(tmp_path)), new_name="Short")
    assert (_drive(tmp_path) / "Short" / "kick.wav").exists()

    preview = await undo_change()

    assert "Digr can't move it back across drives: its hidden folder for the name" in preview
    assert "would pass 255 bytes. Move it back by hand in Finder; the change stays in the history." in preview
    assert "shorter new_name" not in preview
