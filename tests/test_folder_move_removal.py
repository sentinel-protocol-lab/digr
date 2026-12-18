"""move_folder to another drive, once the copy has its name: an original goes
only when its copy is really somewhere else, the reply says which originals
were kept and why, and the clean-up touches only what was moved.

Two drives are faked and the clock made to jump, as in
test_move_folder_drives.py, whose fixtures and helpers are used here.
"""

import os
from pathlib import Path

import pytest

from digr.tools.folders import move_folder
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


def _shortcut(to, at):
    try:
        os.symlink(to, at)
    except OSError:
        pytest.skip("this system won't make shortcuts")


# ---------------------------------------------------------------------------
# A copy that leads back to the original (#6)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_named_folder_swapped_for_a_shortcut_to_the_original_removes_nothing(
    kits, tmp_path, two_drives, slow_clock
):
    reply = await _until_removing(await _start(kits, tmp_path))
    moved = _drive(tmp_path) / "Drum Kits"
    moved.rename(_drive(tmp_path) / "Aside")
    _shortcut(kits, moved)
    before = _snapshot(kits)

    reply = await move_folder(job_code=_job_code(reply), confirm=True)

    assert f"the folder at {moved} is now a shortcut" in reply
    assert "Nothing more was removed" in reply
    assert _job_code(reply)  # kept, to finish once it is cleared
    assert _snapshot(kits) == before


@pytest.mark.asyncio
async def test_a_folder_in_the_copy_swapped_for_a_shortcut_keeps_those_originals(
    kits, tmp_path, two_drives, slow_clock
):
    reply = await _until_removing(await _start(kits, tmp_path))
    copied = _drive(tmp_path) / "Drum Kits" / "808 Kit"
    copied.rename(_drive(tmp_path) / "Drum Kits" / "808 Aside")
    _shortcut(kits / "808 Kit", copied)

    final = (await _carry_on(reply))[-1]

    kick = kits / "808 Kit" / "kick.wav"
    assert f"{kick}: its copy at {copied / 'kick.wav'} is the original itself, so it was kept" in final
    assert "except 2 file(s) kept in the original" in final
    assert kick.read_text() == "808 KICK"
    assert (kits / "808 Kit" / "notes.txt").read_text() == "NOTES"


# ---------------------------------------------------------------------------
# What the last reply says about kept originals (#4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_original_with_no_copy_is_listed_as_kept_not_in_both_places(kits, tmp_path, two_drives, slow_clock):
    reply = await _until_removing(await _start(kits, tmp_path))
    copy = _drive(tmp_path) / "Drum Kits" / "808 Kit" / "kick.wav"
    copy.unlink()

    final = (await _carry_on(reply))[-1]

    kick = kits / "808 Kit" / "kick.wav"
    assert final.startswith(f"Moved the folder, except 1 file(s) kept in the original: {kits}\n")
    kept = final.index("Kept in the original folder: their copy on the other drive is missing")
    assert final.index(f"{kick}: its copy at {copy} is missing or different") > kept
    assert "Now in both places" not in final
    assert kick.read_text() == "808 KICK"


# ---------------------------------------------------------------------------
# The clean-up at the end (#16, #17)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_folder_that_keeps_a_file_keeps_its_finder_file(kits, tmp_path, two_drives, slow_clock):
    reply = await _until_removing(await _start(kits, tmp_path))
    (kits / "808 Kit" / "kick.wav").write_text("808 KICK, EDITED AFTER IT WAS COPIED")
    finder = _write(kits / "808 Kit" / ".DS_Store", "FINDER, WRITTEN DURING THE MOVE")

    final = (await _carry_on(reply))[-1]

    assert "Now in both places" in final
    assert finder.read_text() == "FINDER, WRITTEN DURING THE MOVE"
    assert not (kits / "909 Kit").exists()


@pytest.mark.asyncio
async def test_the_clean_up_never_walks_into_a_drive_mounted_inside(kits, tmp_path, two_drives, slow_clock, monkeypatch):
    reply = await _until_removing(await _start(kits, tmp_path))
    mounted = kits / "Mounted"
    finder = _write(mounted / ".DS_Store", "ANOTHER DRIVE'S")
    (mounted / "empty").mkdir()
    real = os.path.ismount
    monkeypatch.setattr(os.path, "ismount", lambda path: Path(path) == mounted or real(path))

    final = (await _carry_on(reply))[-1]

    assert "Moved the folder" in final
    assert finder.read_text() == "ANOTHER DRIVE'S"
    assert (mounted / "empty").is_dir()
    assert str(mounted) in final
