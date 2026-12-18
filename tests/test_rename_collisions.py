"""rename_with_metadata never replaces a file that already has the new name.

On macOS and Linux a plain rename silently swaps the old file out when the new
name is taken, and the rename log cannot bring it back. So a taken name means
"skip and say so", checked in the preview and again just before each rename,
because audio analysis can take long enough for the folder to change.

Every file here is a few bytes in a temp folder, with distinct contents so a
silent replacement shows up as the wrong bytes under the name, not only as a
missing file.
"""

import os
import unicodedata
from types import SimpleNamespace

import numpy as np
import pytest

from digr.tools import _audio_analysis
from digr.tools._query import SOURCE_DETECTED
from digr.tools.organize import _listing_key, rename_with_metadata
from digr.tools.undo import undo_change
from tests.conftest import preview_first


def _write(folder, name: str, content: bytes):
    path = folder / name
    path.write_bytes(content)
    return path


@pytest.mark.asyncio
async def test_a_taken_name_is_skipped_in_the_preview(tmp_path):
    kick = _write(tmp_path, "kick.wav", b"KICK")
    _write(tmp_path, "drums_kick.wav", b"OLD")

    preview = await rename_with_metadata(str(kick), prefix="drums", confirm=False)

    assert "drums_kick.wav already exists" in preview
    assert "SKIPPED" in preview


@pytest.mark.asyncio
async def test_a_taken_name_is_never_replaced_on_confirm(tmp_path):
    kick = _write(tmp_path, "kick.wav", b"KICK")
    other = _write(tmp_path, "drums_kick.wav", b"OLD")

    result = await preview_first(rename_with_metadata, str(kick), prefix="drums")

    assert other.read_bytes() == b"OLD"
    assert kick.read_bytes() == b"KICK"
    assert "Renamed 0/" in result
    assert "drums_kick.wav already exists" in result


@pytest.mark.asyncio
async def test_a_name_taken_by_another_file_in_the_batch_is_not_replaced(tmp_path):
    """x.wav would become p_x.wav, which is the name of the second file in the
    batch. The second file is about to move on, but the folder looks the same
    to the preview as it does to the rename, so the first is skipped and the
    second file's bytes survive."""
    first = _write(tmp_path, "x.wav", b"FIRST")
    second = _write(tmp_path, "p_x.wav", b"SECOND")

    await preview_first(rename_with_metadata, [str(first), str(second)], prefix="p")

    assert first.read_bytes() == b"FIRST"
    assert (tmp_path / "p_p_x.wav").read_bytes() == b"SECOND"
    assert not second.exists()


def _same_path(folder, path):
    return path


def _other_capitals(folder, path):
    return folder / "BJÖRK.WAV"


def _other_accent_encoding(folder, path):
    return folder / unicodedata.normalize("NFD", path.name)


def _through_a_folder_shortcut(folder, path):
    link = folder / "shortcut"
    try:
        link.symlink_to(folder, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")
    return link / path.name


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "respell",
    [_same_path, _other_capitals, _other_accent_encoding, _through_a_folder_shortcut],
)
async def test_a_file_listed_twice_is_counted_once(respell, tmp_path):
    """However the second listing is spelled, it is the same file, so it is one
    rename and not a file that was left out."""
    path = _write(tmp_path, unicodedata.normalize("NFC", "björk.wav"), b"ONLY")
    again = respell(tmp_path, path)
    if not again.exists():
        pytest.skip("this disk treats the two spellings as different files")
    both = [str(path), str(again)]

    preview = await rename_with_metadata(both, prefix="p", confirm=False)
    result = await preview_first(rename_with_metadata, both, prefix="p")

    assert "rename these 1 files" in preview
    assert "SKIPPED" not in preview
    assert "Renamed 1/1" in result
    assert "Not renamed" not in result
    for reply in (preview, result):
        assert f"Listed more than once, counted once: {again.name}" in reply
    assert (tmp_path / f"p_{path.name}").read_bytes() == b"ONLY"


