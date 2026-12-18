"""move_folder to another drive: copied in steps into a hidden folder, named
only when complete, and the originals removed only after that.

Two drives are faked: renaming between two folders fails as it does between
drives, and the drive check says "another drive". The time limit is tested by
making the clock jump, so no test waits.
"""

import errno
import os

import pytest

from digr.tools import _rename_log, _shared, folders
from digr.tools._rename_log import FOLDER_MOVE, read_batches
from digr.tools._shared import set_libraries
from digr.tools.folders import MARKER, move_folder
from tests.conftest import preview_code, preview_first


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _snapshot(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in folder.rglob("*")
        if p.is_file() and not p.is_symlink() and p.name != MARKER
    }


def _job_code(text):
    import re

    codes = re.findall(r"^Job code: (\w+)$", text, re.MULTILINE)
    return codes[0] if codes else ""


@pytest.fixture
def kits(tmp_path):
    folder = tmp_path / "Samples" / "Drum Kits"
    _write(folder / "808 Kit" / "kick.wav", "808 KICK")
    _write(folder / "808 Kit" / "notes.txt", "NOTES")
    _write(folder / "909 Kit" / "snare.wav", "909 SNARE")
    _write(folder / "readme.pdf", "README")
    set_libraries({"Library": tmp_path / "Library"})
    (tmp_path / "Library").mkdir()
    folders._jobs.clear()
    return folder


@pytest.fixture
def two_drives(monkeypatch):
    real = os.rename

    def rename(old, new, **options):
        if os.path.dirname(os.fspath(old)) != os.path.dirname(os.fspath(new)):
            raise OSError(errno.EXDEV, "another drive")
        return real(old, new, **options)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(folders, "same_drive", lambda one, two: False)


@pytest.fixture
def slow_clock(monkeypatch):
    """Each look at the clock is 30 seconds later: one file per step."""
    now = [0.0]

    def clock():
        now[0] += 30
        return now[0]

    monkeypatch.setattr(folders, "_clock", clock)


def _drive(tmp_path):
    return tmp_path / "Drive"


async def _start(kits, tmp_path, **choices):
    request = {"destination": str(_drive(tmp_path)), **choices}
    preview = await move_folder(str(kits), **request)
    return await move_folder(str(kits), **request, confirm=True, preview_code=preview_code(preview))


async def _carry_on(reply, limit=30):
    """Say carry on until the move finishes. Returns every reply in order."""
    replies = [reply]
    while _job_code(replies[-1]) and len(replies) < limit:
        replies.append(await move_folder(job_code=_job_code(replies[-1]), confirm=True))
    return replies


async def _until_removing(reply, limit=30):
    """Say carry on until every file has arrived and removing has begun."""
    for _ in range(limit):
        if "originals so far" in reply:
            return reply
        assert _job_code(reply), f"removing never stopped for time: {reply}"
        reply = await move_folder(job_code=_job_code(reply), confirm=True)
    raise AssertionError("still not removing")


# ---------------------------------------------------------------------------
# The whole move
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_small_folder_moves_to_another_drive_in_one_reply(kits, tmp_path, two_drives):
    before = _snapshot(kits)

    reply = await _start(kits, tmp_path)

    assert "Moved the folder" in reply and "4 file(s) copied" in reply
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before
    assert not kits.exists()  # every original removed, then the empty folders
    assert not (_drive(tmp_path) / ".Drum Kits.digr-unfinished").exists()
    assert not (_drive(tmp_path) / "Drum Kits" / MARKER).exists()
    (change,) = read_batches()
    assert change["kind"] == FOLDER_MOVE


@pytest.mark.asyncio
async def test_each_copied_file_is_forced_to_disk(kits, tmp_path, two_drives, monkeypatch):
    forced = []
    monkeypatch.setattr(_shared, "force_to_disk", lambda path: forced.append(path))

    await _start(kits, tmp_path)

    assert len(forced) == 4


