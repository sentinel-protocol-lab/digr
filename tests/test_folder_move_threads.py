"""move_folder: a step stays guarded until its worker thread ends, lookups
never trip over another thread's changes, and the saved jobs win over what
one Digr remembers.

Two drives are faked and the clock made to jump, as in
test_move_folder_drives.py, whose fixtures and helpers are used here.
"""

import asyncio
import shutil
import threading

import pytest

from digr.tools import _rename_log, folders
from digr.tools.folders import STILL_WORKING, move_folder
from tests.conftest import preview_code
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _carry_on,
    _drive,
    _job_code,
    _snapshot,
    _start,
    kits,
    slow_clock,
    two_drives,
)


async def _until(condition, seconds=2.0):
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("waited too long")


# ---------------------------------------------------------------------------
# A cancelled step (#1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_cancelled_step_stays_guarded_until_its_thread_ends(kits, tmp_path, two_drives, slow_clock, monkeypatch):
    before = _snapshot(kits)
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
    await _until(copying.is_set)
    (code,) = folders._working

    # The app gives up waiting; the thread copies on.
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    meanwhile = await move_folder(job_code=code, confirm=True)
    release.set()
    await _until(lambda: code not in folders._working)
    replies = await _carry_on(await move_folder(job_code=code, confirm=True))

    assert meanwhile == STILL_WORKING
    assert "Moved the folder" in replies[-1]
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before


@pytest.mark.asyncio
async def test_a_step_cancelled_before_its_thread_starts_leaves_the_job_free(kits, tmp_path, two_drives, monkeypatch):
    real = asyncio.to_thread
    waiting, gate, ended = threading.Event(), threading.Event(), threading.Event()

    def late_thread(fn, *args):
        def later():
            waiting.set()
            gate.wait(timeout=2)
            try:
                return fn(*args)
            finally:
                ended.set()

        return real(later)

    monkeypatch.setattr(folders.asyncio, "to_thread", late_thread)
    request = {"destination": str(_drive(tmp_path))}
    preview = await move_folder(str(kits), **request)
    first = asyncio.create_task(move_folder(str(kits), **request, confirm=True, preview_code=preview_code(preview)))
    await _until(waiting.is_set)
    (code,) = folders._working

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    free_at_once = folders._working == {}
    gate.set()
    await _until(ended.is_set)
    nothing_copied = not (_drive(tmp_path) / ".Drum Kits.digr-unfinished").exists()
    replies = await _carry_on(await move_folder(job_code=code, confirm=True))

    assert free_at_once
    assert nothing_copied
    assert "Moved the folder" in replies[-1]


# ---------------------------------------------------------------------------
# Another thread changing what a step goes through (#10)
# ---------------------------------------------------------------------------


def test_a_library_added_while_a_step_checks_the_folder_never_crashes_it(kits, tmp_path, monkeypatch):
    libraries = folders.get_libraries()
    real = folders._within

    def within(inner, outer):
        if inner == tmp_path / "Library":
            # add_library in the chat's thread, while the step's thread checks.
            libraries.setdefault("Added meanwhile", tmp_path / "Elsewhere")
        return real(inner, outer)

    monkeypatch.setattr(folders, "_within", within)

    assert folders.refusal(kits, _drive(tmp_path) / "Drum Kits") == ""
    assert "Added meanwhile" in libraries


# ---------------------------------------------------------------------------
# A new job code never takes a saved job's (#12)
# ---------------------------------------------------------------------------


def test_a_new_job_code_is_never_a_saved_jobs(monkeypatch):
    folders._jobs.clear()  # as after a restart
    _rename_log.save_folder_job("bcdfg", {"code": "bcdfg"}, folders.MAX_JOBS)
    letters = iter("bcdfg" + "hjkmn")
    monkeypatch.setattr(folders.secrets, "choice", lambda _letters: next(letters))

    assert folders._new_job_code() == "hjkmn"


# ---------------------------------------------------------------------------
# The saved jobs win over one Digr's memory (#15)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_job_finished_or_cancelled_in_another_chat_says_so(kits, tmp_path, two_drives, slow_clock):
    code = _job_code(await _start(kits, tmp_path))
    # The other Digr cancels it: its hidden folder and its saved job go.
    shutil.rmtree(_drive(tmp_path) / ".Drum Kits.digr-unfinished")
    _rename_log.forget_folder_job(code)

    reply = await move_folder(job_code=code, confirm=True)

    assert reply.startswith(f"ERROR: There is no unfinished move with the job code '{code}'.")
    assert "It may have been finished or cancelled in another chat." in reply
    assert "deleted, moved or taken over" not in reply


@pytest.mark.asyncio
async def test_a_job_newer_than_the_store_carries_on_from_memory(kits, tmp_path, two_drives, slow_clock, monkeypatch):
    before = _snapshot(kits)
    code = _job_code(await _start(kits, tmp_path))
    real = _rename_log.save_folder_job

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    # One step whose new state never reaches the store.
    monkeypatch.setattr(_rename_log, "save_folder_job", full)
    reply = await move_folder(job_code=code, confirm=True)
    monkeypatch.setattr(_rename_log, "save_folder_job", real)
    replies = await _carry_on(reply)

    assert "Moved the folder" in replies[-1]
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before
