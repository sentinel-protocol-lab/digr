"""Single-file moves: when they copy, what they leave behind, and what the
preview points out first.

Everything here is made up, in temporary folders. Another drive is faked by
making a rename between two folders fail the way it does between drives.
"""

import errno
import os
import shutil
import sys
from pathlib import Path

import pytest

from digr.tools import _shared, organize
from digr.tools._shared import copy_or_move, set_libraries
from digr.tools.organize import collect_search_results, copy_samples, rename_with_metadata
from digr.tools.search import search_samples
from tests.conftest import preview_code, preview_first, search_code


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _snapshot(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in folder.rglob("*")
        if p.is_file() and not p.is_symlink()
    }


def _shortcut(link, target):
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")


@pytest.fixture
def library(tmp_path):
    folder = tmp_path / "library"
    _write(folder / "snare.wav", "SNARE")
    set_libraries({"Test Library": folder})
    return folder


@pytest.fixture
def two_drives(monkeypatch):
    real = os.rename

    def rename(old, new, **options):
        if os.path.dirname(old) != os.path.dirname(new):
            raise OSError(errno.EXDEV, "another drive")
        return real(old, new, **options)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr("digr.tools._shared._no_replace_call", False)  # so the stand-in above is used


# ---------------------------------------------------------------------------
# Item 55: copying and deleting only for another drive
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="macOS file locks")
def test_a_locked_file_on_the_same_drive_stays_put(library, tmp_path):
    source = library / "snare.wav"
    os.chflags(source, 2)  # what Finder's Locked box sets
    try:
        with pytest.raises(OSError, match="stayed where it was"):
            copy_or_move(source, tmp_path / "dest", move=True)
        assert source.read_text() == "SNARE"
        assert list((tmp_path / "dest").iterdir()) == []
    finally:
        # Anything copied keeps the lock, and pytest could not clear it away.
        for path in (source, *(tmp_path / "dest").glob("*")):
            os.chflags(path, 0)


@pytest.mark.skipif(os.name == "nt", reason="folder permissions work differently on Windows")
@pytest.mark.asyncio
async def test_a_file_in_a_read_only_folder_stays_put(library, tmp_path):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("the administrator can change any folder")
    library.chmod(0o555)
    try:
        reply = await preview_first(
            copy_samples, [str(library / "snare.wav")], str(tmp_path / "dest"), move=True
        )
    finally:
        library.chmod(0o755)

    assert "Moved 0/1" in reply
    assert "stayed where it was" in reply
    assert "both places" not in reply
    assert not (tmp_path / "dest" / "snare.wav").exists()


def test_a_move_on_the_same_drive_never_copies(library, tmp_path, monkeypatch):
    """Item 61: a plain rename, so nothing can be left in both places."""

    def refuse(*args, **kwargs):
        raise AssertionError("copied")

    monkeypatch.setattr(shutil, "copyfile", refuse)
    landed = copy_or_move(library / "snare.wav", tmp_path / "dest", move=True)

    assert landed.read_text() == "SNARE"
    assert not (library / "snare.wav").exists()


# ---------------------------------------------------------------------------
# Items 56 and 62: the temporary copy
# ---------------------------------------------------------------------------


def test_a_long_accented_name_can_be_copied(library, tmp_path):
    """Item 61. The temporary name no longer grows with the real one.

    As long as the disk allows: 255 characters on a Mac, 255 bytes on Linux.
    """
    for count in (240, 125):
        name = "é" * count + ".wav"
        try:
            _write(library / name, "LONG")
            break
        except OSError:
            continue

    copy_or_move(library / name, tmp_path / "dest")

    assert (tmp_path / "dest" / name).read_text() == "LONG"


@pytest.mark.asyncio
async def test_a_path_too_long_for_windows_is_pointed_out(library, tmp_path, monkeypatch):
    monkeypatch.setattr(_shared, "ON_WINDOWS", True)
    deep = tmp_path / ("d" * 120) / ("e" * 120)

    preview = await copy_samples([str(library / "snare.wav")], str(deep))

    assert "these paths would be 260 characters or longer" in preview
    assert str(deep / "snare.wav") in preview


