"""move_folder refuses folders the computer or Digr itself relies on, and
folders with another drive mounted inside them.

Digr's settings folder, the home folder and the platform are stood in for, so
every folder here is made up, in temporary folders.
"""

import os

import pytest

from digr.tools import _shared, folders
from digr.tools._rename_log import read_batches
from digr.tools._shared import set_libraries
from digr.tools.folders import move_folder, read_contents
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture(autouse=True)
def _libraries(tmp_path):
    set_libraries({"Library": tmp_path / "Samples Library"})
    (tmp_path / "Samples Library").mkdir()


async def _preview(folder, tmp_path):
    return await move_folder(str(folder), destination=str(tmp_path / "Elsewhere"))


# ---------------------------------------------------------------------------
# Digr's own settings
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["the settings folder", "a folder holding it"])
async def test_digrs_settings_folder_or_one_holding_it_is_refused(which, tmp_path, monkeypatch):
    settings = tmp_path / "Settings" / "digr"
    _write(settings / "config.yaml", "libraries: {}")
    monkeypatch.setenv("DIGR_CONFIG_DIR", str(settings))
    folder = settings if which == "the settings folder" else settings.parent

    preview = await _preview(folder, tmp_path)

    assert "can't be moved, because it is Digr's own settings folder, or holds it" in preview
    assert preview_code(preview) == ""


@pytest.mark.asyncio
async def test_a_folder_beside_digrs_settings_can_move(tmp_path, monkeypatch):
    settings = tmp_path / "Settings" / "digr"
    settings.mkdir(parents=True)
    monkeypatch.setenv("DIGR_CONFIG_DIR", str(settings))
    beside = _write(tmp_path / "Settings" / "Kits" / "kick.wav", "KICK").parent

    assert preview_code(await _preview(beside, tmp_path))


# ---------------------------------------------------------------------------
# ~/Library and AppData
# ---------------------------------------------------------------------------


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    return folder


@pytest.mark.asyncio
async def test_the_macs_library_folder_is_refused_but_a_folder_inside_can_move(tmp_path, home, monkeypatch):
    monkeypatch.setattr(_shared, "ON_MAC", True)
    monkeypatch.setattr(_shared, "ON_WINDOWS", False)
    library = home / "Library"
    inside = _write(library / "My Sounds" / "kick.wav", "KICK").parent

    refused = await _preview(library, tmp_path)
    allowed = await _preview(inside, tmp_path)

    assert f"it is the Mac's Library folder ({library}), or holds it" in refused
    assert preview_code(refused) == ""
    assert preview_code(allowed)


@pytest.mark.asyncio
async def test_the_library_folder_is_only_refused_on_a_mac(tmp_path, home, monkeypatch):
    monkeypatch.setattr(_shared, "ON_MAC", False)
    monkeypatch.setattr(_shared, "ON_WINDOWS", False)
    library = _write(home / "Library" / "kick.wav", "KICK").parent

    assert preview_code(await _preview(library, tmp_path))


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["APPDATA", "LOCALAPPDATA", "AppData"])
async def test_windows_appdata_folders_are_refused(which, tmp_path, home, monkeypatch):
    monkeypatch.setattr(_shared, "ON_MAC", False)
    monkeypatch.setattr(_shared, "ON_WINDOWS", True)
    roaming = _write(home / "AppData" / "Roaming" / "x.txt", "X").parent
    local = _write(home / "AppData" / "Local" / "x.txt", "X").parent
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    folder = {"APPDATA": roaming, "LOCALAPPDATA": local, "AppData": home / "AppData"}[which]

    preview = await _preview(folder, tmp_path)

    assert f"folder ({folder}), or holds it" in preview
    assert preview_code(preview) == ""


@pytest.mark.asyncio
async def test_a_folder_inside_appdata_can_move(tmp_path, home, monkeypatch):
    monkeypatch.setattr(_shared, "ON_MAC", False)
    monkeypatch.setattr(_shared, "ON_WINDOWS", True)
    roaming = home / "AppData" / "Roaming"
    inside = _write(roaming / "Some Synth" / "Presets" / "pad.wav", "PAD").parent
    monkeypatch.setenv("APPDATA", str(roaming))

    assert preview_code(await _preview(inside, tmp_path))


# ---------------------------------------------------------------------------
# Another drive mounted inside
# ---------------------------------------------------------------------------


@pytest.fixture
def kits(tmp_path):
    folder = tmp_path / "Samples" / "Drum Kits"
    _write(folder / "808 Kit" / "kick.wav", "808 KICK")
    _write(folder / "909 Kit" / "snare.wav", "909 SNARE")
    folders._jobs.clear()
    return folder


def _mounted_on(monkeypatch, folder):
    real = os.path.ismount
    monkeypatch.setattr(os.path, "ismount", lambda path: str(path) == str(folder) or real(path))


def test_a_drive_mounted_inside_is_noted_and_not_walked_into(kits, monkeypatch):
    _mounted_on(monkeypatch, kits / "909 Kit")

    contents = read_contents(kits)

    assert contents.mounts == [str(kits / "909 Kit")]
    assert not any(entry[0].startswith("909 Kit") for entry in contents.entries)


@pytest.mark.asyncio
async def test_a_folder_with_a_drive_mounted_inside_is_refused(kits, tmp_path, monkeypatch):
    _mounted_on(monkeypatch, kits / "909 Kit")

    preview = await _preview(kits, tmp_path)

    assert f"it has another drive mounted inside it ({kits / '909 Kit'})" in preview
    assert preview_code(preview) == ""


@pytest.mark.asyncio
async def test_a_folder_with_a_drive_mounted_inside_is_not_moved_back(kits, tmp_path, monkeypatch):
    await preview_first(move_folder, str(kits), destination=str(tmp_path / "Elsewhere"))
    moved = tmp_path / "Elsewhere" / "Drum Kits"
    _mounted_on(monkeypatch, moved / "909 Kit")

    preview = await undo_change()

    assert "because it has another drive mounted inside it" in preview
    assert preview_code(preview) == ""
    assert len(read_batches()) == 1
