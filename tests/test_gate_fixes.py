"""The gate fixes after fix round 2: Linux drives mounted at any depth count
as connected, a folder move is saved the moment it has its real name, and a
range past the end of a list shows as not in it.
"""

import sys
from pathlib import Path

import pytest

from digr.tools import _rename_log, folders
from digr.tools._shared import drive_missing, renamed_drive_hint
from digr.tools.folders import move_folder
from tests.test_history_honest import _platform
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _carry_on,
    _drive,
    _snapshot,
    _start,
    kits,
    two_drives,
)
from tests.test_small_edges import _preview, four_kicks  # noqa: F401 (fixtures)


# ---------------------------------------------------------------------------
# Linux drives mounted at any depth (#1)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Windows splits these Mac and Linux paths differently")
@pytest.mark.parametrize(
    "mounted, present",
    [
        ("/media/Samples", {"/media", "/media/Samples", "/media/Samples/Drums"}),  # no user folder
        ("/mnt", {"/mnt", "/mnt/Drums"}),  # straight at /mnt
    ],
)
def test_a_linux_drive_mounted_above_its_label_folder_counts_as_connected(mounted, present, monkeypatch):
    _platform(monkeypatch, "linux", present=present, mounted={mounted})

    assert drive_missing(Path(mounted, "Drums", "kick.wav")) is False


@pytest.mark.skipif(sys.platform == "win32", reason="Windows splits these Mac and Linux paths differently")
def test_the_hint_on_linux_names_no_drive(monkeypatch):
    _platform(monkeypatch, "linux")

    assert renamed_drive_hint(Path("/media/Samples/Drums/kick.wav")) == (
        "If it now shows under another name, eject it and plug it in again."
    )


# ---------------------------------------------------------------------------
# A move is saved as soon as it has its real name (#2)
# ---------------------------------------------------------------------------


class Crash(Exception):
    """Stands in for Digr being killed at that moment."""


@pytest.mark.asyncio
async def test_a_move_killed_while_removing_finishes_after_a_restart(kits, tmp_path, two_drives, monkeypatch):
    before = _snapshot(kits)
    real = folders._remove_step
    monkeypatch.setattr(folders, "_remove_step", lambda job, start: (_ for _ in ()).throw(Crash()))
    with pytest.raises(Crash):
        await _start(kits, tmp_path)
    (code,) = _rename_log.saved_folder_jobs()
    folders._jobs.clear()  # Digr restarts
    monkeypatch.setattr(folders, "_remove_step", real)

    replies = await _carry_on(await move_folder(job_code=code, confirm=True))

    assert "Moved the folder" in replies[-1]
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before
    assert not kits.exists()


# ---------------------------------------------------------------------------
# A range wholly past the end (#6)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_result_numbers_wholly_past_the_end_are_not_valid(four_kicks):
    preview = await _preview(four_kicks, "6-9", None)

    assert "None of the result numbers are valid" in preview
    assert "Could not parse" not in preview


@pytest.mark.asyncio
async def test_a_leave_out_wholly_past_the_end_is_listed_as_ignored(four_kicks):
    preview = await _preview(four_kicks, "1-4", "6-9")

    assert "\nNot in this list, so ignored (1):\n  - 6\n" in preview
    assert "Left out, as asked" not in preview