@pytest.mark.asyncio
async def test_a_short_path_on_windows_is_not_pointed_out(library, tmp_path, monkeypatch):
    monkeypatch.setattr(_shared, "ON_WINDOWS", True)

    preview = await copy_samples([str(library / "snare.wav")], str(tmp_path / "dest"))

    assert "260 characters" not in preview


def test_each_copy_is_on_the_drive_before_the_original_goes(
    library, tmp_path, two_drives, monkeypatch
):
    happened = []
    real_force, real_unlink = _shared.force_to_disk, os.unlink

    def force(path):
        happened.append("forced")
        real_force(path)

    def unlink(path, **options):
        happened.append(f"deleted {Path(path).name}")
        real_unlink(path, **options)

    monkeypatch.setattr(_shared, "force_to_disk", force)
    monkeypatch.setattr(os, "unlink", unlink)
    copy_or_move(library / "snare.wav", tmp_path / "dest", move=True)

    assert happened == ["forced", "deleted snare.wav"]


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_a_leftover_temporary_file_is_pointed_out_and_kept(
    move, library, tmp_path
):
    leftover = _write(tmp_path / "dest" / ".digr-k3j9x2", "HALF")
    request = [str(library / "snare.wav")], str(tmp_path / "dest")

    preview = await copy_samples(*request, move=move)
    await preview_first(copy_samples, *request, move=move)

    assert "Unfinished copies found in the destination" in preview
    assert str(leftover) in preview
    assert leftover.read_text() == "HALF"


# ---------------------------------------------------------------------------
# Item 61: what a failed copy leaves and says
# ---------------------------------------------------------------------------


