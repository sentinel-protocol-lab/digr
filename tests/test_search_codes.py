"""A copy by number uses the list its code was printed under, and no other.

Chats in one app share one running Digr, and a request does not say which chat
it came from. So the last search can always be somebody else's, and the numbers
alone never say which list they mean.
"""

import pytest

from digr.tools import _shared
from digr.tools._shared import get_saved_list, set_last_search_results, set_libraries
from digr.tools.browse import list_all_samples_in_folder
from digr.tools.organize import collect_search_results
from digr.tools.search import search_samples, search_samples_by_bpm
from tests.conftest import search_code


@pytest.fixture
def library(tmp_path):
    folder = tmp_path / "library"
    for name in ("Perc/cowbell_1.wav", "Perc/cowbell_2.wav", "Vox/vocal_1.wav", "Vox/vocal_2.wav"):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    set_libraries({"Test Library": folder})
    return folder


def _names(folder):
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


@pytest.mark.asyncio
async def test_each_code_copies_from_its_own_search(library, tmp_path):
    cowbells = search_code(await search_samples("cowbell"))
    vocals = search_code(await search_samples("vocal"))
    assert cowbells != vocals

    # The older search first: this is the chat whose list used to be replaced.
    await collect_search_results("1,2", str(tmp_path / "a"), confirm=True, search_code=cowbells)
    await collect_search_results("1,2", str(tmp_path / "b"), confirm=True, search_code=vocals)

    assert _names(tmp_path / "a") == ["cowbell_1.wav", "cowbell_2.wav"]
    assert _names(tmp_path / "b") == ["vocal_1.wav", "vocal_2.wav"]


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("code", ["", "  ", "zzzzz", "1"])
async def test_without_a_known_code_nothing_is_copied(code, move, confirm, library, tmp_path):
    """confirm=true on the first call skips the preview, so this has to hold there."""
    real = search_code(await search_samples("cowbell"))

    reply = await collect_search_results(
        "1", str(tmp_path / "dest"), move=move, confirm=confirm, search_code=code
    )

    assert reply.startswith("ERROR")
    assert "Nothing was copied or moved" in reply
    assert "search_samples" in reply
    assert not (tmp_path / "dest").exists()
    assert (library / "Perc" / "cowbell_1.wav").exists()
    # Offering the newest code would hand over another chat's list.
    assert real not in reply


@pytest.mark.asyncio
async def test_leaving_the_code_out_altogether_is_refused(library, tmp_path):
    await search_samples("cowbell")

    reply = await collect_search_results("1", str(tmp_path / "dest"), confirm=True)

    assert "No search code was given" in reply
    assert not (tmp_path / "dest").exists()


@pytest.mark.asyncio
async def test_another_search_finding_nothing_leaves_the_list_alone(library, tmp_path):
    code = search_code(await search_samples("cowbell"))
    empty = await search_samples("zzz_nothing_here")
    assert "Search code" not in empty

    await collect_search_results("1", str(tmp_path / "dest"), confirm=True, search_code=code)

    assert _names(tmp_path / "dest") == ["cowbell_1.wav"]


@pytest.mark.asyncio
async def test_the_preview_and_the_reply_name_the_search(library, tmp_path):
    code = search_code(await search_samples("cowbell"))
    await search_samples("vocal")

    for confirm in (False, True):
        text = await collect_search_results(
            "1", str(tmp_path / "dest"), confirm=confirm, search_code=code
        )
        assert "From: search for 'cowbell'\n" in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("make_list", "label"),
    [
        (lambda: search_samples("cowbell"), "search for 'cowbell'"),
        (lambda: search_samples_by_bpm("cowbell"), "tempo search for 'cowbell'"),
        (lambda: list_all_samples_in_folder("Perc"), "folder listing of 'Perc'"),
    ],
    ids=["search", "tempo search", "folder listing"],
)
async def test_every_kind_of_list_prints_a_code_that_gets_it_back(
    make_list, label, library, tmp_path
):
    code = search_code(await make_list())
    await search_samples("vocal")

    text = await collect_search_results(
        "1", str(tmp_path / "dest"), confirm=True, search_code=code
    )

    assert f"From: {label}\n" in text
    assert _names(tmp_path / "dest") == ["cowbell_1.wav"]


@pytest.mark.asyncio
async def test_a_tempo_range_is_part_of_the_name(tmp_path):
    folder = tmp_path / "library"
    folder.mkdir()
    (folder / "shaker_172_bpm.wav").write_text("not audio, but labelled")
    set_libraries({"Test Library": folder})

    code = search_code(await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178))

    assert get_saved_list(code).label == "tempo search for 'shaker' (170-178 BPM)"


@pytest.mark.asyncio
async def test_the_same_search_keeps_its_code_until_its_results_change(library, tmp_path):
    before = search_code(await search_samples("cowbell"))
    await search_samples("vocal")
    assert search_code(await search_samples("cowbell")) == before

    (library / "Perc" / "cowbell.wav").write_text("Perc/cowbell.wav")  # ranks first
    after = search_code(await search_samples("cowbell"))

    assert after != before
    await collect_search_results("1", str(tmp_path / "old"), confirm=True, search_code=before)
    await collect_search_results("1", str(tmp_path / "new"), confirm=True, search_code=after)
    assert _names(tmp_path / "old") == ["cowbell_1.wav"]
    assert _names(tmp_path / "new") == ["cowbell.wav"]


def test_a_list_printed_again_counts_as_the_newest():
    """Otherwise a search someone keeps coming back to would be dropped first."""
    kept = [("/a/kept.wav", "Test Library")]
    code = set_last_search_results(kept)
    for n in range(_shared.MAX_SAVED_LISTS - 1):
        set_last_search_results([(f"/a/{n}.wav", "Test Library")])
    assert set_last_search_results(kept) == code

    set_last_search_results([("/a/one more.wav", "Test Library")])

    assert get_saved_list(code).results == kept


def test_a_code_works_in_capitals_and_with_spaces_around_it():
    code = set_last_search_results([("/a/kick.wav", "Test Library")], "search for 'kick'")

    assert get_saved_list(f" {code.upper()} ").results == [("/a/kick.wav", "Test Library")]


def test_the_oldest_list_makes_way_once_enough_are_saved():
    codes = [
        set_last_search_results([(f"/a/{n}.wav", "Test Library")])
        for n in range(_shared.MAX_SAVED_LISTS + 1)
    ]

    assert get_saved_list(codes[0]) is None
    assert get_saved_list(codes[1]).results == [("/a/1.wav", "Test Library")]
    assert get_saved_list(codes[-1]) is not None
    assert len(_shared._saved_lists) == _shared.MAX_SAVED_LISTS


def test_a_code_in_use_is_never_handed_out_again(monkeypatch):
    letters = iter("bbbbb" + "bbbbb" + "ccccc")
    monkeypatch.setattr(_shared, "_saved_lists", {})
    monkeypatch.setattr(_shared.secrets, "choice", lambda _: next(letters))

    first = set_last_search_results([("/a/one.wav", "Test Library")])
    second = set_last_search_results([("/a/two.wav", "Test Library")])

    assert (first, second) == ("bbbbb", "ccccc")
    assert get_saved_list(first).results == [("/a/one.wav", "Test Library")]


def test_the_tool_description_says_the_code_is_needed():
    assert "search_code is REQUIRED" in collect_search_results.__doc__
