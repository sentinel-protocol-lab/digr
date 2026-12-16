"""Where copies and moves are allowed to land.

The four tools that copy or move files take a destination typed by the caller.
Taken literally, "Brass sketch" lands in whatever folder the server happens to
be running from, and "~/Music/x" makes a folder literally called "~". These
tests pin the rule: "~" is the home folder, and anything that is not a full
path is refused, in the preview and on confirm, before a single file is written.

Everything here runs in throwaway folders: the working folder and the home
folder are both redirected into the test's temp dir.
"""

import os

import pytest

from digr.tools._shared import check_destination, set_last_search_results
from digr.tools.organize import (
    collect_samples,
    collect_search_results,
    copy_samples,
    sort_samples,
)
from digr.tools.search import search_samples
from tests.conftest import search_code

TOOLS = ["collect_samples", "copy_samples", "collect_search_results", "sort_samples"]


@pytest.fixture
def places(tmp_path, monkeypatch):
    """An empty working folder and an empty home folder. Both sit inside the
    test's temp dir next to the library's own folders, and both start empty, so
    anything found in them was put there by the tool."""
    cwd = tmp_path / "running_from"
    home = tmp_path / "home"
    cwd.mkdir()
    home.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows reads this one
    return cwd, home


async def _run(tool, sample_dir, destination, confirm):
    kick = str(sample_dir / "Drums" / "Kicks" / "kick_808.wav")
    if tool == "collect_samples":
        return await collect_samples("kick", destination, max_results=5, confirm=confirm)
    if tool == "copy_samples":
        return await copy_samples([kick], destination, confirm=confirm)
    if tool == "collect_search_results":
        code = search_code(await search_samples("kick", max_results=5))
        return await collect_search_results(
            "1,2", destination, confirm=confirm, search_code=code
        )
    return await sort_samples(
        "kick", destination, categories="Kicks,Other", max_results=5, confirm=confirm
    )


def _files_under(folder):
    return [p for p in folder.rglob("*") if p.is_file()]


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("destination", ["Brass sketch", "sub/folder", "./here", ""])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_destination_that_is_not_a_full_path_is_refused(
    tool, destination, confirm, mock_libraries, sample_dir, places
):
    """Preview and confirm both refuse, ask where the files should go, and write
    nothing -- not into the working folder, not into home."""
    cwd, home = places

    result = await _run(tool, sample_dir, destination, confirm)

    assert result.startswith("ERROR")
    assert "full path" in result
    assert "Ask where the files should go" in result
    assert list(cwd.iterdir()) == []
    assert list(home.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_tilde_destination_means_the_home_folder(
    tool, mock_libraries, sample_dir, places
):
    """The preview names the real folder, and confirm writes there -- not into
    a folder literally called "~" under the working folder."""
    cwd, home = places
    target = home / "Brass sketch"

    preview = await _run(tool, sample_dir, "~/Brass sketch", confirm=False)
    assert "PREVIEW" in preview
    assert str(target) in preview
    assert _files_under(home) == []

    await _run(tool, sample_dir, "~/Brass sketch", confirm=True)

    assert _files_under(target) != []
    assert list(cwd.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
async def test_a_tilde_with_a_name_is_refused_not_an_error(
    confirm, mock_libraries, sample_dir, places
):
    """"~Brass sketch" reads as "the home folder of a user called Brass sketch".
    Looking that user up either fails or invents a place nobody asked for."""
    result = await _run("copy_samples", sample_dir, "~Brass sketch", confirm)

    assert result.startswith("ERROR")
    assert "full path" in result


def test_a_tilde_alone_is_the_home_folder(places):
    _, home = places
    assert check_destination("~") == (home, "")


@pytest.mark.skipif(os.sep != "\\", reason="only Windows separates folders with a backslash")
def test_a_tilde_with_a_backslash_is_the_home_folder_on_windows(places):
    _, home = places
    assert check_destination("~\\Brass sketch") == (home / "Brass sketch", "")


@pytest.mark.skipif(os.name == "nt", reason="Windows does not read HOME")
@pytest.mark.parametrize("home_setting", ["", "/"])
def test_a_missing_home_folder_is_refused(home_setting, monkeypatch):
    """With no home folder, "~/Brass" would come out as "/Brass", at the top of
    the disk."""
    monkeypatch.setenv("HOME", home_setting)

    path, error = check_destination("~/Brass sketch")

    assert path is None
    assert "home folder" in error


def test_the_home_folder_lookup_failing_is_refused(monkeypatch):
    """expanduser hands "~" straight back when it cannot find a home folder."""
    monkeypatch.setattr(os.path, "expanduser", lambda path: path)

    path, error = check_destination("~/Brass sketch")

    assert path is None
    assert "home folder" in error


@pytest.mark.asyncio
async def test_going_up_a_folder_is_shown_as_the_place_it_lands(
    mock_libraries, sample_dir, places
):
    _, home = places
    target = home.parent / "beside home"

    preview = await _run("copy_samples", sample_dir, "~/../beside home", confirm=False)
    assert str(target) in preview
    assert ".." not in preview

    await _run("copy_samples", sample_dir, "~/../beside home", confirm=True)
    assert (target / "kick_808.wav").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_destination_that_is_a_file_is_refused(
    tool, confirm, mock_libraries, sample_dir, places
):
    _, home = places
    in_the_way = home / "notes.txt"
    in_the_way.write_bytes(b"NOTES")

    result = await _run(tool, sample_dir, str(in_the_way), confirm)

    assert result.startswith("ERROR")
    assert "is a file, not a folder" in result
    assert in_the_way.read_bytes() == b"NOTES"


def test_spaces_around_a_destination_are_ignored(places):
    _, home = places
    assert check_destination("  ~/Brass sketch  ") == (home / "Brass sketch", "")
    assert "'Brass sketch'" in check_destination("  Brass sketch  ")[1]


def test_the_refusal_gives_an_example_that_works_on_each_system():
    """A path like /Users/name/Music has no drive letter, so Windows would
    refuse the very example it was offered."""
    error = check_destination("Brass sketch")[1]

    assert "~/Music/" in error
    assert "C:\\Users\\name\\Music\\" in error
    assert "/Users/" not in error


@pytest.mark.parametrize(
    "tool", [collect_samples, copy_samples, collect_search_results, sort_samples]
)
def test_each_tool_description_states_the_full_path_rule(tool):
    assert "full folder path" in tool.__doc__


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
async def test_a_missing_search_is_mentioned_before_the_destination(confirm):
    """Result numbers mean nothing until there is a search, so that is the first
    thing to put right, whatever the destination looks like."""
    set_last_search_results([])

    result = await collect_search_results("1", "Brass sketch", confirm=confirm)

    assert "search_samples" in result
    assert "full path" not in result
