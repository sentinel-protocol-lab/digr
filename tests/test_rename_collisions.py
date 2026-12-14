"""rename_with_metadata never replaces a file that already has the new name.

On macOS and Linux a plain rename silently swaps the old file out when the new
name is taken, and the rename log cannot bring it back. So a taken name means
"skip and say so", checked in the preview and again just before each rename,
because audio analysis can take long enough for the folder to change.

Every file here is a few bytes in a temp folder, with distinct contents so a
silent replacement shows up as the wrong bytes under the name, not only as a
missing file.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from digr.tools import _audio_analysis
from digr.tools._query import SOURCE_DETECTED
from digr.tools.organize import rename_with_metadata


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

    result = await rename_with_metadata(str(kick), prefix="drums", confirm=True)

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

    await rename_with_metadata([str(first), str(second)], prefix="p", confirm=True)

    assert first.read_bytes() == b"FIRST"
    assert (tmp_path / "p_p_x.wav").read_bytes() == b"SECOND"
    assert not second.exists()


@pytest.mark.asyncio
async def test_the_same_file_listed_twice_is_renamed_once_and_not_an_error(tmp_path):
    path = _write(tmp_path, "x.wav", b"ONLY")

    preview = await rename_with_metadata([str(path), str(path)], prefix="p", confirm=False)
    result = await rename_with_metadata([str(path), str(path)], prefix="p", confirm=True)

    assert "SKIPPED" in preview
    assert (tmp_path / "p_x.wav").read_bytes() == b"ONLY"
    assert "error" not in result.lower()
    assert "Renamed 1/2" in result
    assert "p_x.wav is already the new name of x.wav" in result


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

    def slow_load(path, duration=30):
        if path.endswith("b.wav"):
            arrives_later.write_bytes(b"ARRIVED")
        return np.zeros(10), 22050

    def steady_tempo(y, sr=22050, filename=""):
        return SimpleNamespace(tempo=120.0, source=SOURCE_DETECTED)

    monkeypatch.setattr(_audio_analysis, "load_audio", slow_load)
    monkeypatch.setattr(_audio_analysis, "detect_tempo_with_hint", steady_tempo)

    result = await rename_with_metadata(
        [str(first), str(second)], prefix="p", include_bpm=True, confirm=True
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
    await rename_with_metadata(str(kick), prefix="drums", confirm=True)

    assert "drums_kick.wav already exists" in preview
    assert link.is_symlink()
    assert kick.read_bytes() == b"KICK"
