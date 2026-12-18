"""move_folder to another drive: Digr never writes over another job's marker,
knows the files it wrote even when it didn't get to list them, and leaves no
hidden folder behind.

Two drives are faked and the clock made to jump, as in
test_move_folder_drives.py, whose fixtures and helpers are used here.
"""

import errno
import json
import os
import shutil
from pathlib import Path

import pytest

from digr.tools import folders
from digr.tools.folders import MARKER, move_folder
from tests.conftest import preview_code
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _carry_on,
    _drive,
    _job_code,
    _snapshot,
    _start,
    _write,
    kits,
    slow_clock,
    two_drives,
)


def _hidden(tmp_path):
    return _drive(tmp_path) / ".Drum Kits.digr-unfinished"


def _marker(tmp_path):
    return json.loads((_hidden(tmp_path) / MARKER).read_text())


async def _cancel(code):
    request = {"job_code": code, "cancel": True}
    preview = await move_folder(**request)
    return preview, await move_folder(**request, confirm=True, preview_code=preview_code(preview))


# ---------------------------------------------------------------------------
# Another job's marker (#2, #5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_job_that_stops_after_a_takeover_never_writes_over_the_other_jobs_marker(
    kits, tmp_path, two_drives, monkeypatch
):
    copies = []
    real = folders._copy_whole

    def copy(src, target, **options):
        copies.append(src)
        if len(copies) == 2:
            # Another job of the same move takes the marker over, then this
            # one's copy fails, before its next timed rewrite.
            marker = _marker(tmp_path)
            marker["job"] = "another job of the same move"
            marker["written"] = ["the other job's file"]
            (_hidden(tmp_path) / MARKER).write_text(json.dumps(marker))
            raise OSError(errno.EIO, "Input/output error")
        return real(src, target, **options)

    monkeypatch.setattr(folders, "_copy_whole", copy)

    reply = await _start(kits, tmp_path)

    assert "could not be copied" in reply
    assert _marker(tmp_path)["job"] == "another job of the same move"
    assert _marker(tmp_path)["written"] == ["the other job's file"]


@pytest.mark.asyncio
async def test_a_takeover_that_cannot_write_the_marker_goes_on_as_a_new_copy(
    kits, tmp_path, two_drives, slow_clock, monkeypatch
):
    before = _snapshot(kits)
    await _start(kits, tmp_path)
    writes = []
    real = folders._write_marker

    def fails_once(job):
        writes.append(job)
        if len(writes) == 1:
            raise OSError(errno.EIO, "Input/output error")
        return real(job)

    monkeypatch.setattr(folders, "_write_marker", fails_once)

    reply = await _start(kits, tmp_path)  # a second go-ahead: the takeover fails
    replies = await _carry_on(reply)

    assert "taken over" not in reply
    assert "Moved the folder" in replies[-1]
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before


# ---------------------------------------------------------------------------
# Files Digr wrote but didn't record (#9)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_copy_that_fails_after_its_rename_is_still_listed(kits, tmp_path, two_drives, monkeypatch):
    real = folders._copy_whole

    def copied_then_failed(src, target, **options):
        real(src, target, **options)
        if src.name == "notes.txt":
            # The copy has its name, but the drive didn't confirm its folder.
            raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(folders, "_copy_whole", copied_then_failed)

    reply = await _start(kits, tmp_path)

    assert "808 Kit/notes.txt could not be copied" in reply
    assert "808 Kit/notes.txt" in _marker(tmp_path)["written"]


def _unlisted_copy(kits, tmp_path):
    """A copy Digr made of snare.wav but didn't get to list."""
    copy = _hidden(tmp_path) / "909 Kit" / "snare.wav"
    copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(kits / "909 Kit" / "snare.wav", copy)
    assert "909 Kit/snare.wav" not in _marker(tmp_path)["written"]
    return copy


