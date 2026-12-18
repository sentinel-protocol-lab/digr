"""What Digr does to a file when something is wrong, missing or different.

Covers folders passed as files, copies that fail part way, and files that
change while a batch is running. Everything here is made up, in temporary
folders.
"""

import errno
import os
import shutil
from pathlib import Path

import pytest

from digr.tools import _rename_log, _shared, organize
from digr.tools._shared import copy_or_move, set_libraries
from digr.tools.organize import (
    collect_search_results,
    copy_samples,
    rename_with_metadata,
    sort_samples,
)
from digr.tools.search import search_samples
from digr.tools.undo import undo_change
from tests.conftest import preview_code, preview_first, search_code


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


# ---------------------------------------------------------------------------
# A copy has its real name only when it is complete
# ---------------------------------------------------------------------------


@pytest.fixture
def two_drives(monkeypatch, library, tmp_path):
    """Make the library and the destination behave like two drives."""
    real = os.rename

    def rename(old, new, **options):
        if os.path.dirname(old) != os.path.dirname(new):
            raise OSError(errno.EXDEV, "another drive")
        return real(old, new, **options)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr("digr.tools._shared._no_replace_call", False)  # so the stand-in above is used


@pytest.fixture
def full_disk(monkeypatch):
    """Stop every copy after its first two characters."""
    real = shutil.copyfile

    def stop(src, dest, **options):
        with open(src) as whole, open(dest, "w") as part:
            part.write(whole.read(2))
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfile", stop)
    return lambda: monkeypatch.setattr(shutil, "copyfile", real)


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_a_copy_that_fails_leaves_nothing_behind(
    move, library, tmp_path, two_drives, full_disk
):
    before = _snapshot(library)
    request = [str(library / "snare.wav")], str(tmp_path / "dest")

    reply = await preview_first(copy_samples, *request, move=move)
    assert "0/1" in reply
    assert "No space left on device" in reply
    assert _snapshot(tmp_path / "dest") == {}
    assert _snapshot(library) == before

    full_disk()  # there is room again
    await preview_first(copy_samples, *request, move=move)
    assert _snapshot(tmp_path / "dest") == {"snare.wav": "SNARE"}


def test_a_half_made_copy_never_has_the_real_name(library, tmp_path, monkeypatch):
    seen = []
    real = shutil.copyfile

    def watch(src, dest, **options):
        seen.extend(p.name for p in (tmp_path / "dest").iterdir())
        return real(src, dest, **options)

    monkeypatch.setattr(shutil, "copyfile", watch)
    copy_or_move(library / "snare.wav", tmp_path / "dest")

    (name,) = seen
    assert name.startswith(".digr-") and len(name) == 12


def test_an_unfinished_copy_from_before_is_not_touched(library, tmp_path, monkeypatch):
    """It could be another copy that is still running."""
    _write(tmp_path / "dest" / ".digr-before", "EARLIER")
    names = iter([".digr-before", ".digr-mine00"])
    monkeypatch.setattr(_shared, "_temp_name", lambda: next(names))

    copy_or_move(library / "snare.wav", tmp_path / "dest")

    assert _snapshot(tmp_path / "dest") == {
        "snare.wav": "SNARE",
        ".digr-before": "EARLIER",
    }


@pytest.mark.parametrize("move", [False, True])
def test_a_name_taken_during_the_copy_is_not_replaced(
    move, library, tmp_path, two_drives, monkeypatch
):
    real = shutil.copyfile

    def slow(src, dest, **options):
        real(src, dest, **options)
        _write(tmp_path / "dest" / "snare.wav", "ARRIVED")

    monkeypatch.setattr(shutil, "copyfile", slow)
    with pytest.raises(FileExistsError, match="appeared in that folder during the copy"):
        copy_or_move(library / "snare.wav", tmp_path / "dest", move=move)

    assert _snapshot(tmp_path / "dest") == {"snare.wav": "ARRIVED"}
    assert (library / "snare.wav").read_text() == "SNARE"


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_a_file_saved_again_during_its_copy_is_left_as_it_is(
    move, library, tmp_path, two_drives, monkeypatch
):
    real = shutil.copyfile

    def slow(src, dest, **options):
        real(src, dest, **options)
        (library / "snare.wav").write_text("NEW VERSION")

    monkeypatch.setattr(shutil, "copyfile", slow)
    reply = await preview_first(
        copy_samples, [str(library / "snare.wav")], str(tmp_path / "dest"), move=move
    )

    assert "0/1" in reply
    assert "snare.wav: it changed while it was being copied" in reply
    assert (library / "snare.wav").read_text() == "NEW VERSION"
    assert _snapshot(tmp_path / "dest") == {}


