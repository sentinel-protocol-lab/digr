"""move_folder to another drive: before an original is deleted, Digr looks at
the drive, never only at what it remembers copying.

Two drives are faked and the clock made to jump, as in
test_move_folder_drives.py, whose fixtures and helpers are used here.
"""

import json
import os
import shutil

import pytest

from digr.tools import _shared, folders
from digr.tools.folders import MARKER, move_folder
from digr.tools.organize import copy_samples
from tests.conftest import preview_code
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


# ---------------------------------------------------------------------------
# The hidden folder and the copies in it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["deleted", "renamed", "taken over"])
async def test_a_hidden_folder_gone_or_taken_over_between_steps_stops_it(
    what, kits, tmp_path, two_drives, slow_clock
):
    before = _snapshot(kits)
    first = await _start(kits, tmp_path)  # one file copied
    hidden = _hidden(tmp_path)
    if what == "deleted":
        shutil.rmtree(hidden)
    elif what == "renamed":
        hidden.rename(_drive(tmp_path) / "Somewhere else")
    else:
        marker = json.loads((hidden / MARKER).read_text())
        marker["job"] = "another job of the same move"
        (hidden / MARKER).write_text(json.dumps(marker))

    replies = await _carry_on(first)

    assert len(replies) == 2
    assert "was deleted, moved or taken over since the last step" in replies[-1]
    assert "Ask for a new preview" in replies[-1]
    assert _snapshot(kits) == before
    assert not (_drive(tmp_path) / "Drum Kits").exists()
    if what == "taken over":
        assert json.loads((hidden / MARKER).read_text())["job"] == "another job of the same move"
    else:
        assert not hidden.exists()  # never made again


def _take_over(hidden):
    marker = json.loads((hidden / MARKER).read_text())
    marker["job"] = "another job of the same move"
    (hidden / MARKER).write_text(json.dumps(marker))


@pytest.mark.asyncio
async def test_a_job_taken_over_during_a_step_never_writes_over_the_other_jobs_marker(
    kits, tmp_path, two_drives, monkeypatch
):
    before = _snapshot(kits)
    copies = []
    real = folders._copy_whole

    def copy(src, target, **options):
        copies.append(src)
        if len(copies) == 2:
            _take_over(_hidden(tmp_path))
        return real(src, target, **options)

    monkeypatch.setattr(folders, "_copy_whole", copy)

    reply = await _start(kits, tmp_path)

    assert "was deleted, moved or taken over since the last step" in reply
    assert _snapshot(kits) == before
    assert not (_drive(tmp_path) / "Drum Kits").exists()
    assert json.loads((_hidden(tmp_path) / MARKER).read_text())["job"] == "another job of the same move"


@pytest.mark.asyncio
async def test_a_job_taken_over_just_before_naming_is_not_named(kits, tmp_path, two_drives, monkeypatch):
    before = _snapshot(kits)
    real = folders.read_contents

    def read_then_taken_over(folder):
        if os.path.isdir(_hidden(tmp_path)):
            _take_over(_hidden(tmp_path))
        return real(folder)

    monkeypatch.setattr(folders, "read_contents", read_then_taken_over)

    reply = await _start(kits, tmp_path)

    assert "was deleted, moved or taken over since the last step" in reply
    assert _snapshot(kits) == before
    assert not (_drive(tmp_path) / "Drum Kits").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["deleted", "shortened"])
async def test_a_copy_deleted_or_changed_between_steps_stops_it_before_naming(
    what, kits, tmp_path, two_drives, slow_clock, monkeypatch
):
    before = _snapshot(kits)
    first = await _start(kits, tmp_path)  # 808 Kit/kick.wav copied
    copy = _hidden(tmp_path) / "808 Kit" / "kick.wav"
    if what == "deleted":
        copy.unlink()
    else:
        copy.write_text("808")

    replies = await _carry_on(first)

    assert "Digr's unfinished copy is not what it copied" in replies[-1]
    assert str(copy) in replies[-1]
    assert _snapshot(kits) == before
    assert not (_drive(tmp_path) / "Drum Kits").exists()

    # A new preview of the same move copies it again and finishes.
    monkeypatch.setattr(folders, "_clock", lambda: 0.0)
    final = (await _carry_on(await _start(kits, tmp_path)))[-1]
    assert "Moved the folder" in final
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before


@pytest.mark.asyncio
async def test_a_copy_left_from_a_renamed_original_is_removed_before_naming(
    kits, tmp_path, two_drives, slow_clock, monkeypatch
):
    await _start(kits, tmp_path)  # 808 Kit/kick.wav copied, then the step's time is up
    folders._jobs.clear()
    (kits / "808 Kit" / "kick.wav").rename(kits / "808 Kit" / "kick 2.wav")
    before = _snapshot(kits)
    monkeypatch.setattr(folders, "_clock", lambda: 0.0)

    final = (await _carry_on(await _start(kits, tmp_path)))[-1]

    assert "Moved the folder" in final
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before