@pytest.mark.asyncio
async def test_the_same_name_in_two_folders_is_two_files(tmp_path):
    paths = []
    for folder in ("A", "B"):
        (tmp_path / folder).mkdir()
        paths.append(_write(tmp_path / folder, "kick.wav", folder.encode()))

    result = await preview_first(rename_with_metadata, [str(p) for p in paths], prefix="p")

    assert "Renamed 2/2" in result
    assert (tmp_path / "A" / "p_kick.wav").read_bytes() == b"A"
    assert (tmp_path / "B" / "p_kick.wav").read_bytes() == b"B"


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["hard link", "shortcut"])
async def test_two_names_for_one_recording_are_two_renames(link, tmp_path):
    """A linked copy or a shortcut shares its contents with another file but has
    a name of its own, and the name is what is being changed."""
    kick = _write(tmp_path, "kick.wav", b"KICK")
    alias = tmp_path / "alias.wav"
    try:
        alias.hardlink_to(kick) if link == "hard link" else alias.symlink_to(kick)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating links here")

    result = await preview_first(rename_with_metadata, [str(kick), str(alias)], prefix="p")

    assert "Renamed 2/2" in result
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p_alias.wav", "p_kick.wav"]


def test_disks_without_file_numbers_fall_back_to_the_path(tmp_path, monkeypatch):
    (tmp_path / "A").mkdir()
    (tmp_path / "B").mkdir()
    with monkeypatch.context() as patched:
        for lookup in ("lstat", "stat"):
            patched.setattr(os, lookup, lambda path: SimpleNamespace(st_dev=1, st_ino=0))
        first = _listing_key(tmp_path / "A" / "kick.wav")
        second = _listing_key(tmp_path / "B" / "kick.wav")
        again = _listing_key(tmp_path / "A" / "kick.wav")

    assert first == again
    assert first != second


@pytest.mark.asyncio
async def test_two_files_heading_for_one_name_are_told_apart_in_the_preview(
    tmp_path, monkeypatch
):
    """a.wav gains a tempo and a key; a_120bpm.wav already states its tempo and
    gains only the key. Both come out as a_120bpm_C.wav."""
    first = _write(tmp_path, "a.wav", b"FIRST")
    second = _write(tmp_path, "a_120bpm.wav", b"SECOND")
    monkeypatch.setattr(
        _audio_analysis, "load_audio", lambda path, duration=30: (np.zeros(10), 22050)
    )
    monkeypatch.setattr(
        _audio_analysis,
        "detect_tempo_with_hint",
        lambda y, sr=22050, filename="": SimpleNamespace(tempo=120.0, source=SOURCE_DETECTED),
    )
    monkeypatch.setattr(
        _audio_analysis,
        "detect_key_with_hint",
        lambda y, sr=22050, filename="": SimpleNamespace(pitch=0, source=SOURCE_DETECTED),
    )
    both = [str(first), str(second)]

    preview = await rename_with_metadata(both, include_bpm=True, include_key=True)
    result = await preview_first(rename_with_metadata, both, include_bpm=True, include_key=True)

    assert "a_120bpm_C.wav is already the new name of a.wav" in preview
    assert "a_120bpm_C.wav is already the new name of a.wav" in result
    assert (tmp_path / "a_120bpm_C.wav").read_bytes() == b"FIRST"
    assert second.read_bytes() == b"SECOND"


@pytest.mark.asyncio
async def test_the_reply_accounts_for_every_file(tmp_path, monkeypatch):
    """Renamed, name taken, missing, unreadable and already labelled: each file
    is either counted as renamed or listed with its reason."""
    names = ["good.wav", "taken.wav", "broken.wav", "loop_120bpm.wav"]
    paths = [_write(tmp_path, name, name.encode()) for name in names]
    _write(tmp_path, "taken_120bpm.wav", b"OLD")

    def load(path, duration=30):
        if path.endswith("broken.wav"):
            raise ValueError("not audio")
        return np.zeros(10), 22050

    monkeypatch.setattr(_audio_analysis, "load_audio", load)
    monkeypatch.setattr(
        _audio_analysis,
        "detect_tempo_with_hint",
        lambda y, sr=22050, filename="": SimpleNamespace(tempo=120.0, source=SOURCE_DETECTED),
    )

    result = await preview_first(
        rename_with_metadata,
        [str(p) for p in paths] + [str(tmp_path / "gone.wav")],
        include_bpm=True,
    )

    assert "Renamed 1/5" in result
    assert "Not renamed (4):" in result
    assert "taken.wav: taken_120bpm.wav already exists" in result
    assert "broken.wav: ANALYSIS ERROR: not audio" in result
    assert "loop_120bpm.wav: 120bpm already labelled" in result
    assert "gone.wav: FILE NOT FOUND" in result


