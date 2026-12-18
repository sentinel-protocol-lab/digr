"""The one history behind every undo.

It is written before anything changes, never half-written, never replaced
when it can't be read, and it reads what older versions of Digr wrote.
Everything here is made up, in temporary folders; conftest points the
history at a temporary settings folder.
"""

import json
import os

import pytest

from digr.tools import _rename_log
from digr.tools._rename_log import (
    FILE_RENAME,
    HistoryError,
    begin_change,
    finish_change,
    history_path,
    read_batches,
)
from digr.tools.organize import rename_with_metadata
from digr.tools.undo import undo_change
from tests.conftest import preview_first


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.mark.asyncio
async def test_a_rename_records_its_kind_and_an_id(tmp_path):
    kick = _write(tmp_path / "kick.wav", "KICK")

    await preview_first(rename_with_metadata, str(kick), prefix="p")

    (change,) = read_batches()
    written = json.loads(history_path().read_text())
    assert written["kind"] == FILE_RENAME
    assert written["id"] == change["id"] and len(written["id"]) == 6
    assert change["renames"] == [{"from": str(kick), "to": str(tmp_path / "p_kick.wav")}]


@pytest.mark.asyncio
async def test_a_line_written_by_an_older_digr_still_undoes(tmp_path):
    """Lines from before kinds and ids existed have neither."""
    _write(tmp_path / "p_kick.wav", "KICK")
    old = {
        "timestamp": "2026-11-01T10:00:00+00:00",
        "renames": [{"from": str(tmp_path / "kick.wav"), "to": str(tmp_path / "p_kick.wav")}],
    }
    history_path().parent.mkdir(parents=True, exist_ok=True)
    history_path().write_text(json.dumps(old) + "\n")

    reply = await preview_first(undo_change)

    assert "Restored 1/1" in reply
    assert (tmp_path / "kick.wav").read_text() == "KICK"


@pytest.mark.asyncio
async def test_a_kind_this_digr_does_not_know_is_never_undone(tmp_path):
    _write(tmp_path / "new.wav", "NEW")
    future = {
        "id": "zzzzzz",
        "kind": "something newer",
        "timestamp": "2027-01-01T10:00:00+00:00",
        "renames": [{"from": str(tmp_path / "old.wav"), "to": str(tmp_path / "new.wav")}],
    }
    history_path().parent.mkdir(parents=True, exist_ok=True)
    history_path().write_text(json.dumps(future) + "\n")

    reply = await preview_first(undo_change)

    assert "No renames or moves to undo" in reply
    assert (tmp_path / "new.wav").exists()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="file permissions work differently on Windows")
async def test_a_history_that_cannot_be_read_is_never_replaced(tmp_path):
    """Replacing it would lose every earlier change. The rename waits instead."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("the administrator can read any file")
    first = _write(tmp_path / "one.wav", "ONE")
    await preview_first(rename_with_metadata, str(first), prefix="p")
    before = history_path().read_bytes()
    second = _write(tmp_path / "two.wav", "TWO")

    history_path().chmod(0)
    try:
        reply = await preview_first(rename_with_metadata, str(second), prefix="p")
    finally:
        history_path().chmod(0o644)

    assert reply.startswith("NOT DONE: nothing was renamed")
    assert "could not be read" in reply
    assert second.read_text() == "TWO"
    assert history_path().read_bytes() == before


def test_a_path_with_unusual_characters_is_stored_and_read_back():
    """A name that is not valid text, as Linux allows, must still be recorded."""
    odd = "/samples/kick\udcff.wav"

    change_id = begin_change(FILE_RENAME, [(odd, "/samples/p_kick.wav")])

    (change,) = read_batches()
    assert change["id"] == change_id
    assert change["renames"][0]["from"] == odd
    # Escaped, so the file itself is plain text any program can read.
    assert "kick\\udcff.wav" in history_path().read_text(errors="replace")


def test_the_history_is_never_half_written(monkeypatch):
    """A full disk part way through leaves the history as it was."""
    begin_change(FILE_RENAME, [("/a/one.wav", "/a/p_one.wav")])
    before = history_path().read_text()
    real_open = open

    def half(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        if "w" in mode or "x" in mode or "a" in mode:
            real_write = handle.write

            def write(text):
                real_write(text[: len(text) // 2])
                raise OSError(28, "No space left on device")

            handle.write = write
        return handle

    monkeypatch.setattr(_rename_log, "open", half, raising=False)
    with pytest.raises(HistoryError, match="No space left"):
        begin_change(FILE_RENAME, [("/a/two.wav", "/a/p_two.wav")])

    assert history_path().read_text() == before
    assert sorted(p.name for p in history_path().parent.iterdir()) == sorted([history_path().name, "rename_history.lock"])


def test_a_line_that_is_not_a_change_is_kept_when_the_history_is_rewritten():
    history_path().parent.mkdir(parents=True, exist_ok=True)
    history_path().write_text("not json at all\n")

    change_id = begin_change(FILE_RENAME, [("/a/one.wav", "/a/p_one.wav")])
    finish_change(change_id, [])

    assert history_path().read_text() == "not json at all\n"


def test_finishing_keeps_only_what_happened():
    change_id = begin_change(
        FILE_RENAME, [("/a/one.wav", "/a/p_one.wav"), ("/a/two.wav", "/a/p_two.wav")]
    )

    assert finish_change(change_id, [("/a/one.wav", "/a/p_one.wav")])

    (change,) = read_batches()
    assert change["renames"] == [{"from": "/a/one.wav", "to": "/a/p_one.wav"}]
