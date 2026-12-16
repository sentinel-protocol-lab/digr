"""What Digr does to a file when something is wrong, missing or different.

Covers folders passed as files, copies that fail part way, and files that
change while a batch is running. Everything here is made up, in temporary
folders.
"""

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