@pytest.mark.asyncio
async def test_digr_temporary_files_in_its_hidden_folder_are_removed_before_naming(
    kits, tmp_path, two_drives, slow_clock
):
    before = _snapshot(kits)
    first = await _start(kits, tmp_path)
    leftover = _write(_hidden(tmp_path) / "909 Kit" / ".digr-k3j9x2", "HALF")

    final = (await _carry_on(first))[-1]

    assert "Moved the folder" in final
    assert not (_drive(tmp_path) / "Drum Kits" / "909 Kit" / leftover.name).exists()
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before


@pytest.mark.asyncio
async def test_an_original_whose_copy_is_gone_is_kept(kits, tmp_path, two_drives, slow_clock):
    reply = await _until_removing(await _start(kits, tmp_path))
    # Removal goes from the end of the list, so the first file is still there.
    copy = _drive(tmp_path) / "Drum Kits" / "808 Kit" / "kick.wav"
    copy.unlink()

    final = (await _carry_on(reply))[-1]

    kick = kits / "808 Kit" / "kick.wav"
    assert f"{kick}: its copy at {copy} is missing or different, so the original was kept" in final
    assert kick.read_text() == "808 KICK"


@pytest.mark.asyncio
async def test_a_copy_that_cannot_keep_its_date_stops_it_and_says_why(
    kits, tmp_path, two_drives, monkeypatch
):
    kick = kits / "808 Kit" / "kick.wav"
    os.utime(kick, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
    monkeypatch.setattr(_shared.shutil, "copystat", lambda *args, **kwargs: None)
    before = _snapshot(kits)

    reply = await _start(kits, tmp_path)

    assert "the copy of 808 Kit/kick.wav did not keep the file's date on the other drive" in reply
    assert _snapshot(kits) == before
    assert not (_drive(tmp_path) / "Drum Kits").exists()


@pytest.mark.asyncio
async def test_the_marker_is_saved_again_during_a_long_step(kits, tmp_path, two_drives, monkeypatch):
    now = [0.0]

    def clock():
        now[0] += 3  # 3 seconds per look: the marker is due every other file
        return now[0]

    monkeypatch.setattr(folders, "_clock", clock)
    seen = []
    real = folders._copy_whole

    def copy(src, target, **options):
        seen.append(json.loads((_hidden(tmp_path) / MARKER).read_text())["written"])
        return real(src, target, **options)

    monkeypatch.setattr(folders, "_copy_whole", copy)

    reply = await _start(kits, tmp_path)

    assert "Moved the folder" in reply
    assert seen[-1] == ["808 Kit/kick.wav", "808 Kit/notes.txt", "909 Kit/snare.wav"]


# ---------------------------------------------------------------------------
# Finder's own files
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_finder_file_written_in_the_original_during_the_move_lets_its_folders_go(
    kits, tmp_path, two_drives, slow_clock
):
    first = await _start(kits, tmp_path)
    _write(kits / "909 Kit" / ".DS_Store", "FINDER")

    final = (await _carry_on(first))[-1]

    assert "Moved the folder" in final
    assert "Added to the original folder" not in final
    assert not kits.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("digr_copies_one", [True, False])
async def test_a_finder_file_in_the_hidden_folder_does_not_stop_the_move(
    digr_copies_one, kits, tmp_path, two_drives, slow_clock
):
    if digr_copies_one:
        _write(kits / "909 Kit" / ".DS_Store", "FINDER")
    first = await _start(kits, tmp_path)
    _write(_hidden(tmp_path) / "909 Kit" / ".DS_Store", "FINDER, IN THE HIDDEN FOLDER")

    final = (await _carry_on(first))[-1]

    assert "Moved the folder" in final
    assert not kits.exists()
    if digr_copies_one:
        assert (_drive(tmp_path) / "Drum Kits" / "909 Kit" / ".DS_Store").read_text() == "FINDER"


@pytest.mark.asyncio
async def test_cancel_also_removes_finder_files_from_the_hidden_folder(
    kits, tmp_path, two_drives, slow_clock
):
    first = await _start(kits, tmp_path)
    _write(_hidden(tmp_path) / "808 Kit" / ".DS_Store", "FINDER")
    request = {"job_code": _job_code(first), "cancel": True}

    preview = await move_folder(**request)
    reply = await move_folder(**request, confirm=True, preview_code=preview_code(preview))

    assert "Removed Digr's unfinished copy" in reply
    assert not _hidden(tmp_path).exists()


# ---------------------------------------------------------------------------
# Leftovers in a destination
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_leftovers_are_never_called_safe_to_delete(kits, tmp_path):
    _write(tmp_path / "Drive" / ".digr-k3j9x2", "HALF")
    sample = _write(tmp_path / "Loose" / "snare.wav", "SNARE")

    previews = [
        await move_folder(str(kits), destination=str(tmp_path / "Drive")),
        await copy_samples([str(sample)], str(tmp_path / "Drive"), move=True),
    ]

    for preview in previews:
        assert "One may belong to a move that is still going, or be the only copy" in preview
        assert "check before deleting it" in preview
        assert "deleted by hand" not in preview
