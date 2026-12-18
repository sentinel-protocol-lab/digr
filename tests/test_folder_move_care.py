"""move_folder: carrying on, cancelling and errors are as careful as the
first step.

Two drives are faked and the clock made to jump, as in
test_move_folder_drives.py, whose fixtures and helpers are used here.
"""

import errno
import json
import os

import pytest

from digr.tools import _rename_log, folders
from digr.tools._rename_log import read_batches
from digr.tools._shared import set_libraries
from digr.tools.folders import HISTORY_STILL_LISTS, MARKER, move_folder
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _carry_on,
    _drive,
    _job_code,
    _snapshot,
    _start,
    _until_removing,
    _write,
    kits,
    slow_clock,
    two_drives,
)


def _hidden(tmp_path):
    return _drive(tmp_path) / ".Drum Kits.digr-unfinished"


def _files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def _shortcut(link, to):
    try:
        link.symlink_to(to, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")


# ---------------------------------------------------------------------------
# Carrying on asks the refusals again (L6)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_folder_refused_since_the_last_step_stops_and_keeps_every_original(
    kits, tmp_path, two_drives, slow_clock
):
    before = _snapshot(kits)
    first = await _start(kits, tmp_path)  # one file copied
    set_libraries({"Library": tmp_path / "Library", "Kits": kits})

    reply = await move_folder(job_code=_job_code(first), confirm=True)

    assert reply.startswith("NOT DONE:")
    assert "can't be moved now, because it is the library 'Kits'" in reply
    assert not _job_code(reply)
    assert _snapshot(kits) == before
    assert not (_drive(tmp_path) / "Drum Kits").exists()


@pytest.mark.asyncio
async def test_a_folder_refused_while_removing_keeps_the_job_until_it_is_cleared(
    kits, tmp_path, two_drives, slow_clock
):
    removing = await _until_removing(await _start(kits, tmp_path))
    left = _files(kits)
    set_libraries({"Library": tmp_path / "Library", "Kits": kits})

    refused = await move_folder(job_code=_job_code(removing), confirm=True)
    after = _files(kits)
    set_libraries({"Library": tmp_path / "Library"})
    replies = await _carry_on(refused)

    assert refused.startswith("NOT DONE:")
    assert "can't be moved now, because it is the library 'Kits'" in refused
    assert "Nothing more was removed" in refused
    assert _job_code(refused) == _job_code(removing)
    assert left and after == left
    assert "Moved the folder" in replies[-1]
    assert not kits.exists()


@pytest.mark.asyncio
async def test_an_undo_refused_since_the_last_step_stops(kits, tmp_path, two_drives, slow_clock):
    await _carry_on(await _start(kits, tmp_path))
    moved = _drive(tmp_path) / "Drum Kits"
    before = _snapshot(moved)
    first = await preview_first(undo_change)  # one file copied back
    set_libraries({"Library": tmp_path / "Library", "Moved": moved})

    reply = await undo_change(job_code=_job_code(first), confirm=True)

    assert reply.startswith("NOT DONE:")
    assert "can't be moved back now, because it is the library 'Moved'" in reply
    assert _snapshot(moved) == before
    assert len(read_batches()) == 1


# ---------------------------------------------------------------------------
# Errors stop the job with a reason (L7)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a folder the user can't write in")
async def test_a_drive_that_will_not_take_the_hidden_folder_stops_with_the_reason(kits, tmp_path, two_drives):
    before = _snapshot(kits)
    drive = _drive(tmp_path)
    drive.mkdir()
    drive.chmod(0o555)
    try:
        reply = await _start(kits, tmp_path)
    finally:
        drive.chmod(0o755)

    assert reply.startswith("NOT DONE:")
    assert "could not be made or updated" in reply
    assert _snapshot(kits) == before


@pytest.mark.asyncio
async def test_a_marker_that_cannot_be_written_stops_with_the_reason(
    kits, tmp_path, two_drives, slow_clock, monkeypatch
):
    before = _snapshot(kits)
    first = await _start(kits, tmp_path)

    def cannot_write(job):
        raise OSError(errno.EIO, "input/output error")

    monkeypatch.setattr(folders, "_write_marker", cannot_write)
    reply = await move_folder(job_code=_job_code(first), confirm=True)

    assert reply.startswith("NOT DONE:")
    assert "could not be made or updated (input/output error)" in reply
    assert _snapshot(kits) == before


@pytest.mark.asyncio
async def test_a_destination_that_cannot_be_listed_still_gives_a_preview(kits, tmp_path, monkeypatch):
    drive = tmp_path / "Drive"
    drive.mkdir()
    real = os.listdir

    def listdir(path="."):
        if os.fspath(path) == os.fspath(drive):
            raise PermissionError(errno.EACCES, "permission denied")
        return real(path)

    monkeypatch.setattr(os, "listdir", listdir)
    preview = await move_folder(str(kits), destination=str(drive))

    assert preview.startswith("PREVIEW")
    assert "Preview code:" in preview


@pytest.mark.asyncio
async def test_a_name_too_long_for_its_hidden_folder_is_refused(kits, tmp_path, two_drives):
    before = _snapshot(kits)
    request = {"destination": str(_drive(tmp_path)), "new_name": "x" * 240}
    _drive(tmp_path).mkdir()

    preview = await move_folder(str(kits), **request)

    assert "too long to copy to another drive in steps" in preview
    assert "Preview code:" not in preview
    assert _snapshot(kits) == before


