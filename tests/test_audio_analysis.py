"""Tests for the _audio_analysis module (numpy+scipy replacement for librosa)."""


import numpy as np
import pytest
import soundfile as sf

import digr.tools._audio_analysis as _audio_analysis
from digr.tools._audio_analysis import (
    SOURCE_DETECTED,
    SOURCE_LABEL_CONFIRMED,
    SOURCE_LABEL_HARMONIC,
    SOURCE_LABEL_ONLY,
    SOURCE_LABEL_RELATIVE,
    _onset_strength,
    _tempo_from_onset_env,
    compute_chroma,
    detect_key_with_hint,
    detect_tempo,
    detect_tempo_with_hint,
    get_duration,
    load_audio,
)
from digr.tools._query import MODE_MINOR
from tempo_corpus import make_loop


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_wav(path: str, data: np.ndarray, sr: int = 44100):
    """Write a numpy array to a WAV file."""
    sf.write(path, data, sr)


def _make_sine(freq: float = 440.0, sr: int = 44100, duration: float = 2.0) -> np.ndarray:
    """Generate a pure sine wave."""
    t = np.linspace(0, duration, int(sr * duration), endpoint=False)
    return (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _make_click_track(bpm: float = 120.0, sr: int = 44100, duration: float = 10.0) -> np.ndarray:
    """Synthesize a click track at a known BPM with sharp transients."""
    samples = int(sr * duration)
    y = np.zeros(samples, dtype=np.float32)
    click_interval = int(60.0 / bpm * sr)
    click_len = int(0.005 * sr)  # 5ms click (sharp attack)

    for i in range(0, samples, click_interval):
        end = min(i + click_len, samples)
        # Exponential decay click for more realistic onset
        length = end - i
        envelope = np.exp(-np.linspace(0, 5, length))
        y[i:end] = 0.9 * envelope.astype(np.float32)

    return y


def _make_stereo(mono: np.ndarray) -> np.ndarray:
    """Convert mono to stereo (2 columns)."""
    return np.column_stack([mono, mono * 0.8])


# ---------------------------------------------------------------------------
# load_audio tests
# ---------------------------------------------------------------------------

class TestLoadAudio:
    def test_load_wav_mono(self, tmp_path):
        """Loading a mono WAV returns correct shape, dtype, and sr."""
        wav = tmp_path / "mono.wav"
        data = _make_sine(440, sr=44100, duration=1.0)
        _write_wav(str(wav), data, sr=44100)

        y, sr = load_audio(str(wav), sr=22050)

        assert isinstance(y, np.ndarray)
        assert y.dtype == np.float32
        assert sr == 22050
        assert y.ndim == 1
        # Resampled from 44100 to 22050 = half the samples
        assert abs(len(y) - 22050) < 10

    def test_load_stereo_to_mono(self, tmp_path):
        """Stereo input is averaged to mono."""
        wav = tmp_path / "stereo.wav"
        mono = _make_sine(440, sr=44100, duration=1.0)
        stereo = _make_stereo(mono)
        _write_wav(str(wav), stereo, sr=44100)

        y, sr = load_audio(str(wav), sr=22050)

        assert y.ndim == 1

    def test_load_duration_limit(self, tmp_path):
        """Duration parameter caps the read length."""
        wav = tmp_path / "long.wav"
        data = _make_sine(440, sr=44100, duration=10.0)
        _write_wav(str(wav), data, sr=44100)

        y, sr = load_audio(str(wav), sr=22050, duration=2.0)

        # Should be ~2 seconds at 22050 Hz
        expected = 22050 * 2
        assert abs(len(y) - expected) < 20

    def test_load_no_resample(self, tmp_path):
        """When file sr matches target sr, no resampling occurs."""
        wav = tmp_path / "native.wav"
        data = _make_sine(440, sr=22050, duration=1.0)
        _write_wav(str(wav), data, sr=22050)

        y, sr = load_audio(str(wav), sr=22050)

        assert sr == 22050
        assert abs(len(y) - 22050) < 2


# ---------------------------------------------------------------------------
# detect_tempo tests
# ---------------------------------------------------------------------------

class TestDetectTempo:
    def test_silence_returns_zero(self):
        """All-zeros signal returns 0.0 BPM."""
        y = np.zeros(22050 * 5, dtype=np.float32)
        assert detect_tempo(y, sr=22050) == 0.0

    def test_click_track_120bpm(self):
        """Synthesized 120 BPM click track is detected correctly."""
        y = _make_click_track(bpm=120.0, sr=22050, duration=10.0)
        tempo = detect_tempo(y, sr=22050)
        # Should be within 5 BPM of 120 (generous for synthetic signal)
        assert abs(tempo - 120.0) < 5.0, f"Expected ~120 BPM, got {tempo}"

    def test_click_track_90bpm(self):
        """Synthesized 90 BPM click track is detected correctly."""
        y = _make_click_track(bpm=90.0, sr=22050, duration=10.0)
        tempo = detect_tempo(y, sr=22050)
        assert abs(tempo - 90.0) < 5.0, f"Expected ~90 BPM, got {tempo}"

    def test_click_track_140bpm(self):
        """Synthesized 140 BPM click track is detected correctly."""
        y = _make_click_track(bpm=140.0, sr=22050, duration=10.0)
        tempo = detect_tempo(y, sr=22050)
        assert abs(tempo - 140.0) < 5.0, f"Expected ~140 BPM, got {tempo}"

    def test_very_short_signal(self):
        """Very short signal (< 0.5s) returns 0.0."""
        y = _make_click_track(bpm=120.0, sr=22050, duration=0.3)
        tempo = detect_tempo(y, sr=22050)
        # May return 0 or a value — just shouldn't crash
        assert isinstance(tempo, float)

    def test_returns_float(self):
        """Return value is always a Python float."""
        y = _make_click_track(bpm=120.0, sr=22050, duration=5.0)
        result = detect_tempo(y, sr=22050)
        assert isinstance(result, float)


# ---------------------------------------------------------------------------
# compute_chroma tests
# ---------------------------------------------------------------------------

class TestComputeChroma:
    def test_shape(self):
        """Output is (12, T) with T > 0."""
        y = _make_sine(440, sr=22050, duration=2.0)
        chroma = compute_chroma(y, sr=22050)

        assert chroma.shape[0] == 12
        assert chroma.shape[1] > 0

    def test_sine_a4_peaks_at_a(self):
        """Pure A4 sine wave (440 Hz) should peak at pitch class A (index 9)."""
        y = _make_sine(440, sr=22050, duration=3.0)
        chroma = compute_chroma(y, sr=22050)

        # Sum over time and find dominant pitch class
        profile = np.sum(chroma, axis=1)
        peak_idx = int(np.argmax(profile))

        # A = index 9 in [C, C#, D, D#, E, F, F#, G, G#, A, A#, B]
        assert peak_idx == 9, f"Expected A (9), got index {peak_idx}"

    def test_sine_c4_peaks_at_c(self):
        """Pure C4 sine wave (261.63 Hz) should peak at pitch class C (index 0)."""
        y = _make_sine(261.63, sr=22050, duration=3.0)
        chroma = compute_chroma(y, sr=22050)

        profile = np.sum(chroma, axis=1)
        peak_idx = int(np.argmax(profile))

        assert peak_idx == 0, f"Expected C (0), got index {peak_idx}"

    def test_dtype_float32(self):
        """Chroma output is float32."""
        y = _make_sine(440, sr=22050, duration=1.0)
        chroma = compute_chroma(y, sr=22050)
        assert chroma.dtype == np.float32


# ---------------------------------------------------------------------------
# Low notes: neighbouring bass notes sit only a few Hz apart, so the pitch
# window has to be fine enough to tell them apart.
# ---------------------------------------------------------------------------

_PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_C1_HZ = 32.7032


def _misread_notes(octave_base_hz: float, duration: float) -> list[str]:
    """Each of the 12 notes from ``octave_base_hz`` up that reads as another."""
    misread = []
    for semitone in range(12):
        freq = octave_base_hz * 2 ** (semitone / 12)
        y = _make_sine(freq, sr=22050, duration=duration)
        peak = int(np.argmax(np.sum(compute_chroma(y, sr=22050), axis=1)))
        if peak != semitone:
            misread.append(f"{_PITCH_NAMES[semitone]} read as {_PITCH_NAMES[peak]}")
    return misread


class TestComputeChromaLowNotes:
    def test_every_note_of_octave_1(self):
        """C1 (32.7 Hz) to B1 (61.7 Hz), the lowest octave the chroma reads."""
        assert _misread_notes(_C1_HZ, duration=2.0) == []

    def test_every_note_of_octave_2(self):
        """C2 (65.4 Hz) to B2 (123.5 Hz)."""
        assert _misread_notes(2 * _C1_HZ, duration=2.0) == []

    def test_half_second_low_note(self):
        """A bass hit's length: E1 (41.2 Hz), whose neighbour F1 is 2.5 Hz away."""
        y = _make_sine(_C1_HZ * 2 ** (4 / 12), sr=22050, duration=0.5)
        peak = int(np.argmax(np.sum(compute_chroma(y, sr=22050), axis=1)))
        assert _PITCH_NAMES[peak] == "E"


# ---------------------------------------------------------------------------
# STFT on very short audio: a signal below the window size used to crash
# outright, on both the chroma and onset-strength paths.
# ---------------------------------------------------------------------------

class TestShortAudioStft:
    def test_compute_chroma_below_crash_threshold(self):
        """A ~0.1s signal (below the old ~0.16s crash threshold) doesn't raise."""
        y = _make_sine(440, sr=22050, duration=0.1)
        chroma = compute_chroma(y, sr=22050)
        assert chroma.shape[0] == 12
        assert chroma.shape[1] > 0

    def test_compute_chroma_shorter_than_tempo_threshold(self):
        """Shorter still (below the old ~0.07s onset-strength threshold too)."""
        y = _make_sine(440, sr=22050, duration=0.03)
        chroma = compute_chroma(y, sr=22050)
        assert chroma.shape[0] == 12
        assert chroma.shape[1] > 0

    def test_compute_chroma_single_sample(self):
        """One sample -- the shortest non-empty input possible."""
        y = np.array([0.5], dtype=np.float32)
        chroma = compute_chroma(y, sr=22050)
        assert chroma.shape[0] == 12

    def test_onset_strength_below_crash_threshold(self):
        """The tempo path's narrower window has the same defect; same guard."""
        y = _make_sine(440, sr=22050, duration=0.03)
        onset_env = _onset_strength(y, sr=22050)
        assert isinstance(onset_env, np.ndarray)

    def test_short_signal_still_distinguishes_pitch(self):
        """Padding for STFT validity doesn't wreck the filterbank's answer.

        A short-but-decodable A4 sine should still peak at pitch class A --
        proving the padding fix didn't corrupt the frequency axis the mel/
        chroma filterbanks are built for (an earlier, discarded version of
        this fix shrank the STFT window instead, which passed silently for
        this same input by raising a shape-mismatch error deeper in the
        filterbank matmul).
        """
        y = _make_sine(440, sr=22050, duration=0.1)
        chroma = compute_chroma(y, sr=22050)
        profile = np.sum(chroma, axis=1)
        assert int(np.argmax(profile)) == 9  # A

    def test_detect_key_with_hint_does_not_crash_on_one_shot(self):
        """The real customer path: analyze_sample's key detection on a
        one-shot transient too short for a full analysis window."""
        y = _make_click_track(bpm=120.0, sr=22050, duration=0.1)
        result = detect_key_with_hint(y, sr=22050, filename="click.wav")
        assert result.name  # returns a value, doesn't raise

    def test_detect_tempo_with_hint_does_not_crash_on_one_shot(self):
        y = _make_click_track(bpm=120.0, sr=22050, duration=0.1)
        result = detect_tempo_with_hint(y, sr=22050, filename="click.wav")
        assert isinstance(result.tempo, float)


# ---------------------------------------------------------------------------
# get_duration tests
# ---------------------------------------------------------------------------

class TestGetDuration:
    def test_duration_calculation(self):
        """Duration matches len(y) / sr."""
        sr = 22050
        y = np.zeros(sr * 3, dtype=np.float32)  # 3 seconds
        dur = get_duration(y, sr=sr)
        assert abs(dur - 3.0) < 0.001

    def test_empty_signal(self):
        """Empty signal returns 0.0."""
        y = np.array([], dtype=np.float32)
        assert get_duration(y, sr=22050) == 0.0


# ---------------------------------------------------------------------------
# detect_tempo_with_hint: where the number came from
# ---------------------------------------------------------------------------

class TestTempoSource:
    """A reported tempo is not always a measurement.

    When the filename carries an explicit BPM tag, the engine may return that
    tag verbatim instead of what it measured. Callers must be able to tell the
    two apart -- presenting a label as "confirmed by detection" compares the
    label against itself and asserts a check that never happened.
    """

    def test_no_filename_hint_reports_a_detection(self):
        y = _make_click_track(bpm=120.0, sr=22050, duration=10.0)
        result = detect_tempo_with_hint(y, sr=22050, filename="loop.wav")
        assert result.source == SOURCE_DETECTED
        assert result.detected == result.tempo

    def test_hint_agreeing_with_detection_returns_the_label(self):
        """Agreement means the measurement CORROBORATED the label, not that it
        replaces it. The label is the producer's statement; a measurement that
        lands next to it adds confidence, not precision."""
        y = _make_click_track(bpm=120.0, sr=22050, duration=10.0)
        result = detect_tempo_with_hint(y, sr=22050, filename="loop_120bpm.wav")
        assert result.source == SOURCE_LABEL_CONFIRMED
        assert result.tempo == 120.0
        # and the measurement survives, so a caller can show what confirmed it
        assert abs(result.detected - 120.0) < 6.0

    def test_a_near_miss_is_not_claimed_as_agreement(self):
        """Regression for the wrong-tempo-written-to-disk defect: 136 measured
        against a 145 label is a 6% disagreement. The old +/-8% window called
        that agreement and returned 136, permanently renaming a correctly
        labelled file. It must keep 145 and admit it could not confirm it."""
        y = _make_click_track(bpm=136.0, sr=22050, duration=10.0)
        result = detect_tempo_with_hint(y, sr=22050, filename="FPV_Kit_145BPM.wav")
        assert result.tempo == 145.0
        assert result.source == SOURCE_LABEL_ONLY
        assert abs(result.detected - 136.0) < 6.0

    def test_hint_that_is_a_harmonic_of_the_detection_is_flagged(self):
        """The label is returned, but detection did find the right pulse --
        partial corroboration, which is not the same claim as agreement."""
        y = _make_click_track(bpm=120.0, sr=22050, duration=10.0)
        result = detect_tempo_with_hint(y, sr=22050, filename="loop_240bpm.wav")
        assert result.source == SOURCE_LABEL_HARMONIC
        assert result.tempo == 240.0
        # what was actually measured survives, so a caller can report it
        assert abs(result.detected - 120.0) < 6.0
        assert result.detected != result.tempo

    def test_harmonic_tolerance_is_not_duplicated(self):
        """Used to be spelled 0.08 twice, once in this module and once in
        search.py, with nothing to stop the two drifting apart. Both must now
        import the one definition in _query."""
        import digr.tools.search as search
        from digr.tools._query import BPM_LABEL_TOLERANCE as canonical

        assert _audio_analysis.BPM_LABEL_TOLERANCE == canonical
        assert search.BPM_LABEL_TOLERANCE == canonical

    def test_hint_that_detection_contradicts_is_flagged_as_unconfirmed(self):
        y = _make_click_track(bpm=120.0, sr=22050, duration=10.0)
        result = detect_tempo_with_hint(y, sr=22050, filename="loop_97bpm.wav")
        assert result.source == SOURCE_LABEL_ONLY
        assert result.tempo == 97.0
        assert abs(result.detected - 120.0) < 6.0
        assert result.confidence <= 0.25

    def test_a_correctly_labelled_file_keeps_its_own_number(self):
        """The rename defect in one assertion. This file is labelled 117 and
        measures ~123; the tool renamed it to 123bpm, in place, permanently.
        Whatever the branch decides about confirmation, the number handed to a
        caller must be the one the producer wrote."""
        y = _make_click_track(bpm=123.0, sr=22050, duration=10.0)
        result = detect_tempo_with_hint(
            y, sr=22050, filename="Aisha - The Creator D minor 117 BPM.wav"
        )
        assert result.tempo == 117.0
        assert result.source != SOURCE_DETECTED

    def test_silence_reports_a_detection_of_nothing(self):
        y = np.zeros(22050 * 5, dtype=np.float32)
        result = detect_tempo_with_hint(y, sr=22050, filename="quiet_128bpm.wav")
        assert result.tempo == 0.0
        assert result.source == SOURCE_DETECTED


class TestSingleOnsetPass:
    """detect_tempo_with_hint needs the onset envelope for both the tempo and
    the confidence. Building it is the dominant cost of detection, so it must
    be built once -- computing it per purpose doubles the price of every file.
    """

    def test_onset_envelope_is_computed_exactly_once(self, monkeypatch):
        import digr.tools._audio_analysis as mod

        calls = []
        real = mod._onset_strength

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        monkeypatch.setattr(mod, "_onset_strength", counting)
        y = _make_click_track(bpm=120.0, sr=22050, duration=5.0)
        mod.detect_tempo_with_hint(y, sr=22050, filename="loop.wav")
        assert len(calls) == 1, f"onset envelope built {len(calls)} times, expected 1"

    def test_both_entry_points_agree(self):
        """Splitting the envelope out must not change what is reported: with
        no filename hint, the two paths are the same computation."""
        for bpm in (90.0, 120.0, 140.0):
            y = _make_click_track(bpm=bpm, sr=22050, duration=8.0)
            assert detect_tempo(y, sr=22050) == detect_tempo_with_hint(
                y, sr=22050, filename="loop.wav"
            ).tempo

    def test_silence_agrees_across_both_entry_points(self):
        y = np.zeros(22050 * 3, dtype=np.float32)
        assert detect_tempo(y, sr=22050) == 0.0
        assert detect_tempo_with_hint(y, sr=22050, filename="x.wav").tempo == 0.0


# ---------------------------------------------------------------------------
# Common-tempo snap: candidates an octave apart must compare in RELATIVE
# terms (5a) -- see the comment above `common_tempos` in _audio_analysis.py.
# ---------------------------------------------------------------------------

class TestCommonTempoDistance:
    def test_relative_distance_prefers_the_true_tempo_over_its_half(self):
        """No audio decode involved -- a hand-built onset envelope with a
        strong pulse every 15 frames, which is 172.3 BPM at this function's
        fixed hop_length/sr and whose autocorrelation also carries a real
        peak at double that period (86.1 BPM, the half-time ambiguity).
        Absolute distance ranks 86.1 first (1.1 BPM from 85 beats 1.7 BPM
        from 174); relative distance reverses it (0.98% beats 1.29%) -- the
        exact 0.6 BPM inversion the fix corrects."""
        n = 600
        onset_env = np.zeros(n, dtype=np.float64)
        positions = np.arange(0, n, 15)
        onset_env[positions] = 1.0
        # Small jitter so the envelope isn't perfectly uniform -- like a real
        # onset envelope never is -- without changing which lags carry the
        # strong periodicity.
        onset_env[positions] += np.random.default_rng(0).uniform(0, 0.05, len(positions))

        tempo = _tempo_from_onset_env(onset_env, sr=22050)
        assert tempo == pytest.approx(172.3), (
            f"expected the true tempo (172.3), got {tempo} -- the half-time "
            "candidate (86.1) won, which is the absolute-distance bug"
        )

    def test_real_172_loop_detects_direct_not_at_half(self):
        """The bug a customer actually meets, not just an arithmetic
        inversion: a real (not click-track) 4-bar 172 loop with kick, snare
        and hats -- the same corpus material the benchmark measures against.
        Fails against the old absolute metric, which returns 86.1 (an exact
        half-time error) for this file."""
        y = make_loop(172.0, "breaks", bars=4, seed=0)
        tempo = detect_tempo(y, sr=22050)
        assert 170.0 <= tempo <= 178.0, (
            f"expected ~172, got {tempo} -- likely the half-time collapse"
        )

    def test_common_tempo_is_not_pulled_to_its_half(self):
        """Guards the accepted slow-band trade: the residual is carried
        deliberately (three designed repairs to recover it all measured
        net-negative) rather than fixed by widening `common_tempos` with slow
        anchors. A 140 BPM loop -- 140 already sits exactly on a common
        tempo -- must keep detecting at 140, not at its half (70). Breaks if
        70 is ever added to `common_tempos`: 70 becomes the nearest anchor to
        the half-time candidate, and a currently one-sided choice (140 is an
        exact match, 70's nearest anchor was a distant 85) becomes a contest
        decided the wrong way -- the exact 2.4-point real regression that
        edit was measured to cost."""
        y = make_loop(140.0, "fourfloor", bars=4, seed=0)
        tempo = detect_tempo(y, sr=22050)
        assert tempo == pytest.approx(139.7, abs=1.0), f"expected ~140, got {tempo}"


def _tone(freq: float, seconds: float = 3.0, sr: int = 22050) -> np.ndarray:
    """A steady sine, so the detected pitch class is known and controllable."""
    t = np.linspace(0, seconds, int(sr * seconds), endpoint=False)
    return (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


_A4 = 440.00  # pitch class 9
_C4 = 261.63  # pitch class 0
_E4 = 329.63  # pitch class 4


class TestKeyFilenameHint:
    """Key detection is the loudest pitch class in the file, which is a
    different quantity from the key -- measured at 29.6% exact against real
    labelled audio, with the fifth its single most common answer. A written
    label is better evidence than anything detection can produce, so the same
    label-wins rule tempo already follows applies here, harder.
    """

    def test_a_written_label_beats_a_disagreeing_detection(self):
        """The file says A minor and sounds like E. It is a file in A minor.
        Before this, the measurement won and the producer's own statement was
        discarded."""
        result = detect_key_with_hint(_tone(_E4), sr=22050, filename="Bass_Am.wav")

        assert result.pitch == 9
        assert result.mode == MODE_MINOR
        assert result.name == "A minor"
        assert result.source == SOURCE_LABEL_ONLY
        # What was actually measured stays reachable, so a caller can report
        # the disagreement instead of hiding it.
        assert result.detected_pitch == 4

    def test_agreement_is_reported_as_corroboration_not_as_the_label(self):
        result = detect_key_with_hint(_tone(_A4), sr=22050, filename="Bass_Am.wav")

        assert result.source == SOURCE_LABEL_CONFIRMED
        assert result.pitch == result.detected_pitch == 9

    def test_landing_on_the_relative_key_is_its_own_verdict(self):
        """A minor and C major share all seven notes, so detecting C on a file
        labelled Am is a near-miss with a name -- not the same failure as
        landing somewhere unrelated."""
        result = detect_key_with_hint(_tone(_C4), sr=22050, filename="Bass_Am.wav")

        assert result.source == SOURCE_LABEL_RELATIVE
        assert result.pitch == 9
        assert result.detected_pitch == 0

    def test_an_unlabelled_file_still_reports_a_measurement(self):
        """The feature still works where there is nothing to defer to."""
        result = detect_key_with_hint(_tone(_E4), sr=22050, filename="untitled.wav")

        assert result.source == SOURCE_DETECTED
        assert result.pitch == result.detected_pitch == 4

    def test_a_measured_key_never_claims_a_mode(self):
        """Detection compares pitch-class energy. Nothing in that can separate
        A minor from C major, so the mode must stay unstated rather than be
        filled in with a default."""
        result = detect_key_with_hint(_tone(_A4), sr=22050, filename="untitled.wav")

        assert result.mode is None
        assert result.name == "A"

    def test_silence_does_not_corroborate_anything(self):
        """An all-zero chroma has a loudest pitch class the way an empty room
        has a loudest voice. The label is still returned -- it is all there
        is -- but must not come back marked as confirmed."""
        silence = np.zeros(22050, dtype=np.float32)

        result = detect_key_with_hint(silence, sr=22050, filename="Bass_Cm.wav")

        assert result.source == SOURCE_LABEL_ONLY
        assert result.pitch == 0
        assert result.confidence == 0.0
