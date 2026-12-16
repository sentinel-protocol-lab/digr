"""A number in a preview means the same file when it is used afterwards."""

import re

import pytest

from digr.tools._shared import set_libraries
from digr.tools.organize import collect_samples, collect_search_results
from digr.tools.search import search_samples
from tests.conftest import preview_first, search_code


@pytest.fixture
def library(tmp_path):
    folder = tmp_path / "library"
    for name in ("Pack/Kicks/kick_1.wav", "Pack/Kicks/kick_2.wav", "Pack/Kicks/kick_3.wav",
                 "Pack/Snares/snare_1.wav", "Pack/Snares/snare_2.wav"):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    set_libraries({"Test Library": folder})
    return folder


def _numbered(text):
    """{number: file name} as printed, in a search or a preview."""
    return {
        int(number): name
        for number, name in re.findall(r"^ *(\d+)\. (\S+\.wav)", text, re.MULTILINE)
    }


def _names(folder):
    return sorted(p.name for p in folder.rglob("*") if p.is_file())


@pytest.mark.asyncio
async def test_the_preview_shows_the_numbers_of_the_search(library, tmp_path):
    found = await search_samples("kick")
    code, listed = search_code(found), _numbered(found)

    preview = await collect_search_results("2,3", str(tmp_path / "dest"), search_code=code)
    shown = _numbered(preview)
    assert shown == {2: listed[2], 3: listed[3]}

    # "just number 2" after that preview
    await collect_search_results("2", str(tmp_path / "dest"), confirm=True, search_code=code)
    assert _names(tmp_path / "dest") == [shown[2]]


@pytest.mark.asyncio
async def test_numbers_keep_their_meaning_around_wrong_and_repeated_ones(library, tmp_path):
    found = await search_samples("kick")
    code, listed = search_code(found), _numbered(found)

    preview = await collect_search_results("3,99,3,1", str(tmp_path / "dest"), search_code=code)

    assert _numbered(preview) == {3: listed[3], 1: listed[1]}
    assert "PREVIEW -- COPY 2 file(s)" in preview
    assert "Invalid result numbers (skipped): 99" in preview
    assert "Listed more than once, counted once (1):" in preview


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_a_number_from_the_collect_preview_gets_the_file_shown(move, library, tmp_path):
    await search_samples("snare")  # the earlier search its numbers used to fall back on
    preview = await collect_samples("kick", str(tmp_path / "dest"), move=move)
    shown = _numbered(preview)
    assert len(shown) == 3

    # Not the middle one: that would be right even for a list saved backwards.
    reply = await preview_first(
        collect_search_results,
        "3",
        str(tmp_path / "dest"),
        move=move,
        search_code=search_code(preview),
    )

    # Straight into the folder, which is what the preview says will happen.
    assert "They go straight into the destination folder." in preview
    assert [p.name for p in (tmp_path / "dest").iterdir()] == [shown[3]]
    assert (library / "Pack" / "Kicks" / shown[3]).exists() is not move
    assert "From: files found for 'kick'" in reply


@pytest.mark.asyncio
async def test_a_collect_preview_with_nothing_to_do_offers_no_code(library):
    preview = await collect_samples("kick", str(library), move=True)

    assert "Nothing to move" in preview
    assert "Search code" not in preview


@pytest.mark.asyncio
async def test_the_finished_collect_offers_no_code(library, tmp_path):
    reply = await collect_samples("kick", str(tmp_path / "dest"), confirm=True)

    assert "Copied 3/3" in reply
    assert "Search code" not in reply