def test_a_move_to_another_drive_keeps_the_date_and_removes_the_original(
    library, tmp_path, two_drives
):
    os.utime(library / "snare.wav", (1_000_000_000, 1_000_000_000))

    landed = copy_or_move(library / "snare.wav", tmp_path / "dest", move=True)

    assert landed.read_text() == "SNARE"
    assert int(landed.stat().st_mtime) == 1_000_000_000
    assert not (library / "snare.wav").exists()


@pytest.mark.asyncio
async def test_an_original_that_cannot_be_deleted_is_reported_in_both_places(
    library, tmp_path, two_drives, monkeypatch
):
    def refuse(path, **options):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "unlink", refuse)
    reply = await preview_first(
        copy_samples, [str(library / "snare.wav")], str(tmp_path / "dest"), move=True
    )

    assert "Moved 0/1" in reply
    assert f"copied to {tmp_path / 'dest' / 'snare.wav'}" in reply
    assert "now in both places (in use)" in reply
    assert (library / "snare.wav").read_text() == "SNARE"
    assert _snapshot(tmp_path / "dest") == {"snare.wav": "SNARE"}


def test_a_shortcut_moved_to_another_drive_stays_a_shortcut(library, tmp_path, two_drives):
    try:
        (library / "link.wav").symlink_to(library / "snare.wav")
    except OSError:
        pytest.skip("shortcuts are not allowed here")

    landed = copy_or_move(library / "link.wav", tmp_path / "dest", move=True)

    assert landed.is_symlink()
    assert landed.read_text() == "SNARE"
    assert not os.path.lexists(library / "link.wav")


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="macOS file locks")
def test_a_locked_file_can_be_copied(library, tmp_path):
    """The lock is copied too, and a locked file cannot be renamed."""
    locked = 2  # what Finder's Locked box sets
    source = library / "snare.wav"
    os.chflags(source, locked)
    try:
        copy_or_move(source, tmp_path / "dest")
        assert _snapshot(tmp_path / "dest") == {"snare.wav": "SNARE"}
    finally:
        for path in (source, *(tmp_path / "dest").iterdir()):
            os.chflags(path, 0)


@pytest.mark.skipif(os.name == "nt", reason="Windows limits the whole path")
def test_a_very_long_name_can_be_copied(library, tmp_path):
    name = "k" * 245 + ".wav"
    _write(library / name, "LONG")

    copy_or_move(library / name, tmp_path / "dest")

    assert _snapshot(tmp_path / "dest") == {name: "LONG"}


# ---------------------------------------------------------------------------
# Each file is checked again just before it is changed
# ---------------------------------------------------------------------------


def _after_each_rename(monkeypatch, happens):
    """Run ``happens`` each time a file has been renamed."""
    real = Path.rename

    def rename(self, target):
        landed = real(self, target)
        happens()
        return landed

    monkeypatch.setattr(Path, "rename", rename)


def _during_the_move(monkeypatch, first):
    """Run ``first`` in place of the first file's move; the rest are real."""
    real = organize.copy_or_move
    waiting = [first]

    def move(src, dest_dir, **options):
        if waiting:
            return waiting.pop()(lambda: real(src, dest_dir, **options))
        return real(src, dest_dir, **options)

    monkeypatch.setattr(organize, "copy_or_move", move)


@pytest.fixture
def pair(library):
    return [_write(library / "Pack" / f"{n}.wav", n.upper()) for n in ("a", "b")]


