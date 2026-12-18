"""The last edge cases: a rename between two hard links of one file, result
numbers left out as a list, unreadable or past the end, and a shortcut that
goes up and straight back into the folder being moved.
"""

import os
import sys
import time

import pytest

from digr.tools import _shared
from digr.tools._shared import rename_no_replace, set_libraries
from digr.tools.folders import move_folder
from digr.tools.organize import collect_search_results
from digr.tools.search import search_samples
from tests.conftest import search_code
from tests.test_folder_previews import _warned
from tests.test_move_folder_drives import _write, kits  # noqa: F401 (fixtures)
from tests.test_no_replace import both_ways  # noqa: F401 (fixtures)


# ---------------------------------------------------------------------------
# Two hard links of one file (#14)
# ---------------------------------------------------------------------------


def _hard_links(tmp_path):
    first = _write(tmp_path / "kick.wav", "KICK")
    second = tmp_path / "kick copy.wav"
    try:
        os.link(first, second)
    except (OSError, NotImplementedError):
        pytest.skip("this system won't make hard links here")
    return first, second


def test_renaming_one_hard_link_onto_another_of_the_same_file_is_refused(tmp_path, both_ways):
    first, second = _hard_links(tmp_path)

    with pytest.raises(FileExistsError):
        rename_no_replace(first, second)

    assert first.read_text() == "KICK" and second.read_text() == "KICK"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows disks don't tell capitals apart")
def test_a_rename_that_leaves_the_old_name_in_place_is_refused(tmp_path, monkeypatch):
    # Only on a disk that tells capitals apart can two hard links differ in
    # capitals alone; stood in for here.
    first, second = _hard_links(tmp_path)
    monkeypatch.setattr(_shared, "_same_entry", lambda one, two: True)

    with pytest.raises(FileExistsError):
        rename_no_replace(first, second)

    assert first.exists() and second.exists()


# ---------------------------------------------------------------------------
# Result numbers left out (#18)
# ---------------------------------------------------------------------------


@pytest.fixture
def four_kicks(tmp_path):
    library = tmp_path / "library"
    for name in ("kick_a", "kick_b", "kick_c", "kick_d"):
        _write(library / "Pack" / f"{name}.wav", name)
    set_libraries({"Test Library": library})
    return tmp_path


async def _preview(tmp_path, result_numbers, leave_out):
    code = search_code(await search_samples("kick"))
    return await collect_search_results(result_numbers, str(tmp_path / "dest"), search_code=code, leave_out=leave_out)


@pytest.mark.asyncio
@pytest.mark.parametrize("leave_out, left", [(["2-4"], 3), (["1", "3"], 2), ([1, 4], 2)])
async def test_result_numbers_left_out_as_a_list_are_read_as_numbers(leave_out, left, four_kicks):
    preview = await _preview(four_kicks, "1-4", leave_out)

    assert f"Left out, as asked ({left})" in preview
    assert "Not in this list" not in preview


@pytest.mark.asyncio
async def test_a_part_that_cannot_be_read_is_listed_as_ignored(four_kicks):
    preview = await _preview(four_kicks, "1-4", "1, 5-")

    assert "Left out, as asked (1)" in preview
    assert "\nNot in this list, so ignored (1):\n  - 5-\n" in preview


@pytest.mark.asyncio
async def test_a_range_past_the_end_shows_one_number_past_it(four_kicks):
    preview = await _preview(four_kicks, "1-50", "3-50")

    assert "\nInvalid result numbers (skipped): 5\n" in preview
    assert "Left out, as asked (2)" in preview
    assert "\nNot in this list, so ignored (1):\n  - 5\n" in preview


@pytest.mark.asyncio
async def test_a_huge_range_answers_at_once(four_kicks):
    started = time.monotonic()
    preview = await _preview(four_kicks, "1-999999999", "2-999999999")

    assert time.monotonic() - started < 2
    assert "\nInvalid result numbers (skipped): 5\n" in preview
    assert "\nNot in this list, so ignored (1):\n  - 5\n" in preview


# ---------------------------------------------------------------------------
# A shortcut that goes up and straight back in (#21)
# ---------------------------------------------------------------------------


@pytest.fixture
def back_in(kits, tmp_path):
    link = kits / "808 Kit" / "back"
    try:
        link.symlink_to(os.path.join("..", "..", "Drum Kits", "readme.pdf"))
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")
    (tmp_path / "Drive").mkdir()
    return link


@pytest.mark.asyncio
async def test_a_shortcut_back_into_the_folder_by_its_name_is_fine_when_the_name_stays(back_in, kits, tmp_path):
    preview = await move_folder(str(kits), destination=str(tmp_path / "Drive"))

    assert _warned(preview) == []


@pytest.mark.asyncio
async def test_a_shortcut_back_into_the_folder_by_its_name_is_warned_about_when_renamed(back_in, kits, tmp_path):
    preview = await move_folder(str(kits), destination=str(tmp_path / "Drive"), new_name="Kits")

    assert _warned(preview) == [str(back_in)]
