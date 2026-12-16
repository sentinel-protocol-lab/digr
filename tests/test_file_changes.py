"""What Digr does to a file when something is wrong, missing or different.

Covers folders passed as files, copies that fail part way, and files that
change while a batch is running. Everything here is made up, in temporary
folders.
"""

import errno
import os
import shutil

import pytest

from digr.tools._shared import copy_or_move, set_libraries
from digr.tools.organize import copy_samples, rename_with_metadata
from tests.conftest import preview_code, preview_first


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _snapshot(folder):
    """Every file under ``folder`` with its contents."""
    return {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in folder.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def library(tmp_path):
    folder = tmp_path / "library"
    _write(folder / "Kits" / "808" / "kick.wav", "808")
    _write(folder / "snare.wav", "SNARE")
    set_libraries({"Test Library": folder})
    return folder


# ---------------------------------------------------------------------------
# A folder is not a file
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("which", ["Kits", "."])
async def test_a_folder_is_not_moved_or_copied(which, move, library, tmp_path):
    """Not a folder of samples, and not the library itself."""
    before = _snapshot(library)
    folder = library / which

    preview = await copy_samples([str(folder)], str(tmp_path / "dest"), move=move)
    reply = await copy_samples([str(folder)], str(tmp_path / "dest"), move=move, confirm=True)

    for text in (preview, reply):
        assert "Folders, not files, so left alone (1):" in text
        assert preview_code(text) == ""
    assert _snapshot(library) == before
    assert not (tmp_path / "dest").exists()


@pytest.mark.asyncio
async def test_the_files_beside_a_folder_still_go(library, tmp_path):
    paths = [str(library / "Kits"), str(library / "snare.wav")]

    preview = await copy_samples(paths, str(tmp_path / "dest"), move=True)
    reply = await preview_first(copy_samples, paths, str(tmp_path / "dest"), move=True)

    assert "MOVE 1 file(s)" in preview
    for text in (preview, reply):
        assert f"left alone (1):\n  - {library / 'Kits'}" in text
    assert _snapshot(tmp_path / "dest") == {"snare.wav": "SNARE"}
    assert _snapshot(library) == {"Kits/808/kick.wav": "808"}


@pytest.mark.asyncio
async def test_a_folder_is_not_renamed(library):
    before = _snapshot(library)

    preview = await rename_with_metadata([str(library / "Kits")], prefix="new")
    reply = await rename_with_metadata([str(library / "Kits")], prefix="new", confirm=True)

    assert "Kits -- A FOLDER, NOT A FILE (SKIPPED)" in preview
    assert "Nothing to rename." in preview
    assert "Kits: A FOLDER, NOT A FILE" in reply
    assert _snapshot(library) == before


@pytest.mark.parametrize("move", [False, True])
def test_the_shared_code_refuses_a_folder_from_any_tool(move, library, tmp_path):
    with pytest.raises(IsADirectoryError, match="a folder, not a file"):
        copy_or_move(library / "Kits", tmp_path / "dest", move=move)

    assert "Kits/808/kick.wav" in _snapshot(library)
    assert not (tmp_path / "dest").exists()


# ---------------------------------------------------------------------------
# A copy has its real name only when it is complete
# ---------------------------------------------------------------------------


@pytest.fixture
def two_drives(monkeypatch, library, tmp_path):
    """Make the library and the destination behave like two drives."""
    real = os.rename

    def rename(old, new, **options):
        if os.path.dirname(old) != os.path.dirname(new):
            raise OSError(errno.EXDEV, "another drive")
        return real(old, new, **options)

    monkeypatch.setattr(os, "rename", rename)


@pytest.fixture
def full_disk(monkeypatch):
    """Stop every copy after its first two characters."""
    real = shutil.copyfile

    def stop(src, dest, **options):
        with open(src) as whole, open(dest, "w") as part:
            part.write(whole.read(2))
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfile", stop)
    return lambda: monkeypatch.setattr(shutil, "copyfile", real)


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_a_copy_that_fails_leaves_nothing_behind(
    move, library, tmp_path, two_drives, full_disk
):
    before = _snapshot(library)
    request = [str(library / "snare.wav")], str(tmp_path / "dest")

    reply = await preview_first(copy_samples, *request, move=move)
    assert "0/1" in reply
    assert "No space left on device" in reply
    assert _snapshot(tmp_path / "dest") == {}
    assert _snapshot(library) == before

    full_disk()  # there is room again
    await preview_first(copy_samples, *request, move=move)
    assert _snapshot(tmp_path / "dest") == {"snare.wav": "SNARE"}


def test_a_half_made_copy_never_has_the_real_name(library, tmp_path, monkeypatch):
    seen = []
    real = shutil.copyfile

    def watch(src, dest, **options):
        seen.extend(p.name for p in (tmp_path / "dest").iterdir())
        return real(src, dest, **options)

    monkeypatch.setattr(shutil, "copyfile", watch)
    copy_or_move(library / "snare.wav", tmp_path / "dest")

    assert seen == ["snare.wav.digr-unfinished"]


def test_an_unfinished_copy_from_before_is_not_touched(library, tmp_path):
    """It could be another copy that is still running."""
    _write(tmp_path / "dest" / "snare.wav.digr-unfinished", "EARLIER")

    copy_or_move(library / "snare.wav", tmp_path / "dest")

    assert _snapshot(tmp_path / "dest") == {
        "snare.wav": "SNARE",
        "snare.wav.digr-unfinished": "EARLIER",
    }


@pytest.mark.parametrize("move", [False, True])
def test_a_name_taken_during_the_copy_is_not_replaced(
    move, library, tmp_path, two_drives, monkeypatch
):
    real = shutil.copyfile

    def slow(src, dest, **options):
        real(src, dest, **options)
        _write(tmp_path / "dest" / "snare.wav", "ARRIVED")

    monkeypatch.setattr(shutil, "copyfile", slow)
    with pytest.raises(FileExistsError, match="appeared in that folder during the copy"):
        copy_or_move(library / "snare.wav", tmp_path / "dest", move=move)

    assert _snapshot(tmp_path / "dest") == {"snare.wav": "ARRIVED"}
    assert (library / "snare.wav").read_text() == "SNARE"


def test_a_move_to_another_drive_keeps_the_date_and_removes_the_original(
    library, tmp_path, two_drives
):
    os.utime(library / "snare.wav", (1_000_000_000, 1_000_000_000))

    landed = copy_or_move(library / "snare.wav", tmp_path / "dest", move=True)

    assert landed.read_text() == "SNARE"
    assert int(landed.stat().st_mtime) == 1_000_000_000
    assert not (library / "snare.wav").exists()


@pytest.mark.asyncio
async def test_an_original_that_cannot_be_deleted_is_reported_in_both_places(
    library, tmp_path, two_drives, monkeypatch
):
    def refuse(path, **options):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "unlink", refuse)
    reply = await preview_first(
        copy_samples, [str(library / "snare.wav")], str(tmp_path / "dest"), move=True
    )

    assert "Moved 0/1" in reply
    assert f"copied to {tmp_path / 'dest' / 'snare.wav'}" in reply
    assert "now in both places (in use)" in reply
    assert (library / "snare.wav").read_text() == "SNARE"
    assert _snapshot(tmp_path / "dest") == {"snare.wav": "SNARE"}