@pytest.mark.asyncio
async def test_a_file_replaced_during_a_move_is_left_where_it_is(
    pair, tmp_path, monkeypatch
):
    def slow(move):
        landed = move()
        pair[1].write_text("ANOTHER VERSION")
        return landed

    _during_the_move(monkeypatch, slow)
    reply = await preview_first(
        copy_samples, [str(p) for p in pair], str(tmp_path / "dest"), move=True
    )

    assert "Moved 1/2" in reply
    assert "b.wav: it changed after the preview, so it was left as it was" in reply
    assert pair[1].read_text() == "ANOTHER VERSION"
    assert _snapshot(tmp_path / "dest") == {"a.wav": "A"}


@pytest.mark.asyncio
async def test_a_file_replaced_during_a_rename_keeps_its_name(pair, monkeypatch):
    _after_each_rename(monkeypatch, lambda: pair[1].write_text("ANOTHER VERSION"))

    reply = await preview_first(rename_with_metadata, [str(p) for p in pair], prefix="new")

    assert "Renamed 1/2" in reply
    assert "b.wav: it changed after the preview" in reply
    assert _snapshot(pair[0].parent) == {"new_a.wav": "A", "b.wav": "ANOTHER VERSION"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed, reason",
    [("b.wav", "cannot restore, b.wav already exists"), ("new_b.wav", "it changed after")],
)
async def test_undo_checks_each_file_again_and_can_be_retried(
    changed, reason, pair, monkeypatch
):
    """The old name is taken, or the file itself replaced, part way through."""
    folder = pair[0].parent
    await preview_first(rename_with_metadata, [str(p) for p in pair], prefix="new")
    expected = {"a.wav": "A", "new_b.wav": "B", changed: "ARRIVED"}

    with monkeypatch.context() as patched:
        _after_each_rename(patched, lambda: (folder / changed).write_text("ARRIVED"))
        reply = await preview_first(undo_change)

    assert "Restored 1/2" in reply
    assert f"new_b.wav: {reason}" in reply
    assert _snapshot(folder) == expected

    (folder / "b.wav").unlink(missing_ok=True)
    assert "Restored 1/1" in await preview_first(undo_change)
    assert (folder / "b.wav").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second, said",
    [
        ("ONE", "kick.wav: left where it was. The preview expected kick.wav in that folder"),
        ("TWO", "Saved under the new name the preview showed (1):\n  - kick.wav -> kick (B).wav"),
    ],
)
async def test_the_reply_is_true_when_an_earlier_file_never_arrived(
    second, said, library, tmp_path, monkeypatch
):
    """The preview counts on the first kick.wav being there by then."""
    files = [
        _write(library / "A" / "kick.wav", "ONE"),
        _write(library / "B" / "kick.wav", second),
    ]

    def fail(move):
        raise PermissionError("in use")

    _during_the_move(monkeypatch, fail)
    reply = await preview_first(
        copy_samples, [str(f) for f in files], str(tmp_path / "dest"), move=True
    )

    assert said in reply
    assert "because a different file has that name" not in reply
    assert "same contents as kick.wav in that folder" not in reply
    assert files[0].read_text() == "ONE"
    assert files[1].exists() is (second == "ONE")


@pytest.mark.asyncio
async def test_a_destination_shortcut_pointed_elsewhere_needs_a_new_preview(
    pair, tmp_path
):
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
    link = tmp_path / "dest"
    try:
        link.symlink_to(tmp_path / "one", target_is_directory=True)
    except OSError:
        pytest.skip("shortcuts are not allowed here")
    request = [str(p) for p in pair], str(link)
    preview = await copy_samples(*request, move=True)

    link.unlink()
    link.symlink_to(tmp_path / "two", target_is_directory=True)
    reply = await copy_samples(
        *request, move=True, confirm=True, preview_code=preview_code(preview)
    )

    assert reply.startswith("NOT DONE: nothing was moved")
    assert not list((tmp_path / "two").iterdir())


