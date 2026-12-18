"""One writer at a time for the undo history and the store of unfinished
folder moves.

Claude Desktop's Digr and Claude Code's Digr share the settings folder. Each
change to the history is a read, a change and a write; two at once would
lose one of the changes. A lock file next to the history makes them take turns.
"""

import os
import threading
import time

import pytest

from digr.tools import _rename_log
from digr.tools._rename_log import (
    FILE_RENAME,
    HistoryError,
    begin_change,
    finish_change,
    forget_folder_job,
    read_batches,
    save_folder_job,
    saved_folder_jobs,
)
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _carry_on,
    _job_code,
    _start,
    kits,
    slow_clock,
    two_drives,
)

try:
    import fcntl
except ImportError:
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None


def _lock_path():
    return _rename_log.history_path().parent / "rename_history.lock"


def _take(fd):
    """Take the lock the way another Digr would. True when it was free."""
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


@pytest.fixture
def another_digr_writing(monkeypatch):
    """Another Digr holds the lock for the whole test. The wait is cut short."""
    monkeypatch.setattr(_rename_log, "LOCK_SECONDS", 0.2)
    _lock_path().parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(_lock_path(), os.O_RDWR | os.O_CREAT)
    assert _take(fd)
    yield
    os.close(fd)


def test_a_change_is_refused_while_another_digr_writes(another_digr_writing):
    started = time.monotonic()

    with pytest.raises(HistoryError, match=r"the undo history is busy \(another Digr is writing it\)"):
        begin_change(FILE_RENAME, [("/a/one.wav", "/a/p_one.wav")])

    assert time.monotonic() - started < 2
    assert read_batches() == []


def test_finishing_a_change_says_it_was_not_saved_while_another_digr_writes(monkeypatch):
    change_id = begin_change(FILE_RENAME, [("/a/one.wav", "/a/p_one.wav")])
    monkeypatch.setattr(_rename_log, "LOCK_SECONDS", 0.2)
    fd = os.open(_lock_path(), os.O_RDWR | os.O_CREAT)
    try:
        assert _take(fd)
        saved = finish_change(change_id, [])
    finally:
        os.close(fd)

    assert saved is False
    assert len(read_batches()) == 1


def test_the_job_store_waits_its_turn_too(another_digr_writing):
    with pytest.raises(HistoryError, match="busy"):
        save_folder_job("bcdfg", {"code": "bcdfg"}, 20)
    with pytest.raises(HistoryError, match="busy"):
        forget_folder_job("bcdfg")
    assert saved_folder_jobs() == {}


def test_the_lock_is_free_again_after_each_write():
    begin_change(FILE_RENAME, [("/a/one.wav", "/a/p_one.wav")])
    save_folder_job("bcdfg", {"code": "bcdfg"}, 20)

    fd = os.open(_lock_path(), os.O_RDWR | os.O_CREAT)
    try:
        assert _take(fd)
    finally:
        os.close(fd)


def _slow_reads(monkeypatch, name):
    """Each read of the history or the store waits a moment, so two writers
    started together would both read before either writes."""
    real = getattr(_rename_log, name)

    def slow():
        found = real()
        time.sleep(0.15)
        return found

    monkeypatch.setattr(_rename_log, name, slow)


def _together(*calls):
    threads = [threading.Thread(target=call) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def test_two_digrs_recording_changes_at_once_lose_neither(monkeypatch):
    _slow_reads(monkeypatch, "_load")

    _together(
        lambda: begin_change(FILE_RENAME, [("/a/one.wav", "/a/p_one.wav")]),
        lambda: begin_change(FILE_RENAME, [("/a/two.wav", "/a/p_two.wav")]),
    )

    assert sorted(b["renames"][0]["from"] for b in read_batches()) == ["/a/one.wav", "/a/two.wav"]


def test_two_digrs_finishing_changes_at_once_lose_neither(monkeypatch):
    one = begin_change(FILE_RENAME, [("/a/one.wav", "/a/p_one.wav")])
    two = begin_change(FILE_RENAME, [("/a/two.wav", "/a/p_two.wav")])
    _slow_reads(monkeypatch, "_load")

    _together(lambda: finish_change(one, []), lambda: finish_change(two, []))

    assert read_batches() == []


def test_two_digrs_saving_jobs_at_once_lose_neither(monkeypatch):
    _slow_reads(monkeypatch, "saved_folder_jobs")

    _together(
        lambda: save_folder_job("bcdfg", {"code": "bcdfg"}, 20),
        lambda: save_folder_job("hjkmn", {"code": "hjkmn"}, 20),
    )

    assert sorted(saved_folder_jobs()) == ["bcdfg", "hjkmn"]


def test_two_digrs_forgetting_jobs_at_once_lose_neither(monkeypatch):
    save_folder_job("bcdfg", {"code": "bcdfg"}, 20)
    save_folder_job("hjkmn", {"code": "hjkmn"}, 20)
    _slow_reads(monkeypatch, "saved_folder_jobs")

    _together(lambda: forget_folder_job("bcdfg"), lambda: forget_folder_job("hjkmn"))

    assert saved_folder_jobs() == {}


# ---------------------------------------------------------------------------
# A folder move goes on when its job can't be saved for now
# ---------------------------------------------------------------------------


def _busy(*args):
    raise HistoryError("the undo history is busy (another Digr is writing it)")


@pytest.mark.asyncio
async def test_a_folder_move_goes_on_when_its_job_cannot_be_saved(kits, tmp_path, two_drives, slow_clock, monkeypatch):
    monkeypatch.setattr(_rename_log, "save_folder_job", _busy)

    first = await _start(kits, tmp_path)
    replies = await _carry_on(first)

    assert _job_code(first)
    assert "Moved the folder" in replies[-1]


@pytest.mark.asyncio
async def test_a_folder_move_finishes_when_its_job_cannot_be_forgotten(kits, tmp_path, two_drives, monkeypatch):
    monkeypatch.setattr(_rename_log, "forget_folder_job", _busy)

    reply = await _start(kits, tmp_path)

    assert "Moved the folder" in reply
