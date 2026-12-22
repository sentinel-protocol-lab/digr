"""Analyze tools: analyze_sample, read_midi."""

from pathlib import Path

import mido

from ._query import (
    ANALYSIS_SECONDS,
    SOURCE_DETECTED,
    SOURCE_LABEL_CONFIRMED,
    SOURCE_LABEL_HARMONIC,
    SOURCE_LABEL_RELATIVE,
    UNREADABLE_AIFF_CODEC_REASON,
    extract_bpm_from_filename,
    is_ableton_compressed_aiff,
    is_one_shot_duration,
    nothing_heard,
)
from ._shared import audio_warming_message, identify_library

_MIDI_NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _require_audio():
    """Import audio analysis module, raising a clear error if not installed."""
    try:
        from . import _audio_analysis as audio

        return audio
    except ImportError:
        raise RuntimeError(
            "Audio analysis requires the 'audio' extras.\n"
            "Install with: pip install digr[audio]\n"
            "Hint: If using uvx, run: uvx --with 'digr[audio]' digr"
        )


def _midi_num_to_name(note_num: int) -> str:
    """Convert MIDI note number to note name (e.g., 60 -> C3)."""
    octave = (note_num // 12) - 2
    return f"{_MIDI_NOTE_NAMES[note_num % 12]}{octave}"


def _ticks_to_bar_beat(ticks: int, ticks_per_beat: int, beats_per_bar: int = 4) -> str:
    """Convert absolute ticks to 1-indexed bar|beat notation."""
    total_beats = ticks / ticks_per_beat
    bar = int(total_beats // beats_per_bar) + 1
    beat_in_bar = (total_beats % beats_per_bar) + 1
    return f"{bar}|{beat_in_bar:.4g}"


async def analyze_sample(filepath: str) -> str:
    """Estimate the tempo and musical key of an audio sample, or read them from its name.

    Returns tempo, key, duration, and sample rate. The reply says when a tempo or key was
    read from the name; any other is an estimate from the audio.
    Requires the [audio] extras.
    """
    # If the heavy audio stack is still cold-loading in the background, return a
    # fast note instead of blocking past Claude's 240s tool-call timeout.
    warming = audio_warming_message()
    if warming:
        return warming

    audio = _require_audio()

    file_path = Path(filepath)

    if not file_path.exists():
        return (
            f"ERROR: File not found at {filepath}\n"
            f"Hint: Check if the drive is mounted with list_libraries. "
            f"Or search for the filename with search_samples(keyword=\"{file_path.stem}\")."
        )

    if is_ableton_compressed_aiff(str(file_path)):
        return (
            f"ERROR: Cannot analyze {file_path.name} — it uses "
            f"{UNREADABLE_AIFF_CODEC_REASON}, which Digr cannot decode.\n"
            f"Path: {filepath}\n"
        )

    try:
        # Load audio file (only the start is analyzed, for speed)
        y, sr = audio.load_audio(str(file_path), duration=ANALYSIS_SECONDS)

        # Detect BPM (with filename hint cross-reference)
        tempo_result = audio.detect_tempo_with_hint(y, sr=sr, filename=file_path.name)
        tempo = tempo_result.tempo
        tempo_confidence = tempo_result.confidence

        # Detect key (with filename hint cross-reference)
        key_result = audio.detect_key_with_hint(y, sr=sr, filename=file_path.name)

        #Read the file's true sample rate and duration from its header - not
        # the analysis buffer (resampled to 22050 Hz and capped at ANALYSIS_SECONDS).
        native_sr = audio.get_native_samplerate(str(file_path))
        duration = audio.get_native_duration(str(file_path)) 
        
        # Determine which library this sample is from
        library_name = identify_library(file_path)

        result = f"Analysis of: {file_path.name}\n\n"
        if tempo == 0.0:
            # Zero means no rhythm was measured, so it is never shown as a
            # tempo. The name may still state one.
            reason = nothing_heard("rhythm heard", duration <= ANALYSIS_SECONDS)
            labelled = extract_bpm_from_filename(file_path.name)
            if labelled is None:
                result += f"BPM: not found ({reason})\n"
            else:
                result += (
                    f"BPM: {labelled:.0f} — read from the filename, "
                    f"not detected ({reason})\n"
                )
        elif is_one_shot_duration(duration, tempo) and tempo > 0.0:
            result += "BPM: N/A (sample too short for reliable tempo detection)\n"
        elif tempo_result.source == SOURCE_LABEL_CONFIRMED and tempo > 0.0:
            # The number is the filename's, but detection measured the file
            # and landed on it. That is genuine corroboration, so saying
            # "read from the filename, not detected" would undersell it --
            # while still showing the measurement rather than echoing the
            # label back as its own evidence.
            result += (
                f"BPM: {tempo:.1f} — labelled, confirmed by detection "
                f"({tempo_result.detected:.1f})\n"
            )
        elif tempo_result.source != SOURCE_DETECTED and tempo > 0.0:
            # The number came off the filename, not the audio. This tool exists
            # to answer "what tempo is this file?", so quietly echoing the name
            # back would be answering a different question than the one asked.
            qualifier = (
                "detection found a harmonic of it"
                if tempo_result.source == SOURCE_LABEL_HARMONIC
                else "detection did not agree"
            )
            result += (
                f"BPM: {tempo:.1f} — read from the filename, not detected "
                f"({qualifier}: {tempo_result.detected:.1f})\n"
            )
        elif tempo_confidence < 0.3 and tempo > 0.0:
            result += f"BPM: {tempo:.1f} (low confidence — weak rhythmic content)\n"
        else:
            result += f"BPM: {tempo:.1f}\n"
        if not key_result.heard:
            # Checked first: a labelled file that was never heard is not one
            # where detection disagreed.
            reason = nothing_heard("pitched sound", duration <= ANALYSIS_SECONDS)
            if key_result.pitch is None:
                result += f"Key: not found ({reason})\n"
            else:
                result += (
                    f"Key: {key_result.name} — read from the filename, "
                    f"not detected ({reason})\n"
                )
        elif key_result.source == SOURCE_LABEL_CONFIRMED:
            result += (
                f"Key: {key_result.name} — labelled, confirmed by detection "
                f"({key_result.detected_name})\n"
            )
        elif key_result.source != SOURCE_DETECTED:
            # Same reasoning as the tempo branch above: the answer came off the
            # name, and saying so is the difference between reporting a key and
            # echoing the question back.
            qualifier = (
                f"detection found {key_result.detected_name}, its relative key"
                if key_result.source == SOURCE_LABEL_RELATIVE
                else f"detection did not agree: {key_result.detected_name}"
            )
            result += (
                f"Key: {key_result.name} — read from the filename, not detected "
                f"({qualifier})\n"
            )
        elif key_result.confidence < 0.35 or duration < 3.0:
            result += f"Key: {key_result.name} (low confidence — likely unreliable for short/transient samples)\n"
        else:
            result += f"Key: {key_result.name} (estimated)\n"
        result += f"Duration: {duration:.1f} seconds\n"
        result += f"Sample Rate: {native_sr} Hz\n"
        result += f"Library: {library_name}\n"
        result += f"Path: {filepath}\n"

        return result

    except Exception as e:
        return f"ERROR analyzing {file_path.name}: {e}"


async def read_midi(filepath: str, track_index: int = 0) -> str:
    """Read a MIDI file and return its notes in bar|beat format.

    Returns file metadata (tempo, time signature, track names, total notes).
    Use track_index=-1 to list all tracks without reading notes.
    """
    file_path = Path(filepath)
    if not file_path.exists():
        return (
            f"ERROR: File not found at {filepath}\n"
            f"Hint: Search for the MIDI file with search_samples(keyword=\"{file_path.stem}\")."
        )

    if file_path.suffix.lower() not in (".mid", ".midi"):
        return f"ERROR: Not a MIDI file: {file_path.name}"

    try:
        mid = mido.MidiFile(str(file_path))
    except Exception as e:
        return f"ERROR reading MIDI file: {e}"

    tpb = mid.ticks_per_beat

    # Extract tempo and time signature from all tracks
    tempo_bpm = 120.0  # MIDI's own default, used below when no set_tempo message exists
    tempo_found = False
    time_sig_num = 4  # MIDI's own default, used below when no time_signature message exists
    time_sig_den = 4
    time_sig_found = False
    for track in mid.tracks:
        for msg in track:
            if msg.type == "set_tempo":
                tempo_bpm = mido.tempo2bpm(msg.tempo)
                tempo_found = True
            elif msg.type == "time_signature":
                time_sig_num = msg.numerator
                time_sig_den = msg.denominator
                time_sig_found = True

    tempo_line = (
        f"Tempo: {tempo_bpm:.1f} BPM\n"
        if tempo_found
        else f"Tempo: not set in file (MIDI default of {tempo_bpm:.1f} BPM)\n"
    )
    time_sig_line = (
        f"Time Signature: {time_sig_num}/{time_sig_den}\n"
        if time_sig_found
        else f"Time Signature: not set in file (MIDI default of {time_sig_num}/{time_sig_den})\n"
    )

    # If track_index == -1, just list tracks
    if track_index == -1:
        result = f"MIDI File: {file_path.name}\n"
        result += tempo_line
        result += time_sig_line
        result += f"Ticks per beat: {tpb}\n"
        result += f"Length: {mid.length:.2f} seconds\n"
        result += f"Tracks: {len(mid.tracks)}\n\n"

        for i, track in enumerate(mid.tracks):
            note_count = sum(
                1 for m in track if m.type == "note_on" and m.velocity > 0
            )
            name = track.name or "(unnamed)"
            result += f"  Track {i}: {name} -- {note_count} notes\n"

        return result

    # Validate track index
    if track_index < 0 or track_index >= len(mid.tracks):
        return (
            f"ERROR: Track index {track_index} out of range. "
            f"File has {len(mid.tracks)} track(s) (0-{len(mid.tracks) - 1})."
        )

    track = mid.tracks[track_index]
    track_name = track.name or "(unnamed)"

    # Collect notes with absolute timing
    notes: list[tuple[int, int, int, int]] = []  # (start_tick, note_num, velocity, dur_ticks)
    abs_time = 0
    pending: dict[int, tuple[int, int]] = {}  # note_num -> (start_tick, velocity)

    for msg in track:
        abs_time += msg.time
        if msg.type == "note_on" and msg.velocity > 0:
            pending[msg.note] = (abs_time, msg.velocity)
        elif msg.type in ("note_off", "note_on") and (
            msg.type == "note_off" or msg.velocity == 0
        ):
            if msg.note in pending:
                start, vel = pending.pop(msg.note)
                dur = abs_time - start
                notes.append((start, msg.note, vel, dur))

    notes.sort(key=lambda x: (x[0], x[1]))

    # Build output
    result = f"MIDI File: {file_path.name}\n"
    result += tempo_line
    result += time_sig_line
    result += f"Track {track_index}: {track_name} -- {len(notes)} notes\n"
    result += f"Length: {mid.length:.2f} seconds\n\n"

    if not notes:
        result += "No notes found in this track.\n"
        return result

    # Calculate clip length (next full bar after last note end)
    last_note_end = max(s + d for s, _, _, d in notes)
    total_beats = last_note_end / tpb
    total_bars = int(total_beats // time_sig_num) + (
        1 if total_beats % time_sig_num > 0 else 0
    )
    clip_length = f"{total_bars}:0.0"

    # Convert to bar|beat format
    ppal_notes = []
    for start_tick, note_num, vel, dur_ticks in notes:
        bar_beat = _ticks_to_bar_beat(start_tick, tpb, time_sig_num)
        dur_beats = dur_ticks / tpb
        note_name = _midi_num_to_name(note_num)
        ppal_notes.append(f"{bar_beat} v{vel} t{dur_beats:.4g} {note_name}")

    notes_str = "\n".join(ppal_notes)

    result += f"Suggested clip length: {clip_length}\n\n"
    result += "Notes (bar|beat format):\n\n"
    result += notes_str
    result += "\n"

    return result