# ---------------------------------------------------------------------------
# The reply leaves nothing out
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_rename_that_cannot_be_undone_says_so(pair, monkeypatch):
    def refuse(batches):
        raise PermissionError("read-only")

    await preview_first(rename_with_metadata, str(pair[0]), prefix="one")
    monkeypatch.setattr(_rename_log, "_write_batches", refuse)
    reply = await preview_first(rename_with_metadata, str(pair[1]), prefix="two")

    assert reply.startswith("NOT DONE: nothing was renamed")
    assert "the undo history" in reply and "could not be saved (read-only)" in reply
    assert "To reverse this" not in reply
    assert pair[1].read_text() == "B"
    assert not pair[1].with_name("two_b.wav").exists()


@pytest.mark.asyncio
async def test_a_rename_that_can_be_undone_points_to_undo(pair):
    reply = await preview_first(rename_with_metadata, str(pair[0]), prefix="new")

    assert "To reverse this, call undo_change()." in reply
    assert "cannot reverse" not in reply


@pytest.mark.asyncio
async def test_the_rename_preview_counts_only_what_it_would_rename(pair):
    paths = [*map(str, pair), str(pair[0].with_name("gone.wav"))]

    preview = await rename_with_metadata(paths, prefix="new")

    assert "Renaming 2 file(s)" in preview
    assert "to rename these 2 files." in preview


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_the_reply_names_numbers_that_were_not_in_the_list(move, pair, tmp_path):
    """A copy can run without a preview, so the reply may be all there is."""
    code = search_code(await search_samples("pack"))
    reply = await preview_first(
        collect_search_results, "1,7,9", str(tmp_path / "dest"), move=move, search_code=code
    )

    assert "1/1 file(s)" in reply
    assert "Invalid result numbers (skipped): 7, 9" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("move", [False, True])
async def test_missing_files_are_named_beforehand_and_counted_afterwards(
    move, pair, tmp_path
):
    gone = pair[0].with_name("gone.wav")
    request = [str(pair[0]), str(gone)], str(tmp_path / "dest")

    preview = await copy_samples(*request, move=move)
    reply = await preview_first(copy_samples, *request, move=move)

    assert f"1 file(s) not found (will be skipped):\n  - {gone}" in preview
    assert "Skipped 1 missing file(s)" in reply


@pytest.mark.asyncio
async def test_a_sort_counts_what_arrived_and_not_what_was_planned(
    library, tmp_path, monkeypatch
):
    for name in ("kick_a.wav", "kick_b.wav"):
        _write(library / "Pack" / name, name)

    def fail(move):
        raise PermissionError("in use")

    _during_the_move(monkeypatch, fail)
    reply = await preview_first(sort_samples, "pack", str(tmp_path / "dest"), move=True)

    assert "Moved 1/2" in reply
    assert "Kicks/: 1 files" in reply


@pytest.mark.asyncio
async def test_a_broken_shortcut_that_appears_during_a_move_is_not_replaced(
    pair, tmp_path, monkeypatch
):
    target = tmp_path / "dest" / "b.wav"

    def slow(move):
        landed = move()
        try:
            target.symlink_to(tmp_path / "nowhere.wav")
        except OSError:
            pytest.skip("shortcuts are not allowed here")
        return landed

    _during_the_move(monkeypatch, slow)
    reply = await preview_first(
        copy_samples, [str(p) for p in pair], str(tmp_path / "dest"), move=True
    )

    assert "b.wav appeared in that folder after the preview" in reply
    assert target.is_symlink()
    assert pair[1].read_text() == "B"


@pytest.mark.asyncio
async def test_an_undo_that_fails_can_be_retried(pair, monkeypatch):
    await preview_first(rename_with_metadata, [str(p) for p in pair], prefix="new")

    def refuse(self, target):
        raise PermissionError("in use")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "rename", refuse)
        assert "Restored 0/2" in await preview_first(undo_change)

    assert "Restored 2/2" in await preview_first(undo_change)
    assert _snapshot(pair[0].parent) == {"a.wav": "A", "b.wav": "B"}
