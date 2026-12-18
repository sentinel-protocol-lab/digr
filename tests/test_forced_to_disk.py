"""A copy, and its name, are on the drive before an original is deleted.

A rename changes the folder, not the file, so the folder is forced to the
drive too. Folder moves flush each file in the ordinary way and give the
drive one full flush before naming (on a Mac a full flush empties the whole
drive's cache, so one covers them all); single-file moves keep a full flush
per file, because each original is deleted straight after its copy.
"""

import errno
import os
import sys
from pathlib import Path

import pytest

from digr.tools import _rename_log, _shared, folders
from digr.tools._rename_log import FOLDER_MOVE, begin_change, history_path
from digr.tools._shared import copy_or_move
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _carry_on,
    _drive,
    _snapshot,
    _start,
    _write,
    kits,
    two_drives,
)


@pytest.fixture
def events(monkeypatch):
    """Record, in order, each forced write, folder forced, rename and deletion."""
    happened = []
    real_rename, real_unlink = os.rename, os.unlink

    def force(path, full=True):
        happened.append(("file", Path(path).name, full))

    def force_folder(folder, full=True):
        happened.append(("folder", Path(folder), full))

    def rename(old, new, **options):
        real_rename(old, new, **options)
        happened.append(("renamed", Path(old), Path(new)))

    def unlink(path, **options):
        real_unlink(path, **options)
        happened.append(("deleted", Path(path)))

    monkeypatch.setattr(_shared, "force_to_disk", force)
    monkeypatch.setattr(_shared, "force_folder_to_disk", force_folder)
    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr("digr.tools._shared._no_replace_call", False)  # so the stand-in above is used
    monkeypatch.setattr(os, "unlink", unlink)
    return happened


def _first(happened, wanted):
    return next(i for i, event in enumerate(happened) if wanted(event))


# ---------------------------------------------------------------------------
# Single-file moves
# ---------------------------------------------------------------------------


def test_a_moved_file_and_its_name_get_a_full_flush_before_the_original_goes(
    tmp_path, two_drives, events
):
    src = _write(tmp_path / "Loose" / "snare.wav", "SNARE")
    dest = tmp_path / "Drive"

    copy_or_move(src, dest, move=True)

    kinds = [event[0] for event in events]
    deleted = _first(events, lambda e: e == ("deleted", src))
    assert ("file", events[kinds.index("file")][1], True) in events[:deleted]
    assert ("folder", dest, True) in events[:deleted]
    assert _first(events, lambda e: e[0] == "renamed") < _first(events, lambda e: e[0] == "folder")


# ---------------------------------------------------------------------------
# Folder moves
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_folder_copy_gets_ordinary_flushes_then_one_full_flush_before_naming(
    kits, tmp_path, two_drives, events
):
    hidden = _drive(tmp_path) / ".Drum Kits.digr-unfinished"
    target = _drive(tmp_path) / "Drum Kits"

    reply = await _start(kits, tmp_path)

    assert "Moved the folder" in reply
    files = [event for event in events if event[0] == "file"]
    assert len(files) == 4 and all(full is False for _, _, full in files)
    named = _first(events, lambda e: e == ("renamed", hidden, target))
    last_copy = max(i for i, event in enumerate(events) if event[0] == "file")
    assert ("folder", hidden, True) in events[last_copy:named]


@pytest.mark.asyncio
async def test_a_folder_moves_new_name_is_forced_before_any_original_goes(
    kits, tmp_path, two_drives, events
):
    hidden = _drive(tmp_path) / ".Drum Kits.digr-unfinished"
    target = _drive(tmp_path) / "Drum Kits"

    await _start(kits, tmp_path)

    named = _first(events, lambda e: e == ("renamed", hidden, target))
    first_original = _first(
        events, lambda e: e[0] == "deleted" and str(e[1]).startswith(str(kits))
    )
    assert ("folder", _drive(tmp_path), True) in events[named:first_original]


@pytest.mark.asyncio
async def test_a_drive_that_does_not_confirm_the_copy_stops_before_naming(
    kits, tmp_path, two_drives, monkeypatch
):
    before = _snapshot(kits)
    hidden = _drive(tmp_path) / ".Drum Kits.digr-unfinished"
    real = _shared.force_folder_to_disk

    def refuse_the_whole_copy(folder, full=True):
        if Path(folder) == hidden and full:  # not a file's own ordinary flush
            raise OSError(errno.EIO, "input/output error")
        return real(folder, full=full)

    monkeypatch.setattr(_shared, "force_folder_to_disk", refuse_the_whole_copy)

    reply = await _start(kits, tmp_path)

    assert "the other drive did not confirm the copy was saved" in reply
    assert _snapshot(kits) == before
    assert not (_drive(tmp_path) / "Drum Kits").exists()


@pytest.mark.asyncio
async def test_a_drive_that_does_not_confirm_the_name_removes_nothing_until_it_does(
    kits, tmp_path, two_drives, monkeypatch
):
    before = _snapshot(kits)
    real = _shared.force_folder_to_disk
    refused = []

    def refuse_once_for_the_destination(folder, full=True):
        if Path(folder) == _drive(tmp_path) and not refused:
            refused.append(folder)
            raise OSError(errno.EIO, "input/output error")
        return real(folder, full=full)

    monkeypatch.setattr(_shared, "force_folder_to_disk", refuse_once_for_the_destination)

    replies = await _carry_on(await _start(kits, tmp_path))

    assert "but the drive did not confirm the name was saved" in replies[0]
    assert "Nothing was removed from the original in this step" in replies[0]
    assert "Moved the folder" in replies[-1]
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before
    assert not kits.exists()


# ---------------------------------------------------------------------------
# The undo history
# ---------------------------------------------------------------------------


def test_the_history_folder_is_forced_to_disk_after_each_write(monkeypatch):
    seen = []

    def force_folder(folder, full=True):
        seen.append((Path(folder), history_path().exists()))

    monkeypatch.setattr(_shared, "force_folder_to_disk", force_folder)

    begin_change(FOLDER_MOVE, [("/a", "/b")])

    assert seen == [(history_path().parent, True)]
    assert _rename_log.read_batches()


# ---------------------------------------------------------------------------
# force_folder_to_disk itself
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Windows can't open a folder for this")
def test_forcing_a_real_folder_to_disk_works(tmp_path):
    _write(tmp_path / "x.wav", "X")

    _shared.force_folder_to_disk(tmp_path)
    _shared.force_folder_to_disk(tmp_path, full=False)

    assert (tmp_path / "x.wav").read_text() == "X"


def test_forcing_a_folder_does_nothing_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(_shared, "ON_WINDOWS", True)

    def never(*args, **kwargs):
        raise AssertionError("a folder was opened on Windows")

    monkeypatch.setattr(_shared.os, "open", never)

    _shared.force_folder_to_disk(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows can't open a folder for this")
@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOTSUP, errno.EBADF])
def test_a_drive_that_cannot_flush_a_folder_is_no_failure(code, tmp_path, monkeypatch):
    def cannot(fd, full):
        raise OSError(code, "not supported")

    monkeypatch.setattr(_shared, "_flush", cannot)

    _shared.force_folder_to_disk(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows can't open a folder for this")
def test_a_real_failure_to_flush_a_folder_is_reported(tmp_path, monkeypatch):
    def broken(fd, full):
        raise OSError(errno.EIO, "input/output error")

    monkeypatch.setattr(_shared, "_flush", broken)

    with pytest.raises(OSError):
        _shared.force_folder_to_disk(tmp_path)
