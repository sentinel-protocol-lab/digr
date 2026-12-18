"""One real second drive: a small disk image, made and mounted in pytest's
temporary folder, then a made-up folder moved onto it and back with undo.

The other tests only pretend there is a second drive. This is the one place
the real drive check, the forced write to disk and the Finder note meet a
real one. Mac only, and skipped unless DIGR_REAL_DRIVE_TEST=1, because it
mounts a disk image. It touches nothing outside pytest's temporary folder.
"""

import os
import subprocess
import sys

import pytest

from digr.tools import _shared, folders
from digr.tools._shared import same_drive, set_libraries
from digr.tools.folders import move_folder
from digr.tools.undo import undo_change
from tests.conftest import preview_first

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("DIGR_REAL_DRIVE_TEST") != "1",
    reason="mounts a disk image: Mac only, and only with DIGR_REAL_DRIVE_TEST=1",
)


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


@pytest.fixture
def second_drive(tmp_path):
    """A 50 MB drive, mounted inside pytest's temporary folder."""
    image = tmp_path / "second-drive.dmg"
    mount = tmp_path / "Second Drive"
    mount.mkdir()
    subprocess.run(
        ["hdiutil", "create", "-size", "50m", "-fs", "APFS", "-volname", "DigrTest", str(image)],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["hdiutil", "attach", str(image), "-mountpoint", str(mount), "-nobrowse"],
        check=True, capture_output=True,
    )
    try:
        assert os.path.ismount(mount)
        yield mount
    finally:
        subprocess.run(["hdiutil", "detach", str(mount), "-force"], capture_output=True)


@pytest.mark.asyncio
async def test_a_folder_moves_to_a_real_second_drive_and_back(tmp_path, second_drive, monkeypatch):
    kits = tmp_path / "Samples" / "Drum Kits"
    _write(kits / "808 Kit" / "kick.wav", "808 KICK")
    _write(kits / "909 Kit" / "snare.wav", "909 SNARE")
    _write(kits / "notes.txt", "NOTES")
    set_libraries({"Library": tmp_path / "Library"})
    (tmp_path / "Library").mkdir()
    folders._jobs.clear()
    before = _snapshot(kits)
    forced = []
    real_force = _shared.force_to_disk
    monkeypatch.setattr(
        _shared, "force_to_disk",
        lambda path, full=True: (forced.append(path), real_force(path, full=full))[1],
    )

    assert not same_drive(kits.parent, second_drive)
    preview = await move_folder(str(kits), destination=str(second_drive))
    assert "Another drive:" in preview
    assert "Finder tags and comments won't come along" in preview
    moved = await preview_first(move_folder, str(kits), destination=str(second_drive))

    assert "Moved the folder" in moved
    assert _snapshot(second_drive / "Drum Kits") == before
    assert not kits.exists()
    assert len(forced) == 3

    back = await preview_first(undo_change)

    assert "Moved the folder back" in back
    assert _snapshot(kits) == before
    assert not (second_drive / "Drum Kits").exists()