def test_a_date_that_cannot_be_copied_is_no_failure(library, tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError("dates not allowed")

    monkeypatch.setattr(shutil, "copystat", refuse)
    landed = copy_or_move(library / "snare.wav", tmp_path / "dest")

    assert landed.read_text() == "SNARE"


def test_a_failed_clean_up_does_not_hide_why_the_copy_stopped(
    library, tmp_path, monkeypatch
):
    def full(src, dest, **options):
        raise OSError(errno.ENOSPC, "No space left on device")

    def refuse(path, **options):
        raise PermissionError("in use")

    monkeypatch.setattr(shutil, "copyfile", full)
    monkeypatch.setattr(os, "unlink", refuse)
    with pytest.raises(OSError, match="No space left on device"):
        copy_or_move(library / "snare.wav", tmp_path / "dest")


def test_the_unfinished_copy_is_removed_when_digr_is_stopped(library, tmp_path, monkeypatch):
    def stopped(src, dest, **options):
        Path(dest).write_text("HA")
        raise KeyboardInterrupt

    monkeypatch.setattr(shutil, "copyfile", stopped)
    with pytest.raises(KeyboardInterrupt):
        copy_or_move(library / "snare.wav", tmp_path / "dest")

    assert list((tmp_path / "dest").iterdir()) == []


def test_a_broken_shortcut_that_appears_during_a_copy_is_not_written_through(
    library, tmp_path, monkeypatch
):
    target = tmp_path / "dest" / "snare.wav"
    real = shutil.copyfile

    def slow(src, dest, **options):
        real(src, dest, **options)
        _shortcut(target, tmp_path / "nowhere.wav")

    monkeypatch.setattr(shutil, "copyfile", slow)
    with pytest.raises(FileExistsError, match="appeared in that folder during the copy"):
        copy_or_move(library / "snare.wav", tmp_path / "dest")

    assert target.is_symlink()
    assert not (tmp_path / "nowhere.wav").exists()


@pytest.mark.asyncio
async def test_a_broken_shortcut_on_the_new_name_stops_a_rename_at_the_last_moment(
    library, tmp_path, monkeypatch
):
    snare = library / "snare.wav"
    preview = await rename_with_metadata(str(snare), prefix="p")
    _shortcut(library / "p_snare.wav", tmp_path / "nowhere.wav")
    real = os.path.lexists
    asked = []

    def lexists_once_blind(path):
        if Path(path).name == "p_snare.wav" and not asked:
            asked.append(path)
            return False
        return real(path)

    monkeypatch.setattr(os.path, "lexists", lexists_once_blind)
    reply = await rename_with_metadata(
        str(snare), prefix="p", confirm=True, preview_code=preview_code(preview)
    )

    assert "p_snare.wav already exists" in reply
    assert (library / "p_snare.wav").is_symlink()
    assert snare.read_text() == "SNARE"


# ---------------------------------------------------------------------------
# Items 59 and 66: shortcuts
# ---------------------------------------------------------------------------


def test_a_copy_through_a_shortcut_notices_its_file_being_saved_again(
    library, tmp_path, monkeypatch
):
    link = library / "link.wav"
    _shortcut(link, library / "snare.wav")
    real = shutil.copyfile

    def slow(src, dest, **options):
        real(src, dest, **options)
        (library / "snare.wav").write_text("SAVED AGAIN, LONGER")

    monkeypatch.setattr(shutil, "copyfile", slow)
    with pytest.raises(OSError, match="changed while it was being copied"):
        copy_or_move(link, tmp_path / "dest")

    assert list((tmp_path / "dest").iterdir()) == []


@pytest.mark.asyncio
async def test_a_shortcut_to_a_relative_place_is_warned_about(library, tmp_path):
    link = library / "link.wav"
    _shortcut(link, "snare.wav")

    preview = await copy_samples([str(link)], str(tmp_path / "dest"), move=True)

    assert "point to a place relative to their own folder" in preview
    assert str(link) in preview


@pytest.mark.asyncio
async def test_a_shortcut_to_a_full_path_is_not_warned_about(library, tmp_path):
    link = library / "link.wav"
    _shortcut(link, library / "snare.wav")

    preview = await copy_samples([str(link)], str(tmp_path / "dest"), move=True)

    assert "relative to their own folder" not in preview


def test_a_shortcut_moved_to_another_drive_that_cannot_be_deleted_is_in_both_places(
    library, tmp_path, two_drives, monkeypatch
):
    link = library / "link.wav"
    _shortcut(link, library / "snare.wav")

    def refuse(path, **options):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "unlink", refuse)
    with pytest.raises(OSError, match="now in both places"):
        copy_or_move(link, tmp_path / "dest", move=True)

    assert link.is_symlink()
    assert (tmp_path / "dest" / "link.wav").is_symlink()


# ---------------------------------------------------------------------------
# Item 54 and the projects line: said before the go-ahead
# ---------------------------------------------------------------------------


FINDER = "Finder tags and comments won't come along"


@pytest.mark.asyncio
async def test_a_mac_copy_preview_warns_about_finder_tags(library, tmp_path, monkeypatch):
    monkeypatch.setattr(_shared, "ON_MAC", True)

    preview = await copy_samples([str(library / "snare.wav")], str(tmp_path / "dest"))

    assert f"{FINDER} to the copies" in preview


@pytest.mark.asyncio
async def test_a_mac_move_preview_warns_only_for_another_drive(library, tmp_path, monkeypatch):
    monkeypatch.setattr(_shared, "ON_MAC", True)
    request = [str(library / "snare.wav")], str(tmp_path / "dest")

    same = await copy_samples(*request, move=True)
    monkeypatch.setattr(organize, "same_drive", lambda one, two: False)
    other = await copy_samples(*request, move=True)

    assert FINDER not in same
    assert f"{FINDER} to files moved to another drive" in other


@pytest.mark.asyncio
async def test_no_finder_warning_off_a_mac(library, tmp_path, monkeypatch):
    monkeypatch.setattr(_shared, "ON_MAC", False)

    preview = await copy_samples([str(library / "snare.wav")], str(tmp_path / "dest"))

    assert FINDER not in preview


