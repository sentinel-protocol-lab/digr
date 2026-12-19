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
from digr.tools._query import MODE_MINOR, extract_bpm_from_filename
from digr.tools._shared import set_libraries
from digr.tools.analyze import analyze_sample
from digr.tools.organize import rename_with_metadata
from digr.tools.search import search_samples_by_bpm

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


# ---------------------------------------------------------------------------
# Inaudible audio
# ---------------------------------------------------------------------------

def _hiss(level: float, seconds: float):
    """Made-up noise whose loudness is set by ``level``. At 1.5e-5 it sits
    about 96 dB below full scale."""
    noise = np.random.default_rng(0).standard_normal(int(seconds * _SR))
    return (level * noise).astype(np.float32)


def _write_late_silence_after_hiss(directory, name: str):
    """31 seconds of inaudible noise, then silence. Saved as 32-bit float:
    16-bit would round noise this quiet away to nothing."""
    path = directory / name
    audio = np.concatenate([_hiss(1.5e-5, 31.0), np.zeros(4 * _SR, np.float32)])
    sf.write(str(path), audio, _SR, subtype="FLOAT")
    return path


@pytest.mark.parametrize("level", [1e-8, 1e-6, 1.5e-5])
def test_inaudible_noise_has_no_key(level):
    result = detect_key_with_hint(_hiss(level, 2.0), sr=_SR, filename="Pad.wav")

    assert result.pitch is None
    assert not result.heard


@pytest.mark.asyncio
async def test_analyze_gives_no_key_for_inaudible_noise(tmp_path):
    path = _write_late_silence_after_hiss(tmp_path, "Pad.wav")

    result = await analyze_sample(str(path))

    assert (
        "Key: not found (no pitched sound in the first 30 seconds, "
        "which is all Digr reads)"
    ) in result


@pytest.mark.asyncio
async def test_rename_adds_no_key_for_inaudible_noise(tmp_path):
    path = _write_late_silence_after_hiss(tmp_path, "Pad.wav")

    preview = await rename_with_metadata(str(path), include_key=True, confirm=False)

    assert "Pad_E.wav" not in preview
    assert (
        "no key: no pitched sound in the first 30 seconds, which is all Digr reads"
    ) in preview


def test_a_very_quiet_tone_is_still_read():
    """60 dB below full scale is faint but audible, so it must still count."""
    t = np.linspace(0, 2.0, 2 * _SR, endpoint=False)
    amplitude = np.sqrt(2.0) * 1e-3
    tone = (amplitude * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)

    result = detect_key_with_hint(tone, sr=_SR, filename="Pad.wav")

    assert result.heard
    assert result.detected_name == "A"


# ---------------------------------------------------------------------------
# BPM labels
# ---------------------------------------------------------------------------

def test_a_bpm_label_outside_the_plausible_range_is_ignored():
    """A label is shown as the answer when nothing is heard, so a number that
    cannot be a tempo must not count as one."""
    assert extract_bpm_from_filename("Pad 500bpm.wav") is None
    assert extract_bpm_from_filename("Pad 10bpm.wav") is None
    assert extract_bpm_from_filename("Pad bpm 999.wav") is None
    assert extract_bpm_from_filename("120-loop 999bpm.wav") == 120


@pytest.mark.asyncio
async def test_rename_sees_a_label_after_a_dot_in_the_name(tmp_path):
    """The ".5" of a version number is not the start of a file ending."""
    clicks = np.zeros(8 * _SR, np.float32)
    beat = int(_SR * 60 / 128)
    for start in range(0, len(clicks) - 200, beat):
        clicks[start:start + 200] = 0.8
    path = tmp_path / "Loop v1.5 128bpm.wav"
    sf.write(str(path), clicks, _SR)

    preview = await rename_with_metadata(str(path), include_bpm=True, confirm=False)

    assert "128bpm already labelled" in preview
    assert "128bpm_128bpm" not in preview


@pytest.mark.asyncio
async def test_tempo_search_does_not_call_a_long_silent_start_a_one_shot(tmp_path):
    _write_silence(tmp_path, "Pad 128bpm.wav", 35.0)
    set_libraries({"Silent": tmp_path})

    result = await search_samples_by_bpm("pad", min_bpm=120, max_bpm=135)

    assert (
        "BPM: 128 (labelled) — no rhythm heard in the first 15 seconds"
    ) in result
    assert "one-shot" not in result


# ---------------------------------------------------------------------------
# A file shorter than the read limit
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_rename_of_a_short_silent_file_speaks_of_the_whole_file(tmp_path):
    path = _write_silence(tmp_path, "Pad.wav", 2.0)

    preview = await rename_with_metadata(
        str(path), include_bpm=True, include_key=True, confirm=False
    )

    assert "no BPM: no rhythm heard in the file" in preview
    assert "no key: no pitched sound in the file" in preview


@pytest.mark.asyncio
async def test_analyze_gives_no_bpm_for_a_short_silent_file(tmp_path):
    path = _write_silence(tmp_path, "Pad.wav", 2.0)

    result = await analyze_sample(str(path))

    assert "BPM: not found (no rhythm heard in the file)" in result


@pytest.mark.asyncio
async def test_tempo_search_without_a_range_does_not_call_it_a_one_shot(tmp_path):
    """No range means no label is passed to the line, for any file."""
    _write_silence(tmp_path, "Pad 128bpm.wav", 35.0)
    _write_silence(tmp_path, "Pad plain.wav", 35.0)
    set_libraries({"Silent": tmp_path})

    result = await search_samples_by_bpm("pad")

    assert result.count("BPM: no rhythm heard in the first 15 seconds") == 2
    assert "one-shot" not in result


@pytest.mark.asyncio
async def test_rename_keeps_a_label_as_slow_as_the_detector_goes(tmp_path):
    """35 BPM is something detection can measure, so a name may state it,
    whether or not detection then agrees."""
    for name, bpm in (("Agrees 35bpm.wav", 35), ("Differs 35bpm.wav", 128)):
        clicks = np.zeros(20 * _SR, np.float32)
        beat = int(_SR * 60 / bpm)
        for start in range(0, len(clicks) - 200, beat):
            clicks[start:start + 200] = 0.8
        sf.write(str(tmp_path / name), clicks, _SR)

        preview = await rename_with_metadata(
            str(tmp_path / name), include_bpm=True, confirm=False
        )

        assert "35bpm already labelled" in preview, name
        assert "35bpm_" not in preview, name
