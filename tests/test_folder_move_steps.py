"""move_folder: the wording and counts of its replies, when a step's time
starts, and steps that run apart so other chats aren't held up.

Folder fixtures come from test_move_folder_drives.py.
"""

import asyncio
import re
import threading

import pytest

from digr.tools import folders
from digr.tools.folders import STILL_WORKING, move_folder
from tests.conftest import preview_code
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _drive,
    _job_code,
    _start,
    _write,
    kits,
    slow_clock,
    two_drives,
)


# ---------------------------------------------------------------------------
# Wording and counts (L1, L4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_cancel_turned_down_says_nothing_was_removed(kits, tmp_path, two_drives, slow_clock):
    await _start(kits, tmp_path)
    request = {"folder": str(kits), "destination": str(_drive(tmp_path))}

    refused = await move_folder(**request, cancel=True, confirm=True, preview_code="zzzzz")

    assert refused.startswith("NOT DONE: nothing was removed, because")
    assert "reremoved" not in refused


@pytest.mark.asyncio
async def test_finder_files_are_never_counted_as_originals_removed(kits, tmp_path, two_drives, slow_clock):
    _write(kits / ".DS_Store", "FINDER")
    _write(kits / "808 Kit" / ".DS_Store", "FINDER")
    reply = await _start(kits, tmp_path)
    counts = []
    while _job_code(reply):
        reply = await move_folder(job_code=_job_code(reply), confirm=True)
        found = re.search(r"Removed (\d+) of (\d+) originals so far", reply)
        if found:
            left = [p for p in kits.rglob("*") if p.is_file() and p.name != ".DS_Store"]
            counts.append((int(found[1]), int(found[2]) - len(left)))

    assert counts, "removing never stopped for time"
    assert all(said == gone for said, gone in counts)
    assert "Moved the folder" in reply


# ---------------------------------------------------------------------------
# The step's time starts when the call does (L9)
# ---------------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    """A clock that only moves when a test moves it."""
    now = [0.0]
    monkeypatch.setattr(folders, "_clock", lambda: now[0])
    return now


@pytest.mark.asyncio
async def test_reading_the_folder_counts_against_the_steps_time(kits, tmp_path, two_drives, clock, monkeypatch):
    request = {"destination": str(_drive(tmp_path))}
    preview = await move_folder(str(kits), **request)
    real = folders.read_contents

    def slow_read(folder):
        clock[0] += 50  # a very large folder
        return real(folder)

    monkeypatch.setattr(folders, "read_contents", slow_read)

    reply = await move_folder(str(kits), **request, confirm=True, preview_code=preview_code(preview))

    assert reply.startswith("Copied 0 of 4 files")
    assert _job_code(reply)


@pytest.mark.asyncio
async def test_naming_waits_for_the_next_step_when_time_is_up(kits, tmp_path, two_drives, clock, monkeypatch):
    real = folders._copy_whole

    def slow_copy(src, target, force=False):
        clock[0] += 12  # four files: 48 seconds in all, past the step's 45
        return real(src, target, force=force)

    monkeypatch.setattr(folders, "_copy_whole", slow_copy)

    reply = await _start(kits, tmp_path)

    assert reply.startswith("Copied 4 of 4 files")
    assert not (_drive(tmp_path) / "Drum Kits").exists()
    clock[0] += 100
    finished = await move_folder(job_code=_job_code(reply), confirm=True)
    assert "Moved the folder" in finished


# ---------------------------------------------------------------------------
# A step runs apart, and a second call meanwhile is turned away (L9)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_step_runs_apart_and_a_second_call_meanwhile_is_turned_away(kits, tmp_path, two_drives, monkeypatch):
    copying, release = threading.Event(), threading.Event()
    real = folders._copy_whole

    def held_copy(src, target, force=False):
        copying.set()
        release.wait(timeout=2)  # without it a test that fails would hang
        return real(src, target, force=force)

    monkeypatch.setattr(folders, "_copy_whole", held_copy)
    request = {"destination": str(_drive(tmp_path))}
    preview = await move_folder(str(kits), **request)

    first = asyncio.create_task(move_folder(str(kits), **request, confirm=True, preview_code=preview_code(preview)))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if copying.is_set():
            break
    assert not first.done()  # the chat isn't held up while it copies
    (code,) = folders._working
    by_code = await move_folder(job_code=code, confirm=True)
    cancel_by_code = await move_folder(job_code=code, cancel=True)
    cancel_by_folder = await move_folder(str(kits), **request, cancel=True)
    again = await move_folder(str(kits), **request)
    second_go = await move_folder(str(kits), **request, confirm=True, preview_code=preview_code(again))
    release.set()
    reply = await first

    assert by_code == STILL_WORKING
    assert cancel_by_code == STILL_WORKING
    assert cancel_by_folder == STILL_WORKING
    assert second_go == STILL_WORKING
    assert "Moved the folder" in reply
    assert folders._working == {}


@pytest.mark.asyncio
async def test_an_undo_of_a_move_part_way_through_a_step_is_turned_away(kits, tmp_path, two_drives, monkeypatch):
    from types import SimpleNamespace

    from digr.tools.undo import undo_change

    await _start(kits, tmp_path)
    moved = _drive(tmp_path) / "Drum Kits"
    preview = await undo_change()
    # Another chat's undo of the same change, part way through a step.
    monkeypatch.setitem(folders._working, "zzzzz", SimpleNamespace(src=moved, target=kits))

    reply = await undo_change(confirm=True, preview_code=preview_code(preview))

    assert reply == STILL_WORKING
    assert moved.exists() and not kits.exists()