@pytest.mark.asyncio
async def test_a_shortcut_inside_moves_as_a_shortcut(kits, tmp_path, two_drives):
    link = kits / "latest"
    try:
        link.symlink_to("808 Kit/kick.wav")
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")

    await _start(kits, tmp_path)

    moved = _drive(tmp_path) / "Drum Kits" / "latest"
    assert moved.is_symlink() and os.readlink(moved) == "808 Kit/kick.wav"


@pytest.mark.asyncio
async def test_finder_files_move_and_are_removed_even_if_rewritten(kits, tmp_path, two_drives, monkeypatch):
    _write(kits / ".DS_Store", "FINDER")
    _write(kits / "808 Kit" / ".DS_Store", "FINDER")
    real = folders._name_it

    def name_then_finder_writes(job):
        (kits / ".DS_Store").write_text("FINDER, REWRITTEN")
        return real(job)

    monkeypatch.setattr(folders, "_name_it", name_then_finder_writes)
    reply = await _start(kits, tmp_path)

    assert "Now in both places" not in reply
    assert not kits.exists()
    assert (_drive(tmp_path) / "Drum Kits" / "808 Kit" / ".DS_Store").exists()


# ---------------------------------------------------------------------------
# The preview
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("on_mac", [True, False])
async def test_the_preview_says_another_drive_free_space_and_steps(on_mac, kits, tmp_path, two_drives, monkeypatch):
    monkeypatch.setattr(_shared, "ON_MAC", on_mac)

    preview = await move_folder(str(kits), destination=str(_drive(tmp_path)))

    assert "Another drive:" in preview and "free there" in preview
    assert ".Drum Kits.digr-unfinished" in preview
    assert "originals are removed only after that" in preview
    assert ("Finder tags and comments won't come along" in preview) == on_mac
    assert "Same drive" not in preview


@pytest.mark.asyncio
async def test_too_little_free_space_stops_it(kits, tmp_path, two_drives, monkeypatch):
    class Usage:
        free = 3

    monkeypatch.setattr(folders.shutil, "disk_usage", lambda path: Usage)

    preview = await move_folder(str(kits), destination=str(_drive(tmp_path)))

    assert "isn't enough free space" in preview
    assert preview_code(preview) == ""
    assert not _drive(tmp_path).exists()


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_step_stops_on_time_and_carrying_on_finishes(kits, tmp_path, two_drives, slow_clock):
    before = _snapshot(kits)

    replies = await _carry_on(await _start(kits, tmp_path))

    first = replies[0]
    assert first.startswith("Copied 1 of 4 files (")
    assert "Nothing has been removed from the original." in first
    assert _job_code(first)
    assert "Moved the folder" in replies[-1]
    assert _snapshot(_drive(tmp_path) / "Drum Kits") == before
    assert not kits.exists()


@pytest.mark.asyncio
async def test_nothing_is_named_removed_or_recorded_until_every_file_has_arrived(kits, tmp_path, two_drives, slow_clock):
    before = _snapshot(kits)
    reply = await _start(kits, tmp_path)

    for _ in range(30):
        if not reply.startswith("Copied"):
            break
        assert _snapshot(kits) == before
        assert not (_drive(tmp_path) / "Drum Kits").exists()
        assert (_drive(tmp_path) / ".Drum Kits.digr-unfinished" / MARKER).exists()
        assert read_batches() == []
        reply = await move_folder(job_code=_job_code(reply), confirm=True)


@pytest.mark.asyncio
async def test_removing_the_originals_also_stops_on_time(kits, tmp_path, two_drives, slow_clock):
    replies = await _carry_on(await _start(kits, tmp_path))

    removing = [r for r in replies if "originals so far" in r]
    assert removing, "removal never stopped for time"
    assert f"Every file has arrived and the folder has its real name: {_drive(tmp_path) / 'Drum Kits'}" in removing[0]


@pytest.mark.asyncio
async def test_a_job_code_alone_without_confirm_only_reports(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)

    again = await move_folder(job_code=_job_code(first))

    assert again.startswith("Copied 1 of 4 files")


@pytest.mark.asyncio
async def test_an_unknown_job_code_says_how_to_pick_up(kits):
    reply = await move_folder(job_code="qqqqq", confirm=True)

    assert "no unfinished move with the job code 'qqqqq'" in reply
    assert "Ask for a new preview of the same move" in reply


