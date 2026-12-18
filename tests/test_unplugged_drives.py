"""Undo and drives that come and go: a change on a drive that isn't plugged in
is kept in the history, never called gone and removed with a yes.

The platform is stood in for, and which drives are there is stood in for, so
no real drive is needed.
"""

import os
import sys
from pathlib import Path

import pytest

from digr.tools import _shared, folders, undo
from digr.tools._rename_log import read_batches
from digr.tools._shared import drive_missing, set_libraries
from digr.tools.folders import move_folder
from digr.tools.organize import copy_samples
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _platform(monkeypatch, name, present=()):
    monkeypatch.setattr(_shared, "ON_MAC", name == "mac")
    monkeypatch.setattr(_shared, "ON_WINDOWS", name == "windows")
    monkeypatch.setattr(os.path, "isdir", lambda path: str(path) in present)
    monkeypatch.setattr(os.path, "ismount", lambda path: str(path) in present)


# ---------------------------------------------------------------------------
# drive_missing
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Windows splits these Mac and Linux paths differently")
@pytest.mark.parametrize(
    "path, missing",
    [
        ("/Volumes/Gone/Samples/kick.wav", True),
        ("/Volumes/Here/Samples/kick.wav", False),
        ("/Users/someone/Music/kick.wav", False),
    ],
)
def test_a_missing_drive_on_a_mac(path, missing, monkeypatch):
    _platform(monkeypatch, "mac", present={"/Volumes/Here"})

    assert drive_missing(Path(path)) is missing


@pytest.mark.parametrize(
    "path, missing",
    [
        ("X:\\Samples\\kick.wav", True),
        ("C:\\Samples\\kick.wav", False),
        ("\\\\studio\\share\\kick.wav", True),
    ],
)
def test_a_missing_drive_on_windows(path, missing, monkeypatch):
    _platform(monkeypatch, "windows", present={"C:\\"})

    assert drive_missing(Path(path)) is missing


@pytest.mark.skipif(sys.platform == "win32", reason="Windows splits these Mac and Linux paths differently")
@pytest.mark.parametrize(
    "path, missing",
    [
        ("/media/someone/Gone/kick.wav", True),
        ("/run/media/someone/Gone/kick.wav", True),
        ("/mnt/Gone/kick.wav", True),
        ("/media/someone/Here/kick.wav", False),
        ("/home/someone/kick.wav", False),
    ],
)
def test_a_missing_drive_on_linux(path, missing, monkeypatch):
    _platform(monkeypatch, "linux", present={"/media/someone/Here"})

    assert drive_missing(Path(path)) is missing


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------


def _unplug(monkeypatch, module, drive):
    """``drive`` (a folder standing in for one) is taken away and reported missing."""
    drive.rename(drive.with_name(drive.name + " (unplugged)"))
    monkeypatch.setattr(module, "drive_missing", lambda path: str(path).startswith(str(drive)))


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["where it is now", "where it goes back to"])
async def test_a_folder_on_a_drive_that_is_not_connected_is_kept_for_later(which, tmp_path, monkeypatch):
    home, drive = tmp_path / "Samples", tmp_path / "Drive"
    kits = home / "Drum Kits" if which == "where it is now" else drive / "Drum Kits"
    _write(kits / "kick.wav", "KICK")
    set_libraries({"Library": tmp_path / "Library"})
    (tmp_path / "Library").mkdir()
    destination = drive if which == "where it is now" else home
    destination.mkdir(exist_ok=True)
    await preview_first(move_folder, str(kits), destination=str(destination))
    _unplug(monkeypatch, folders, drive)

    preview = await undo_change()
    tried = await undo_change(confirm=True, preview_code="zzzzz")

    for reply in (preview, tried):
        assert "isn't connected. Plug it in and ask again" in reply
        assert preview_code(reply) == ""
    assert len(read_batches()) == 1


@pytest.mark.asyncio
async def test_files_on_a_drive_that_is_not_connected_stay_while_the_rest_go_back(tmp_path, monkeypatch):
    kick = _write(tmp_path / "Loose" / "kick.wav", "KICK")
    snare = _write(tmp_path / "Loose" / "snare.wav", "SNARE")
    drive = tmp_path / "Drive"
    await preview_first(copy_samples, [str(kick), str(snare)], str(drive), move=True)
    # The snare is on a drive that is unplugged now; the kick is where it was moved.
    real = undo.drive_missing
    monkeypatch.setattr(undo, "drive_missing", lambda path: path == drive / "snare.wav" or real(path))
    (drive / "snare.wav").unlink()

    preview = await undo_change()
    done = await preview_first(undo_change)

    assert "1 file(s) are on a drive that isn't connected; kept in the history" in preview
    assert "On a drive that isn't connected, so kept in the history (1)" in done
    assert kick.read_text() == "KICK"  # the rest of the change was put back
    (change,) = read_batches()
    assert [pair["to"] for pair in change["renames"]] == [str(drive / "snare.wav")]