@pytest.mark.asyncio
async def test_a_batch_that_renamed_nothing_says_there_is_nothing_new_to_undo(tmp_path):
    """Undo would offer an older batch, so the reply heads off that mix-up."""
    kick = _write(tmp_path, "kick.wav", b"KICK")
    _write(tmp_path, "p_kick.wav", b"OLD")

    nothing = await preview_first(rename_with_metadata, str(kick), prefix="p")
    something = await preview_first(rename_with_metadata, str(kick), prefix="q")

    assert "Nothing was renamed, so there is nothing new to undo." in nothing
    assert "nothing new to undo" not in something


@pytest.mark.asyncio
async def test_undo_works_from_another_folder_after_a_relative_path(tmp_path, monkeypatch):
    here, elsewhere = tmp_path / "here", tmp_path / "elsewhere"
    here.mkdir()
    elsewhere.mkdir()
    _write(here, "kick.wav", b"KICK")

    monkeypatch.chdir(here)
    await preview_first(rename_with_metadata, "kick.wav", prefix="p")
    monkeypatch.chdir(elsewhere)
    await preview_first(undo_change)

    assert (here / "kick.wav").read_bytes() == b"KICK"


@pytest.mark.asyncio
async def test_a_name_taken_after_the_preview_stage_is_still_not_replaced(
    tmp_path, monkeypatch
):
    """The plan for the first file is made, then analysing the second file takes
    long enough for someone to save a file under the first one's new name. The
    check just before renaming has to catch it."""
    first = _write(tmp_path, "a.wav", b"FIRST")
    second = _write(tmp_path, "b.wav", b"SECOND")
    arrives_later = tmp_path / "p_a_120bpm.wav"
    loaded = []

    def slow_load(path, duration=30):
        loaded.append(path)
        # The second time, so after the preview and during the real run.
        if path.endswith("b.wav") and loaded.count(path) == 2:
            arrives_later.write_bytes(b"ARRIVED")
        return np.zeros(10), 22050

    def steady_tempo(y, sr=22050, filename=""):
        return SimpleNamespace(tempo=120.0, source=SOURCE_DETECTED)

    monkeypatch.setattr(_audio_analysis, "load_audio", slow_load)
    monkeypatch.setattr(_audio_analysis, "detect_tempo_with_hint", steady_tempo)

    result = await preview_first(
        rename_with_metadata, [str(first), str(second)], prefix="p", include_bpm=True
    )

    assert arrives_later.read_bytes() == b"ARRIVED"
    assert first.read_bytes() == b"FIRST"
    assert (tmp_path / "p_b_120bpm.wav").read_bytes() == b"SECOND"
    assert "p_a_120bpm.wav already exists" in result


@pytest.mark.asyncio
async def test_a_broken_shortcut_on_the_new_name_counts_as_taken(tmp_path):
    """exists() is False for a shortcut whose target is gone, but rename would
    still replace the shortcut itself."""
    kick = _write(tmp_path, "kick.wav", b"KICK")
    link = tmp_path / "drums_kick.wav"
    try:
        link.symlink_to(tmp_path / "gone.wav")
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")

    preview = await rename_with_metadata(str(kick), prefix="drums", confirm=False)
    await preview_first(rename_with_metadata, str(kick), prefix="drums")

    assert "drums_kick.wav already exists" in preview
    assert link.is_symlink()
    assert kick.read_bytes() == b"KICK"