@pytest.mark.asyncio
async def test_a_file_changed_between_steps_stops_it_and_removes_nothing(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    (kits / "909 Kit" / "snare.wav").write_text("A NEW, LONGER SNARE")

    replies = await _carry_on(first)

    assert "NOT DONE: 909 Kit/snare.wav changed after the preview" in replies[-1]
    assert (kits / "808 Kit" / "kick.wav").exists()
    assert not (_drive(tmp_path) / "Drum Kits").exists()
    assert (_drive(tmp_path) / ".Drum Kits.digr-unfinished").exists()


@pytest.mark.asyncio
async def test_a_file_added_to_the_original_while_copying_stops_it_before_naming(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    _write(kits / "909 Kit" / "hat.wav", "HAT")

    replies = await _carry_on(first)

    assert "something inside the original changed during the move" in replies[-1]
    assert not (_drive(tmp_path) / "Drum Kits").exists()
    assert (kits / "808 Kit" / "kick.wav").exists()


@pytest.mark.asyncio
async def test_a_file_added_while_removing_is_left_and_listed(kits, tmp_path, two_drives, slow_clock):
    reply = await _start(kits, tmp_path)
    reply = await _until_removing(reply)
    added = _write(kits / "808 Kit" / "late.wav", "LATE")

    final = (await _carry_on(reply))[-1]

    assert "Added to the original folder during the move, so left there" in final
    assert str(added) in final
    assert added.read_text() == "LATE"


@pytest.mark.asyncio
async def test_an_original_changed_after_copying_is_kept_in_both_places(kits, tmp_path, two_drives, slow_clock):
    reply = await _start(kits, tmp_path)
    reply = await _until_removing(reply)
    # Removal goes from the end of the list, so the first file is still there.
    kick = kits / "808 Kit" / "kick.wav"
    kick.write_text("808 KICK, EDITED AFTER IT WAS COPIED")

    final = (await _carry_on(reply))[-1]

    assert "Now in both places" in final
    assert f"{kick}: it changed after it was copied" in final
    assert kick.read_text() == "808 KICK, EDITED AFTER IT WAS COPIED"
    assert (_drive(tmp_path) / "Drum Kits" / "808 Kit" / "kick.wav").read_text() == "808 KICK"


@pytest.mark.asyncio
async def test_nothing_is_named_or_removed_when_the_history_cannot_be_saved(kits, tmp_path, two_drives, monkeypatch):
    def refuse(items):
        raise PermissionError("read-only")

    monkeypatch.setattr(_rename_log, "_write_batches", refuse)
    before = _snapshot(kits)

    reply = await _start(kits, tmp_path)

    assert reply.startswith("NOT DONE:") and "could not be undone" in reply
    assert _snapshot(kits) == before
    assert not (_drive(tmp_path) / "Drum Kits").exists()


@pytest.mark.asyncio
async def test_a_name_taken_during_the_copy_stops_it(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    (_drive(tmp_path) / "Drum Kits").mkdir()

    replies = await _carry_on(first)

    assert "already taken" in replies[-1]
    assert (kits / "808 Kit" / "kick.wav").exists()
    assert list((_drive(tmp_path) / "Drum Kits").iterdir()) == []


# ---------------------------------------------------------------------------
# After a restart
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_after_a_restart_a_new_preview_reuses_what_was_copied(kits, tmp_path, two_drives, slow_clock, monkeypatch):
    reply = await _start(kits, tmp_path)
    reply = await move_folder(job_code=_job_code(reply), confirm=True)  # two copied now
    folders._jobs.clear()  # Digr restarted: job codes forgotten
    copies = []
    real = folders._copy_whole
    monkeypatch.setattr(folders, "_copy_whole", lambda s, t, force=False: (copies.append(s), real(s, t, force=force)))
    monkeypatch.setattr(folders, "_clock", lambda: 0.0)  # no time limit now

    preview = await move_folder(str(kits), destination=str(_drive(tmp_path)))
    final = await move_folder(
        str(kits), destination=str(_drive(tmp_path)), confirm=True, preview_code=preview_code(preview)
    )

    assert "2 file(s) copied by an earlier run still match and will be reused" in preview
    assert "Moved the folder" in final
    assert len(copies) == 2
    assert not kits.exists()


@pytest.mark.asyncio
async def test_a_reused_copy_that_no_longer_matches_is_copied_again(kits, tmp_path, two_drives, slow_clock, monkeypatch):
    reply = await _start(kits, tmp_path)  # 808 Kit/kick.wav copied
    folders._jobs.clear()
    kick = kits / "808 Kit" / "kick.wav"
    kick.write_text("808 KICK, A NEW VERSION")
    monkeypatch.setattr(folders, "_clock", lambda: 0.0)

    final = (await _carry_on(await _start(kits, tmp_path)))[-1]

    assert "Moved the folder" in final, reply
    assert (_drive(tmp_path) / "Drum Kits" / "808 Kit" / "kick.wav").read_text() == "808 KICK, A NEW VERSION"


@pytest.mark.asyncio
async def test_a_hidden_folder_that_is_not_this_moves_copy_is_never_touched(kits, tmp_path, two_drives):
    hidden = _write(_drive(tmp_path) / ".Drum Kits.digr-unfinished" / "someone.wav", "THEIRS").parent

    preview = await move_folder(str(kits), destination=str(_drive(tmp_path)))

    assert "is in the way, and it is not an unfinished copy of this move" in preview
    assert preview_code(preview) == ""
    assert _snapshot(hidden) == {"someone.wav": "THEIRS"}


@pytest.mark.asyncio
async def test_a_file_digr_did_not_write_in_its_hidden_folder_stops_it(kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    stranger = _write(_drive(tmp_path) / ".Drum Kits.digr-unfinished" / "808 Kit" / "notes.txt", "NOT DIGR'S")

    replies = await _carry_on(first)

    assert "and Digr did not put it there" in replies[-1]
    assert stranger.read_text() == "NOT DIGR'S"
    assert (kits / "808 Kit" / "notes.txt").exists()


# ---------------------------------------------------------------------------
# Cancelling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["job code", "folder"])
async def test_cancel_previews_then_removes_only_what_digr_wrote(by, kits, tmp_path, two_drives, slow_clock):
    first = await _start(kits, tmp_path)
    hidden = _drive(tmp_path) / ".Drum Kits.digr-unfinished"
    theirs = _write(hidden / "theirs.txt", "THEIRS")
    before = _snapshot(kits)
    request = (
        {"job_code": _job_code(first)}
        if by == "job code"
        else {"folder": str(kits), "destination": str(_drive(tmp_path))}
    )

    preview = await move_folder(**request, cancel=True)
    refused = await move_folder(**request, cancel=True, confirm=True, preview_code="zzzzz")
    assert (hidden / "808 Kit" / "kick.wav").exists()
    reply = await move_folder(**request, cancel=True, confirm=True, preview_code=preview_code(preview))

    assert "PREVIEW -- CANCEL" in preview and "1 file(s) it wrote there" in preview
    assert "PREVIEW -- CANCEL" in refused
    assert "Removed Digr's unfinished copy" in reply
    assert str(theirs) in reply and theirs.read_text() == "THEIRS"
    assert not (hidden / "808 Kit").exists()
    assert _snapshot(kits) == before


@pytest.mark.asyncio
async def test_cancel_is_refused_once_the_folder_has_its_real_name(kits, tmp_path, two_drives, slow_clock):
    reply = await _start(kits, tmp_path)
    reply = await _until_removing(reply)

    cancel = await move_folder(job_code=_job_code(reply), cancel=True)

    assert "there is no unfinished copy to remove" in cancel
    assert (_drive(tmp_path) / "Drum Kits" / "808 Kit" / "kick.wav").exists()


@pytest.mark.asyncio
async def test_cancel_with_no_unfinished_copy_says_so(kits, tmp_path, two_drives):
    reply = await move_folder(str(kits), destination=str(_drive(tmp_path)), cancel=True)

    assert "there is no unfinished copy of this move" in reply