def test_a_shortcut_moved_to_another_drive_stays_a_shortcut(library, tmp_path, two_drives):
    try:
        (library / "link.wav").symlink_to(library / "snare.wav")
    except OSError:
        pytest.skip("shortcuts are not allowed here")

    landed = copy_or_move(library / "link.wav", tmp_path / "dest", move=True)

    assert landed.is_symlink()
    assert landed.read_text() == "SNARE"
    assert not os.path.lexists(library / "link.wav")


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="macOS file locks")
def test_a_locked_file_can_be_copied(library, tmp_path):
    """The lock is copied too, and a locked file cannot be renamed."""
    locked = 2  # what Finder's Locked box sets
    source, copy = library / "snare.wav", tmp_path / "dest" / "snare.wav"
    os.chflags(source, locked)
    try:
        copy_or_move(source, tmp_path / "dest")
        assert _snapshot(tmp_path / "dest") == {"snare.wav": "SNARE"}
    finally:
        for path in (source, copy):
            if path.exists():
                os.chflags(path, 0)


@pytest.mark.skipif(os.name == "nt", reason="Windows limits the whole path")
def test_a_very_long_name_can_be_copied(library, tmp_path):
    name = "k" * 245 + ".wav"
    _write(library / name, "LONG")

    copy_or_move(library / name, tmp_path / "dest")

    assert _snapshot(tmp_path / "dest") == {name: "LONG"}
