"""A move preview shows every file, where it comes from and where it goes.

The preview is what gets approved, so nothing may hide behind a total or look
the same as something else. Everything here is made up, in temporary folders.
"""

import os

import pytest

from digr.tools import organize
from digr.tools._shared import set_libraries
from digr.tools.organize import (
    collect_samples,
    collect_search_results,
    copy_samples,
    sort_samples,
)
from digr.tools.search import search_samples
from tests.conftest import preview_code, preview_first, search_code

TOOLS = ["collect_samples", "copy_samples", "collect_search_results", "sort_samples"]


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _snapshot(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in folder.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def library(tmp_path):
    """Two kits, each with a kick.wav of its own."""
    folder = tmp_path / "library"
    _write(folder / "808 Kit" / "kick.wav", "808")
    _write(folder / "909 Kit" / "kick.wav", "909")
    set_libraries({"Test Library": folder})
    return folder


async def _preview(tool, library, move=True):
    destination = str(library.parent / "dest")
    if tool == "collect_samples":
        return await collect_samples("kick", destination, move=move)
    if tool == "copy_samples":
        files = [str(library / kit / "kick.wav") for kit in ("808 Kit", "909 Kit")]
        return await copy_samples(files, destination, move=move)
    if tool == "collect_search_results":
        code = search_code(await search_samples("kick"))
        return await collect_search_results("1-2", destination, move=move, search_code=code)
    return await sort_samples("kick", destination, categories="Kicks", move=move)


def _sources(preview):
    """{folder a file comes from: the lines of its files}, as printed."""
    found, folder = {}, None
    for line in preview.splitlines():
        if line.startswith("From /") or line.startswith("From ") and line.endswith(os.sep):
            folder = line.removeprefix("From ")
            found[folder] = []
        elif folder and line.startswith("  "):
            found[folder].append(line.strip())
        else:
            folder = None
    return found


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_files_with_one_name_are_told_apart_by_their_folder(tool, library):
    sources = _sources(await _preview(tool, library))

    folders = [str(library / kit) + os.sep for kit in ("808 Kit", "909 Kit")]
    assert sorted(sources) == folders
    for lines in sources.values():
        assert len(lines) == 1 and "kick.wav" in lines[0]


@pytest.mark.asyncio
async def test_a_file_bound_for_a_subfolder_says_which(library):
    collected = _sources(await _preview("collect_samples", library))
    sorted_ = _sources(await _preview("sort_samples", library))

    kit = str(library / "909 Kit") + os.sep
    assert collected[kit][0].endswith(f"kick.wav -> 909 Kit{os.sep}")
    assert f"kick.wav -> Kicks{os.sep}" in sorted_[kit][0]


@pytest.mark.asyncio
async def test_a_sort_that_moves_lists_every_file(library, tmp_path):
    """A copy names five per category; a move changes the user's own files."""
    names = [f"kick_{n:02d}.wav" for n in range(14)]
    for name in names:
        _write(library / "Pack" / name, name)

    preview = await sort_samples("kick", str(tmp_path / "dest"), move=True)

    listed = _sources(preview)[str(library / "Pack") + os.sep]
    assert sorted(line.split()[1] for line in listed) == names
    assert "more" not in preview
    assert "Kicks/ (16 files)" in preview


@pytest.mark.asyncio
async def test_a_sort_that_moves_names_each_folder_once(library, tmp_path):
    """The files are worked through by category, which splits up the folders."""
    for kit in ("808 Kit", "909 Kit"):
        _write(library / kit / "snare.wav", f"{kit} snare")

    preview = await sort_samples("kit", str(tmp_path / "dest"), move=True)

    assert preview.count("\nFrom ") == 2
    assert [len(lines) for lines in _sources(preview).values()] == [2, 2]


@pytest.mark.asyncio
async def test_the_notes_in_a_sort_preview_are_beside_the_right_files(library, tmp_path):
    """Putting each folder's files together changes their order, and the notes
    have to move with them."""
    for kit in ("808 Kit", "909 Kit"):
        _write(library / kit / "snare.wav", f"{kit} snare")
    _write(tmp_path / "dest" / "Kicks" / "kick.wav", "909")
    _write(tmp_path / "dest" / "Snares" / "snare.wav", "909 Kit snare")

    sources = _sources(await sort_samples("kit", str(tmp_path / "dest"), move=True))

    for kit, note in (("808 Kit", "will be saved as"), ("909 Kit", "will be left alone")):
        kick, snare = sorted(sources[str(library / kit) + os.sep])
        assert "kick.wav" in kick and note in kick
        assert "snare.wav" in snare and note in snare


@pytest.mark.asyncio
async def test_a_number_from_a_collect_move_preview_gets_the_file_beside_it(
    library, tmp_path, monkeypatch
):
    """The search can rank files from two folders alternately. The preview puts
    each folder's files together, so its numbers are not the search's order."""
    files = [
        _write(library / kit / f"tom_{n}.wav", f"{kit} {n}")
        for n in (1, 2)
        for kit in ("808 Kit", "909 Kit")
    ]
    ranked = [(str(f), "Test Library") for f in files]
    monkeypatch.setattr(organize, "search_all_libraries", lambda *a, **k: ranked)

    preview = await collect_samples("tom", str(tmp_path / "dest"), move=True)
    assert [len(lines) for lines in _sources(preview).values()] == [2, 2]
    second = _sources(preview)[str(library / "808 Kit") + os.sep][1]
    assert second.startswith("2. tom_2.wav")

    await preview_first(
        collect_search_results,
        "2",
        str(tmp_path / "dest"),
        move=True,
        search_code=search_code(preview),
    )
    assert _snapshot(tmp_path / "dest") == {"tom_2.wav": "808 Kit 2"}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_copy_preview_keeps_its_layout(tool, library):
    preview = await _preview(tool, library, move=False)

    assert _sources(preview) == {}
    assert preview.count("kick.wav (Test Library)") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_a_file_gone_since_the_search_is_marked_and_not_counted(
    move, library, tmp_path
):
    code = search_code(await search_samples("kick"))
    (library / "808 Kit" / "kick.wav").unlink()
    request = "1-2", str(tmp_path / "dest")

    preview = await collect_search_results(*request, move=move, search_code=code)
    reply = await preview_first(collect_search_results, *request, move=move, search_code=code)

    assert f"{'MOVE' if move else 'COPY'} 1 file(s)" in preview
    assert "No longer there, so they will be skipped (1):" in preview
    assert "1/2 file(s)" in reply
    assert "kick.wav: no longer there" in reply
    assert _snapshot(tmp_path / "dest") == {"kick.wav": "909"}


@pytest.mark.asyncio
async def test_a_move_of_files_that_have_all_gone_offers_nothing(library, tmp_path):
    code = search_code(await search_samples("kick"))
    for kit in ("808 Kit", "909 Kit"):
        (library / kit / "kick.wav").unlink()

    preview = await collect_search_results(
        "1-2", str(tmp_path / "dest"), move=True, search_code=code
    )

    assert preview.endswith("Nothing to move.")
    assert preview_code(preview) == ""
