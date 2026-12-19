"""What Digr says when the part of a file it reads is silent.

Only the first 30 seconds of a file are analysed. When that part holds no
pitch or no rhythm, there is no measurement to report, and the answer must say
so rather than show a placeholder as though it had been heard.

Every rename here stops at the preview.
"""

import numpy as np
import pytest
import soundfile as sf

from digr.tools._audio_analysis import (
    SOURCE_LABEL_ONLY,
    detect_key_with_hint,
)
from digr.tools._query import MODE_MINOR
from digr.tools.analyze import analyze_sample
from digr.tools.organize import rename_with_metadata

_SR = 22050


def _write_late_tone(directory, name: str):
    """35 seconds of file: 31 silent, then an A. The sound starts after the
    part that gets read, so the file is not silent but the analysis of it is."""
    t = np.linspace(0, 4.0, 4 * _SR, endpoint=False)
    tone = (0.5 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
    path = directory / name
    sf.write(str(path), np.concatenate([np.zeros(31 * _SR, np.float32), tone]), _SR)
    return path


def _write_silence(directory, name: str, seconds: float):
    path = directory / name
    sf.write(str(path), np.zeros(int(seconds * _SR), np.float32), _SR)
    return path


# ---------------------------------------------------------------------------
# Key
# ---------------------------------------------------------------------------

def test_silence_has_no_key():
    result = detect_key_with_hint(np.zeros(_SR, np.float32), sr=_SR, filename="Pad.wav")

    assert result.pitch is None
    assert result.detected_pitch is None
    assert not result.heard


def test_silence_keeps_the_label_and_detects_nothing():
    result = detect_key_with_hint(
        np.zeros(_SR, np.float32), sr=_SR, filename="Pad_Am.wav"
    )

    assert result.pitch == 9
    assert result.mode == MODE_MINOR
    assert result.source == SOURCE_LABEL_ONLY
    assert result.detected_pitch is None


@pytest.mark.asyncio
async def test_analyze_says_why_there_is_no_key(tmp_path):
    path = _write_late_tone(tmp_path, "Pad.wav")

    result = await analyze_sample(str(path))

    assert (
        "Key: not found (no pitched sound in the first 30 seconds, "
        "which is all Digr reads)"
    ) in result
    assert "Key: C" not in result


@pytest.mark.asyncio
async def test_analyze_gives_the_labelled_key_without_claiming_a_disagreement(
    tmp_path,
):
    path = _write_late_tone(tmp_path, "Pad_Am.wav")

    result = await analyze_sample(str(path))

    assert (
        "Key: A minor — read from the filename, not detected "
        "(no pitched sound in the first 30 seconds, which is all Digr reads)"
    ) in result
    assert "did not agree" not in result


@pytest.mark.asyncio
async def test_analyze_of_a_short_silent_file_speaks_of_the_whole_file(tmp_path):
    path = _write_silence(tmp_path, "Pad.wav", 2.0)

    result = await analyze_sample(str(path))

    assert "Key: not found (no pitched sound in the file)" in result


@pytest.mark.asyncio
async def test_rename_adds_no_key_it_did_not_hear(tmp_path):
    path = _write_late_tone(tmp_path, "Pad.wav")

    preview = await rename_with_metadata(str(path), include_key=True, confirm=False)

    assert "Pad_C.wav" not in preview
    assert (
        "no key: no pitched sound in the first 30 seconds, which is all Digr reads"
    ) in preview


# ---------------------------------------------------------------------------
# Tempo
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_analyze_says_why_there_is_no_bpm(tmp_path):
    path = _write_late_tone(tmp_path, "Pad.wav")

    result = await analyze_sample(str(path))

    assert (
        "BPM: not found (no rhythm heard in the first 30 seconds, "
        "which is all Digr reads)"
    ) in result
    assert "BPM: 0.0" not in result


@pytest.mark.asyncio
async def test_analyze_gives_the_labelled_bpm_when_it_heard_no_rhythm(tmp_path):
    path = _write_late_tone(tmp_path, "Pad_128bpm.wav")

    result = await analyze_sample(str(path))

    assert (
        "BPM: 128 — read from the filename, not detected "
        "(no rhythm heard in the first 30 seconds, which is all Digr reads)"
    ) in result


@pytest.mark.asyncio
async def test_rename_says_why_it_adds_no_bpm(tmp_path):
    path = _write_late_tone(tmp_path, "Pad.wav")

    preview = await rename_with_metadata(str(path), include_bpm=True, confirm=False)

    assert (
        "no BPM: no rhythm heard in the first 30 seconds, which is all Digr reads"
    ) in preview


@pytest.mark.asyncio
async def test_rename_sees_the_bpm_label_when_it_heard_no_rhythm(tmp_path):
    path = _write_late_tone(tmp_path, "Pad_128bpm.wav")

    preview = await rename_with_metadata(str(path), include_bpm=True, confirm=False)

    assert "128bpm already labelled" in preview