@pytest.mark.asyncio
async def test_a_file_that_matches_its_original_as_a_copy_does_is_copied_over(
    kits, tmp_path, two_drives, slow_clock
):
    before = _snapshot(kits)
    first = await _start(kits, tmp_path)
    _unlisted_copy(kits, tmp_path)

    replies = await _carry_on(first)

    assert "Moved the folder" in replies[-1]
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before


@pytest.mark.asyncio
async def test_cancel_removes_a_file_that_matches_its_original_as_a_copy_does(
    kits, tmp_path, two_drives, slow_clock
):
    before = _snapshot(kits)
    first = await _start(kits, tmp_path)
    _unlisted_copy(kits, tmp_path)

    preview, reply = await _cancel(_job_code(first))

    assert "2 file(s) it wrote there" in preview
    assert "Removed Digr's unfinished copy" in reply
    assert not _hidden(tmp_path).exists()
    assert _snapshot(kits) == before


@pytest.mark.asyncio
async def test_a_file_of_the_same_size_but_another_date_still_stops_it(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    stranger = _write(_hidden(tmp_path) / "909 Kit" / "snare.wav", "NOT DIGRS")  # same size
    os.utime(stranger, (1_000_000_000, 1_000_000_000))

    replies = await _carry_on(first)

    assert "and Digr did not put it there" in replies[-1]
    assert stranger.read_text() == "NOT DIGRS"
    assert (kits / "909 Kit" / "snare.wav").read_text() == "909 SNARE"


@pytest.mark.asyncio
async def test_nothing_is_replaced_through_a_shortcut_leading_out_of_the_hidden_folder(
    kits, tmp_path, two_drives, slow_clock
):
    first = await _start(kits, tmp_path)
    # A folder in the hidden folder swapped for a shortcut to the original's.
    shutil.rmtree(_hidden(tmp_path) / "909 Kit")
    try:
        os.symlink(kits / "909 Kit", _hidden(tmp_path) / "909 Kit")
    except OSError:
        pytest.skip("this system won't make shortcuts")

    replies = await _carry_on(first)

    assert "leads out of the hidden folder" in replies[-1]
    assert (kits / "909 Kit" / "snare.wav").read_text() == "909 SNARE"


# ---------------------------------------------------------------------------
# Cancel and a shortcut to a folder (#13)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_removes_a_copied_shortcut_to_a_folder(kits, tmp_path, two_drives, slow_clock):
    try:
        os.symlink("808 Kit", kits / "0 Link")  # sorts first, so the first step copies it
    except OSError:
        pytest.skip("this system won't make shortcuts")
    first = await _start(kits, tmp_path)
    assert os.path.islink(_hidden(tmp_path) / "0 Link")

    _preview, reply = await _cancel(_job_code(first))

    assert "Removed Digr's unfinished copy" in reply
    assert not os.path.lexists(_hidden(tmp_path))
    assert (kits / "808 Kit" / "kick.wav").exists()


@pytest.mark.asyncio
async def test_cancel_lists_a_shortcut_to_a_folder_it_did_not_write(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    theirs = _hidden(tmp_path) / "theirs"
    try:
        os.symlink(tmp_path, theirs)
    except OSError:
        pytest.skip("this system won't make shortcuts")

    _preview, reply = await _cancel(_job_code(first))

    assert str(theirs) in reply
    assert os.path.islink(theirs)


# ---------------------------------------------------------------------------
# Naming, then removing the marker (#22)
# ---------------------------------------------------------------------------


class Crash(Exception):
    """Stands in for a forced quit at that moment."""


@pytest.mark.asyncio
async def test_a_crash_between_naming_and_removing_the_marker_leaves_the_folder_named(
    kits, tmp_path, two_drives, monkeypatch
):
    real = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.name == MARKER:
            raise Crash
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)

    with pytest.raises(Crash):
        await _start(kits, tmp_path)

    moved = _drive(tmp_path) / "Drum Kits"
    assert (moved / "808 Kit" / "kick.wav").read_text() == "808 KICK"
    assert (moved / MARKER).exists()  # the one small file a crash there leaves
    assert not os.path.lexists(_hidden(tmp_path))
