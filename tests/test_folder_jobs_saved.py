"""Unfinished folder moves are saved next to the history, so a job code still
works after Digr restarts, and a new preview of a move that is part way
through removing its originals points to its job instead of "ask for another
name".

A restart is stood in for by clearing the jobs Digr keeps in memory.
"""

import json

import pytest

from digr.tools import _rename_log, folders
from digr.tools._rename_log import FOLDER_MOVE, folder_jobs_path, saved_folder_jobs
from digr.tools.folders import FolderJob, move_folder
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _carry_on,
    _drive,
    _job_code,
    _snapshot,
    _start,
    _until_removing,
    kits,
    slow_clock,
    two_drives,
)


def _restart():
    folders._jobs.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["copying", "removing"])
async def test_a_job_code_still_works_after_digr_restarts(phase, kits, tmp_path, two_drives, slow_clock):
    before = _snapshot(kits)
    reply = await _start(kits, tmp_path)
    if phase == "removing":
        reply = await _until_removing(reply)
    code = _job_code(reply)
    _restart()

    replies = await _carry_on(await move_folder(job_code=code, confirm=True))

    assert "Moved the folder" in replies[-1]
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before
    assert not kits.exists()


@pytest.mark.asyncio
async def test_a_new_preview_of_a_move_part_way_through_removing_points_to_its_job(
    kits, tmp_path, two_drives, slow_clock
):
    reply = await _until_removing(await _start(kits, tmp_path))
    code = _job_code(reply)
    _restart()

    preview = await move_folder(str(kits), destination=str(_drive(tmp_path)))

    assert f"This move already has its real name at {_drive(tmp_path) / 'Drum Kits'}" in preview
    assert "original(s) are still to be removed" in preview
    assert f'move_folder(job_code="{code}", confirm=true)' in preview
    assert "Ask the user for another name" not in preview
    assert "Moved the folder" in (await _carry_on(await move_folder(job_code=code, confirm=True)))[-1]


@pytest.mark.asyncio
async def test_an_undo_part_way_through_removing_points_to_its_job(kits, tmp_path, two_drives, slow_clock):
    await _carry_on(await _start(kits, tmp_path))
    reply = await _until_removing(await preview_first(undo_change))
    code = _job_code(reply)
    _restart()

    preview = await undo_change()

    assert "This undo already has its real name at" in preview
    assert f'undo_change(job_code="{code}", confirm=true)' in preview


@pytest.mark.asyncio
async def test_a_finished_job_leaves_the_store(kits, tmp_path, two_drives, slow_clock):
    reply = await _start(kits, tmp_path)
    assert saved_folder_jobs()

    await _carry_on(reply)

    assert saved_folder_jobs() == {}


@pytest.mark.asyncio
async def test_a_stopped_job_leaves_the_store(kits, tmp_path, two_drives, slow_clock):
    reply = await _start(kits, tmp_path)
    (kits / "909 Kit" / "snare.wav").write_text("A NEW, LONGER SNARE")

    assert "NOT DONE" in (await _carry_on(reply))[-1]
    assert saved_folder_jobs() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["job code", "folder"])
async def test_a_cancelled_job_leaves_the_store_even_after_a_restart(by, kits, tmp_path, two_drives, slow_clock):
    reply = await _start(kits, tmp_path)
    _restart()
    request = (
        {"job_code": _job_code(reply)}
        if by == "job code"
        else {"folder": str(kits), "destination": str(_drive(tmp_path))}
    )

    preview = await move_folder(**request, cancel=True)
    done = await move_folder(**request, cancel=True, confirm=True, preview_code=preview_code(preview))

    assert "Removed Digr's unfinished copy" in done
    assert saved_folder_jobs() == {}


def _job(code, tmp_path):
    return FolderJob(
        code=code,
        kind=FOLDER_MOVE,
        src=tmp_path / f"{code} src",
        target=tmp_path / f"{code} target",
        entries=(("a.wav", "file", 3, 1_700_000_000_000_000_000), ("link", "shortcut", "a.wav")),
        files=2,
        size=3,
        items=[
            ("a.wav", "file", 3, 1_700_000_000_000_000_000),
            ("link", "shortcut", "a.wav"),
            (".DS_Store", "finder"),
        ],
        done={"a.wav": (3, 1_700_000_000_000_000_000), "link": "a.wav"},
        written=["a.wav", "link"],
        copied_bytes=3,
    )


def test_a_job_reads_back_from_the_store_exactly_as_it_was(tmp_path):
    job = _job("bcdfg", tmp_path)

    again = folders._from_saved(json.loads(json.dumps(folders._saved(job))))

    assert again == job


def test_only_the_newest_jobs_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(folders, "MAX_JOBS", 2)
    folders._jobs.clear()

    for code in ("bbbbb", "ccccc", "ddddd"):
        folders._remember(_job(code, tmp_path))

    assert list(saved_folder_jobs()) == ["ccccc", "ddddd"]
    assert list(folders._jobs) == ["ccccc", "ddddd"]


def test_saving_one_job_never_drops_another_digrs(tmp_path):
    # Claude Desktop's Digr and Claude Code's Digr share the settings folder.
    folders._jobs.clear()
    folder_jobs_path().parent.mkdir(parents=True, exist_ok=True)
    folder_jobs_path().write_text(json.dumps({"other": folders._saved(_job("other", tmp_path))}))

    folders._remember(_job("bcdfg", tmp_path))

    assert set(_rename_log.saved_folder_jobs()) == {"other", "bcdfg"}
