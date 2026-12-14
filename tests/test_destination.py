"""Where copies and moves are allowed to land.

The four tools that copy or move files take a destination typed by the caller.
A name that is not a full path used to be taken literally, which meant "Brass
sketch" landed in whatever folder the server happened to be running from, and
"~/Music/x" made a folder literally called "~". These tests pin the rule: "~"
is the home folder, and anything that is not a full path is refused, in the
preview and on confirm, before a single file is written.

Everything here runs in throwaway folders: the working folder and the home
folder are both redirected into the test's temp dir.
"""

import pytest

from digr.tools.organize import (
    collect_samples,
    collect_search_results,
    copy_samples,
    sort_samples,
)
from digr.tools.search import search_samples

TOOLS = ["collect_samples", "copy_samples", "collect_search_results", "sort_samples"]


@pytest.fixture
def places(tmp_path, monkeypatch):
    """An empty working folder and an empty home folder, kept apart from the
    library so any stray file is easy to spot."""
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
        await search_samples("kick", max_results=5)
        return await collect_search_results("1,2", destination, confirm=confirm)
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
    """Preview and confirm both refuse, say where the files would have gone
    wrong, and write nothing -- not into the working folder, not into home."""
    cwd, home = places

    result = await _run(tool, sample_dir, destination, confirm)

    assert result.startswith("ERROR")
    assert "full path" in result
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
