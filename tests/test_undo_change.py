"""undo_change: pick a recent change from a list and put it back.

Everything here is made up, in temporary folders; conftest points the history
at a temporary settings folder.
"""

import os

import pytest

from digr.tools._rename_log import read_batches
from digr.tools.organize import rename_with_metadata
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


async def _rename(path, prefix):
    await preview_first(rename_with_metadata, str(path), prefix=prefix)
    return path.with_name(f"{prefix}_{path.name}")


@pytest.mark.asyncio
async def test_the_preview_lists_changes_newest_first(tmp_path):
    await _rename(_write(tmp_path / "one.wav", "1"), "a")
    await _rename(_write(tmp_path / "two.wav", "2"), "b")

    preview = await undo_change()

    newest = preview.index("1. ")
    older = preview.index("2. ")
    assert newest < older
    assert "two.wav -> b_two.wav  <- this one" in preview
    assert "one.wav -> a_one.wav\n" in preview


@pytest.mark.asyncio
async def test_an_older_change_can_be_picked_and_the_newer_one_is_left(tmp_path):
    await _rename(_write(tmp_path / "one.wav", "1"), "a")
    await _rename(_write(tmp_path / "two.wav", "2"), "b")

    reply = await preview_first(undo_change, change=2)

    assert "Restored 1/1" in reply
    assert (tmp_path / "one.wav").read_text() == "1"
    assert (tmp_path / "b_two.wav").read_text() == "2"
    (left,) = read_batches()
    assert left["renames"][0]["to"].endswith("b_two.wav")


@pytest.mark.asyncio
async def test_an_older_change_a_newer_one_overlaps_is_refused_and_named(tmp_path):
    renamed = await _rename(_write(tmp_path / "one.wav", "1"), "a")
    await _rename(_write(tmp_path / "other.wav", "O"), "c")
    await _rename(renamed, "b")  # b_a_one.wav, from the first change's new name
    before = sorted(p.name for p in tmp_path.iterdir())

    preview = await undo_change(change=3)
    reply = await undo_change(change=3, confirm=True, preview_code=preview_code(preview))

    for text in (preview, reply):
        assert "change 3 can't be undone yet, because change(s) 1 touched" in text
    assert preview_code(preview) == ""
    assert sorted(p.name for p in tmp_path.iterdir()) == before


@pytest.mark.asyncio
async def test_a_number_that_is_not_in_the_list_is_refused(tmp_path):
    await _rename(_write(tmp_path / "one.wav", "1"), "a")

    reply = await undo_change(change=4)

    assert "There is no change number 4. The list has 1" in reply
    assert (tmp_path / "a_one.wav").exists()


@pytest.mark.asyncio
async def test_a_code_for_one_change_does_not_undo_another(tmp_path):
    await _rename(_write(tmp_path / "one.wav", "1"), "a")
    await _rename(_write(tmp_path / "two.wav", "2"), "b")
    code = preview_code(await undo_change(change=2))

    reply = await undo_change(change=1, confirm=True, preview_code=code)

    assert reply.startswith("NOT DONE")
    assert (tmp_path / "b_two.wav").exists() and (tmp_path / "a_one.wav").exists()


@pytest.mark.asyncio
async def test_a_file_and_a_shortcut_to_it_come_back_in_one_undo(tmp_path):
    kick = _write(tmp_path / "kick.wav", "KICK")
    link = tmp_path / "link.wav"
    try:
        link.symlink_to("kick.wav")
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")
    await preview_first(rename_with_metadata, [str(kick), str(link)], prefix="p")

    reply = await preview_first(undo_change)

    assert "Restored 2/2" in reply
    assert link.is_symlink() and link.read_text() == "KICK"
    assert read_batches() == []


@pytest.mark.asyncio
async def test_a_missing_file_never_blocks_undo(tmp_path):
    """Its entry goes with the yes, so the change before it can be reached."""
    await _rename(_write(tmp_path / "one.wav", "1"), "a")
    gone = await _rename(_write(tmp_path / "two.wav", "2"), "b")
    gone.unlink()

    preview = await undo_change()
    reply = await undo_change(confirm=True, preview_code=preview_code(preview))

    assert "can't be restored and will be removed from the history" in preview
    assert "Removed from the history (1)" in reply
    (left,) = read_batches()
    assert left["renames"][0]["to"].endswith("a_one.wav")
    await preview_first(undo_change)
    assert (tmp_path / "one.wav").read_text() == "1"


@pytest.mark.asyncio
async def test_a_taken_name_stays_for_a_retry_while_a_missing_file_goes(tmp_path):
    one, two = _write(tmp_path / "one.wav", "1"), _write(tmp_path / "two.wav", "2")
    await preview_first(rename_with_metadata, [str(one), str(two)], prefix="p")
    (tmp_path / "p_one.wav").unlink()
    _write(tmp_path / "two.wav", "SOMETHING ELSE")

    await preview_first(undo_change)

    (left,) = read_batches()
    assert [pair["to"] for pair in left["renames"]] == [str(tmp_path / "p_two.wav")]
    assert (tmp_path / "two.wav").read_text() == "SOMETHING ELSE"


@pytest.mark.asyncio
async def test_a_broken_shortcut_on_the_old_name_counts_as_taken_at_the_last_moment(
    tmp_path, monkeypatch
):
    """Item 61: the check made just before each file is put back."""
    kick = await _rename(_write(tmp_path / "kick.wav", "KICK"), "p")
    preview = await undo_change()
    try:
        (tmp_path / "kick.wav").symlink_to(tmp_path / "gone.wav")
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")
    monkeypatch.setattr(os.path, "lexists", _lexists_once_blind(tmp_path / "kick.wav"))

    reply = await undo_change(confirm=True, preview_code=preview_code(preview))

    assert "cannot restore, kick.wav already exists" in reply
    assert (tmp_path / "kick.wav").is_symlink()
    assert kick.read_text() == "KICK"


def _lexists_once_blind(path):
    """Miss ``path`` the first time it is asked about, as if it appeared just after."""
    real = os.path.lexists
    asked = []

    def lexists(p):
        if os.fspath(p) == os.fspath(path) and not asked:
            asked.append(p)
            return False
        return real(p)

    return lexists