@pytest.mark.asyncio
async def test_move_and_rename_previews_say_projects_may_not_find_the_files(
    library, tmp_path
):
    snare = str(library / "snare.wav")

    move = await copy_samples([snare], str(tmp_path / "dest"), move=True)
    rename = await rename_with_metadata(snare, prefix="p")
    copy = await copy_samples([snare], str(tmp_path / "dest"))

    assert "Projects that use these files may not find them after the move" in move
    assert "Projects that use these files may not find them after the rename" in rename
    assert "Projects that use" not in copy


# ---------------------------------------------------------------------------
# Item 57: wording
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_file_that_disappears_during_a_move_is_no_longer_there(
    library, tmp_path, monkeypatch
):
    other = _write(library / "kick.wav", "KICK")
    real = organize.copy_or_move
    waiting = [True]

    def first_then_delete(src, dest_dir, **options):
        landed = real(src, dest_dir, **options)
        if waiting:
            waiting.pop()
            other.unlink()
        return landed

    monkeypatch.setattr(organize, "copy_or_move", first_then_delete)
    reply = await preview_first(
        copy_samples, [str(library / "snare.wav"), str(other)], str(tmp_path / "dest"), move=True
    )

    assert "kick.wav: no longer there" in reply
    assert "changed after the preview" not in reply


@pytest.mark.asyncio
async def test_a_file_that_disappears_before_its_rename_is_no_longer_there(
    library, monkeypatch
):
    other = _write(library / "kick.wav", "KICK")
    real = Path.rename

    def rename_then_delete(self, target):
        landed = real(self, target)
        if other.exists():
            other.unlink()
        return landed

    preview = await rename_with_metadata([str(library / "snare.wav"), str(other)], prefix="p")
    monkeypatch.setattr(Path, "rename", rename_then_delete)
    reply = await rename_with_metadata(
        [str(library / "snare.wav"), str(other)],
        prefix="p",
        confirm=True,
        preview_code=preview_code(preview),
    )

    assert "kick.wav: no longer there" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_the_heading_counts_only_files_that_will_go(move, library, tmp_path):
    _write(tmp_path / "dest" / "snare.wav", "SNARE")  # same contents: left alone
    kick = _write(library / "kick.wav", "KICK")

    preview = await copy_samples(
        [str(library / "snare.wav"), str(kick)], str(tmp_path / "dest"), move=move
    )

    assert f"{'MOVE' if move else 'COPY'} 1 file(s) to:" in preview
    assert "(1 more will be left alone, as marked below)" in preview


@pytest.mark.asyncio
async def test_a_relative_source_path_is_shown_in_full(library, tmp_path, monkeypatch):
    monkeypatch.chdir(library)

    preview = await copy_samples(["snare.wav"], str(tmp_path / "dest"), move=True)

    assert f"From {os.path.join(library, '')}" in preview
    assert "From ./" not in preview and "From .\n" not in preview


@pytest.mark.asyncio
async def test_a_broken_shortcut_in_a_list_is_called_one(library, tmp_path):
    target = _write(library / "Kit" / "kick_one.wav", "KICK")
    _write(library / "Kit" / "kick_two.wav", "TWO")
    _shortcut(library / "Kit" / "kick_link.wav", target)
    found = await search_samples("kick")
    target.unlink()

    preview = await collect_search_results(
        "1-3", str(tmp_path / "dest"), search_code=search_code(found)
    )

    assert "Broken shortcuts (what they point to is gone), so they will be skipped (1):" in preview
    assert "No longer there, so they will be skipped (1):" in preview


@pytest.mark.skipif(sys.platform != "darwin", reason="the full flush is a Mac call")
def test_forcing_to_disk_works_on_a_real_file(tmp_path):
    path = _write(tmp_path / "x.wav", "X")

    _shared.force_to_disk(path)

    assert path.read_text() == "X"