# ---------------------------------------------------------------------------
# A move however it was typed (L8)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_cancel_typed_another_way_finds_the_move(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    _shortcut(tmp_path / "Via", kits.parent)
    request = {"folder": str(tmp_path / "Via" / "Drum Kits"), "destination": str(_drive(tmp_path))}

    preview = await move_folder(**request, cancel=True)
    done = await move_folder(**request, cancel=True, confirm=True, preview_code=preview_code(preview))

    assert "PREVIEW -- CANCEL" in preview
    assert done.startswith("Removed Digr's unfinished copy")
    assert not _hidden(tmp_path).exists()
    assert _rename_log.saved_folder_jobs() == {}
    assert "There is no unfinished move" in await move_folder(job_code=_job_code(first), confirm=True)


@pytest.mark.asyncio
async def test_a_second_go_ahead_typed_another_way_replaces_the_first_job(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    _shortcut(tmp_path / "Via", kits.parent)
    request = {"destination": str(_drive(tmp_path))}
    via = str(tmp_path / "Via" / "Drum Kits")

    preview = await move_folder(via, **request)
    second = await move_folder(via, **request, confirm=True, preview_code=preview_code(preview))

    assert "There is no unfinished move" in await move_folder(job_code=_job_code(first), confirm=True)
    assert _job_code(second) and _job_code(second) != _job_code(first)
    assert "Copied" in second  # it took over the copy, rather than stopping on it


# ---------------------------------------------------------------------------
# Cancel removes only what is inside the hidden folder (L10)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["up and out", "a full path", "through a shortcut"])
async def test_cancel_never_removes_a_listed_path_outside_the_hidden_folder(
    how, kits, tmp_path, two_drives, slow_clock
):
    first = await _start(kits, tmp_path)
    # The job is forgotten, so cancel goes by the marker on the drive.
    folders._jobs.clear()
    _rename_log.forget_folder_job(_job_code(first))
    hidden = _hidden(tmp_path)
    victim = _write(tmp_path / "Elsewhere" / "victim.wav", "NOT DIGR'S")
    listed = {
        "up and out": "../../Elsewhere/victim.wav",
        "a full path": str(victim),
        "through a shortcut": "way out/victim.wav",
    }[how]
    if how == "through a shortcut":
        _shortcut(hidden / "way out", victim.parent)
    marker = json.loads((hidden / MARKER).read_text())
    marker["written"].append(listed)
    (hidden / MARKER).write_text(json.dumps(marker))
    request = {"folder": str(kits), "destination": str(_drive(tmp_path))}

    preview = await move_folder(**request, cancel=True)
    done = await move_folder(**request, cancel=True, confirm=True, preview_code=preview_code(preview))

    assert victim.read_text() == "NOT DIGR'S"
    assert "not inside the hidden folder, so never removed" in preview
    assert listed in done
    assert done.startswith("Removed Digr's unfinished copy")


# ---------------------------------------------------------------------------
# Nothing to do, however the destination was typed (L13)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_same_place_typed_another_way_with_the_same_name_is_nothing_to_do(kits, tmp_path):
    _shortcut(tmp_path / "Via", kits.parent)

    reply = await move_folder(str(kits), destination=str(tmp_path / "Via"))

    assert reply.startswith("Nothing to do:")
    assert read_batches() == []


# ---------------------------------------------------------------------------
# A recorded move that didn't happen, and couldn't be taken out (L14)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_rename_whose_record_stays_says_so(kits, tmp_path, monkeypatch):
    def cannot_rename(old, new, **options):
        raise OSError(errno.EACCES, "permission denied")

    monkeypatch.setattr(os, "rename", cannot_rename)
    monkeypatch.setattr("digr.tools._shared._no_replace_call", False)  # so the stand-in above is used
    monkeypatch.setattr(folders, "finish_change", lambda *args, **details: False)

    reply = await preview_first(move_folder, str(kits), destination=str(tmp_path / "Drive"))

    assert reply.startswith("NOT DONE:")
    assert HISTORY_STILL_LISTS in reply


@pytest.mark.asyncio
async def test_a_copy_that_cannot_be_named_whose_record_stays_says_so(kits, tmp_path, two_drives, monkeypatch):
    before = _snapshot(kits)
    faked = os.rename

    def rename(old, new, **options):
        if os.fspath(old).endswith(".digr-unfinished"):
            raise OSError(errno.EIO, "input/output error")
        return faked(old, new, **options)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr("digr.tools._shared._no_replace_call", False)  # so the stand-in above is used
    monkeypatch.setattr(folders, "finish_change", lambda *args, **details: False)

    reply = await _start(kits, tmp_path)

    assert reply.startswith("NOT DONE:")
    assert "could not be given its name" in reply
    assert HISTORY_STILL_LISTS in reply
    assert _snapshot(kits) == before


def test_two_folders_the_disk_tells_apart_are_never_one_move(tmp_path, monkeypatch):
    # On a disk that tells capitals apart, "Kit" and "kit" are two folders.
    # Stood in for here, so it runs the same on every disk.
    (tmp_path / "Kit").mkdir()
    if not (tmp_path / "kit").exists():
        (tmp_path / "kit").mkdir()
    monkeypatch.setattr(folders, "same_folder", lambda one, two: False)

    assert not folders._same_path(tmp_path / "Kit", tmp_path / "kit")
