"""Previews tell the truth about space, long paths and shortcuts, and keep
less in memory.

Folder fixtures come from test_move_folder_drives.py.
"""

import os

import pytest

from digr.tools import _shared, folders
from digr.tools._shared import set_libraries
from digr.tools.folders import move_folder
from digr.tools.organize import collect_search_results
from digr.tools.search import search_samples
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first, search_code
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _drive,
    _write,
    kits,
    two_drives,
)


def _free(monkeypatch, free):
    class Usage:
        pass

    Usage.free = free
    monkeypatch.setattr(folders.shutil, "disk_usage", lambda path: Usage)


def _blocks(monkeypatch, size):
    class Stats:
        f_frsize = size

    monkeypatch.setattr(os, "statvfs", lambda path: Stats, raising=False)  # Windows has none


# ---------------------------------------------------------------------------
# Free space, in whole blocks (L11)
# ---------------------------------------------------------------------------
# The kits fixture holds 4 files of under 10 bytes each: 28 bytes in all,
# but 4 whole blocks on a drive.


@pytest.mark.asyncio
async def test_free_space_counts_each_file_as_whole_blocks(kits, tmp_path, two_drives, monkeypatch):
    monkeypatch.setattr(_shared, "ON_WINDOWS", False)
    _blocks(monkeypatch, 4096)
    _free(monkeypatch, 10_000)

    preview = await move_folder(str(kits), destination=str(_drive(tmp_path)))

    assert "16.4 KB needed" in preview
    assert "isn't enough free space" in preview
    assert preview_code(preview) == ""


@pytest.mark.asyncio
async def test_a_drive_that_will_not_say_its_block_size_counts_4096_bytes(kits, tmp_path, two_drives, monkeypatch):
    monkeypatch.setattr(_shared, "ON_WINDOWS", False)

    def cannot_say(path):
        raise OSError("not supported")

    monkeypatch.setattr(os, "statvfs", cannot_say, raising=False)  # Windows has none
    _free(monkeypatch, 10_000)

    preview = await move_folder(str(kits), destination=str(_drive(tmp_path)))

    assert "16.4 KB needed" in preview
    assert "isn't enough free space" in preview


@pytest.mark.asyncio
async def test_on_windows_the_cluster_size_is_used(kits, tmp_path, two_drives, monkeypatch):
    monkeypatch.setattr(_shared, "ON_WINDOWS", True)
    _blocks(monkeypatch, 4096)  # never asked on Windows
    monkeypatch.setattr(folders, "_windows_cluster", lambda path: 8192)
    _free(monkeypatch, 20_000)

    preview = await move_folder(str(kits), destination=str(_drive(tmp_path)))

    assert "32.8 KB needed" in preview
    assert "isn't enough free space" in preview


# ---------------------------------------------------------------------------
# Long paths and shortcuts in folder previews (L16)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("on_windows", [True, False])
async def test_a_path_inside_too_long_for_windows_is_warned_about(on_windows, kits, tmp_path, monkeypatch):
    monkeypatch.setattr(_shared, "ON_WINDOWS", on_windows)
    _write(kits / "808 Kit" / ("long name " * 22 + ".wav"), "LONG")
    (tmp_path / "Drive").mkdir()

    preview = await move_folder(str(kits), destination=str(tmp_path / "Drive"))

    heading = "characters or longer, which Windows may refuse"
    assert (heading in preview) == on_windows
    if on_windows:
        listed = preview.split(heading)[1].split("\n\n")[0]
        assert "long name long name" in listed and "kick.wav" not in listed


def _shortcut(link, to):
    try:
        link.symlink_to(to)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")


@pytest.fixture
def shortcuts(kits, tmp_path):
    _shortcut(kits / "808 Kit" / "out", os.path.join("..", "..", "Elsewhere"))
    _shortcut(kits / "808 Kit" / "in", os.path.join("..", "909 Kit"))
    _shortcut(kits / "808 Kit" / "fixed", str(tmp_path / "Elsewhere"))
    return kits


def _warned(preview):
    heading = "shortcuts point to a place relative to their own folder, outside"
    if heading not in preview:
        return []
    block = preview.split(heading)[1].split("\n\n")[0]
    return [line.strip()[2:] for line in block.splitlines() if line.strip().startswith("- ")]


@pytest.mark.asyncio
async def test_a_shortcut_that_leads_out_of_a_moved_folder_is_warned_about(shortcuts, tmp_path):
    (tmp_path / "Drive").mkdir()

    preview = await move_folder(str(shortcuts), destination=str(tmp_path / "Drive"))

    assert _warned(preview) == [str(shortcuts / "808 Kit" / "out")]


@pytest.mark.asyncio
async def test_a_folder_renamed_where_it_is_warns_about_no_shortcut(shortcuts):
    preview = await move_folder(str(shortcuts), new_name="Kits")

    assert _warned(preview) == []


@pytest.mark.asyncio
async def test_an_undo_preview_warns_about_the_same_shortcuts(shortcuts, tmp_path):
    await preview_first(move_folder, str(shortcuts), destination=str(tmp_path / "Drive"))

    preview = await undo_change()

    assert _warned(preview) == [str(tmp_path / "Drive" / "Drum Kits" / "808 Kit" / "out")]


# ---------------------------------------------------------------------------
# A waiting preview keeps a fingerprint, not the whole list (L17)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_waiting_folder_preview_keeps_a_fingerprint_not_the_whole_list(kits, tmp_path):
    (tmp_path / "Drive").mkdir()

    preview = await move_folder(str(kits), destination=str(tmp_path / "Drive"))
    kept = _shared._previews[preview_code(preview)][2]

    assert isinstance(kept, str) and len(kept) == 64
    _write(kits / "909 Kit" / "snare.wav", "CHANGED")
    refused = await move_folder(
        str(kits), destination=str(tmp_path / "Drive"), confirm=True, preview_code=preview_code(preview)
    )
    assert "something inside the folder was added, removed or changed" in refused


# ---------------------------------------------------------------------------
# leave_out as result numbers, ranges included (L19)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_range_of_result_numbers_can_be_left_out(tmp_path):
    library = tmp_path / "library"
    for name in ("kick_a", "kick_b", "kick_c", "kick_d"):
        _write(library / "Pack" / f"{name}.wav", name)
    set_libraries({"Test Library": library})
    code = search_code(await search_samples("kick"))

    preview = await collect_search_results("1-4", str(tmp_path / "dest"), search_code=code, leave_out="1-2, 4")

    assert "Left out, as asked (3)" in preview
    assert "Not in this list" not in preview
