"""Search tools: search_samples, search_samples_by_bpm."""

import time
from pathlib import Path
from typing import NamedTuple

from ._query import (
    BPM_LABEL_TOLERANCE,
    BPM_MAX,
    BPM_MIN,
    SOURCE_DETECTED,
    SOURCE_LABEL_CONFIRMED,
    SOURCE_LABEL_HARMONIC,
    SOURCE_LABEL_ONLY,
    UNREADABLE_AIFF_CODEC_REASON,
    BpmTarget,
    file_tokens,
    is_ableton_compressed_aiff,
    is_one_shot_duration,
    label_bpm,
    parse_query,
)
from ._listing import COLLECT_HINT, ListedFile, code_line, render_files, showing
from ._shared import (
    audio_warming_message,
    get_libraries,
    search_libraries,
    set_last_search_results,
)

# Said whenever the walk hit its wall-clock ceiling before reading everything.
# A search that stopped early and reads like a complete one is the same
# silent-degradation failure the ranking rewrite exists to remove, so every
# search tool that can hit the deadline has to say when it did.
TRUNCATION_NOTE = (
    "Note: the search hit its time limit before reading every library, so "
    "these are the best matches from the part that was searched. Try a more "
    "specific keyword, or check whether a drive is cold or on a slow network "
    "mount."
)

# BPM_LABEL_TOLERANCE (imported above, from _query.py, shared with
# detect_tempo_with_hint's own harmonic tolerance) is also used as the
# octave-tie-break tolerance for unlabelled detection, below.

# --- Detection-discovery of unlabelled files ---
#
# Bounded two ways: a file-count budget (the deterministic, testable
# behaviour) and a wall-clock deadline (a guard against a cold external
# drive approaching Claude's 240s tool-call timeout -- decode cost measured
# locally at ~12ms/file is not a safe basis for the budget on its own, since
# real libraries live on external drives where I/O dominates by orders of
# magnitude). Calibrated against real drives: the directory walk dominates
# cost, not these constants, so both are kept generous rather than tuned tight.
DETECTION_BUDGET_FILES = 40
DETECTION_DEADLINE_SECONDS = 25.0

# How many combined labelled + unlabelled matches the walk gathers when a
# tempo range is in play. Deliberately far above max_results, which still
# bounds what's DISPLAYED and DECODED, not what's considered.
#
# This number used to be load-bearing for a reason that no longer applies.
# The pool was "the first 300 files the walk reached", and most word-matching
# files carry no tempo label, so it could fill with unlabelled candidates
# before enough LABELLED (certain) hits were counted -- 300 was headroom
# against that. Now the pool is the best-ranked 300, and a labelled in-range
# hit outscores an unlabelled candidate by construction
# (SCORE_BPM + BONUS_BPM_HINT against SCORE_UNLABELLED_CANDIDATE = 0.1), so
# the labelled files are exactly what the pool retains. 300 is kept as
# generous headroom rather than a threshold anything now depends on.
CANDIDATE_POOL_SIZE = 300


def _require_audio():
    """Import audio analysis module, raising a clear error if not installed."""
    try:
        from . import _audio_analysis as audio
        import numpy as np

        return audio, np
    except ImportError:
        raise RuntimeError(
            "Audio analysis requires the 'audio' extras. "
            "Install with: pip install digr[audio]"
        )


def _resolve_bpm_filter(
    min_bpm: float | None, max_bpm: float | None
) -> BpmTarget | None:
    """Turn explicit min/max params into a BpmTarget, or None if neither given.

    Swaps a reversed range and clamps to the engine's supported band
    (BPM_MIN-BPM_MAX) rather than erroring -- a typo'd range should still
    search something sensible.
    """
    if min_bpm is None and max_bpm is None:
        return None
    low = float(min_bpm) if min_bpm is not None else BPM_MIN
    high = float(max_bpm) if max_bpm is not None else BPM_MAX
    if low > high:
        low, high = high, low
    return BpmTarget(max(BPM_MIN, low), min(BPM_MAX, high))


# How much of each file tempo search reads.
_DETECT_SECONDS = 15


def _format_bpm_line(
    tempo: float,
    duration: float,
    label: float | None,
    source: str = SOURCE_DETECTED,
    detected: float | None = None,
) -> str:
    """Compose the BPM line for one match: one-shot honesty first, then
    labelled-primary/detected-confirmation when a range filter applied.

    ``source`` decides whether confirmation may be CLAIMED at all. When a
    filename carries an explicit BPM tag the engine can return that tag as the
    tempo, in which case comparing it against the label is comparing the label
    against itself -- it always agrees, and saying "confirmed by detection"
    asserts an independent check that never happened. Only a genuinely
    measured tempo can confirm anything.

    Kept separate from the search loop (which does file I/O and exception
    handling) so this decision -- the actual tricky part -- can be tested
    directly with plain numbers, no audio decoding required.
    """
    is_one_shot = is_one_shot_duration(duration, tempo)
    if is_one_shot:
        # A full read with no rhythm in it says nothing about the file's
        # length: the sound may simply start later.
        if tempo == 0 and duration >= _DETECT_SECONDS:
            silent = f"no rhythm heard in the first {_DETECT_SECONDS} seconds"
            return silent if label is None else f"{label:.0f} (labelled) — {silent}"
        return (
            f"labelled {label:.0f} — one-shot, no tempo detected"
            if label is not None
            else "one-shot — no tempo"
        )
    found = "" if detected is None else f" (found {detected:.1f})"
    if label is not None:
        if source == SOURCE_LABEL_CONFIRMED:
            # Detection agreed, so confirmation may be claimed -- but the
            # number shown as the confirmation must be the MEASURED one.
            # ``tempo`` is the label here, and comparing a label against
            # itself always agrees; printing it as its own confirmation is
            # the exact falsehood the rest of this function exists to avoid.
            if detected is None:
                return f"{label:.0f} (confirmed by detection)"
            return f"{label:.0f} (confirmed by detection: {detected:.1f})"
        if source == SOURCE_LABEL_HARMONIC:
            return (
                f"{label:.0f} (labelled) — detection found a harmonic of it"
                f"{found}, not an independent confirmation"
            )
        if source == SOURCE_LABEL_ONLY:
            return f"{label:.0f} (labelled) — detection could not confirm it{found}"
        if abs(tempo - label) <= label * BPM_LABEL_TOLERANCE:
            return f"{label:.0f} (confirmed by detection: {tempo:.1f})"
        return f"{label:.0f} (labelled) — detected {tempo:.1f}, trusting the label"
    if source == SOURCE_LABEL_CONFIRMED:
        # Same "no label to show it against" case as below, but detection did
        # agree here, so "not detected" would understate what happened.
        found_here = "" if detected is None else f": {detected:.1f}"
        return f"{tempo:.0f} — from the filename, confirmed by detection{found_here}"
    if source != SOURCE_DETECTED:
        # No range filter ran, so there is no label to present this against --
        # but the number still came off the filename, and the surrounding
        # output promises analysis. Say which it was.
        return f"{tempo:.0f} — read from the filename, not detected"
    return f"{tempo:.1f}"


def _bar_grid_fits(
    duration: float, target: BpmTarget, max_bars: int = 64
) -> list[tuple[int, float]]:
    """Tempos in ``target`` that make ``duration`` a whole number of 4/4 bars.

    Loops are almost always a whole number of bars, and duration is readable
    from the file HEADER with no decode -- so this orders the unlabelled
    detection queue before any expensive work happens. It is informative
    only when fewer than one whole bar-count fits inside the
    range (measured: ~14% of random durations admit a fit at an 8-BPM-wide
    range under 8s, vs ~96% over 20s, where the test says nothing) -- above
    that threshold it is skipped rather than pretending. NEVER a hard gate: a
    file with a fit is decoded first, but a loop with a reverb tail past the
    bar line still gets its turn if detection budget remains.
    """
    if duration <= 0:
        return []
    span = target.high - target.low
    if duration * span / 240.0 >= 1.0:
        return []
    fits: list[tuple[int, float]] = []
    for bars in range(1, max_bars + 1):
        tempo = 240.0 * bars / duration
        if tempo > target.high:
            break  # tempo rises monotonically with bar count
        if tempo >= target.low:
            fits.append((bars, round(tempo, 1)))
    return fits


def _admit_unlabelled(detected: float, target: BpmTarget) -> tuple[float, float] | None:
    """Accept a raw detection if it, its double, or its half lands in range.

    Half/double is a genuine disagreement between producers about how to
    describe ONE piece of music -- trap is labelled 140 or 70 by different
    packs, and the same goes for dubstep, footwork, and halftime sections in
    any genre -- so accepting it recovers ambiguity that exists in the music
    itself. 3/2 and 2/3 are deliberately NOT accepted: nobody calls a 124
    house loop "82" -- that ratio exists only in the autocorrelation, and
    accepting it would import the detector's own failure mode into the
    results dressed as musical meaning. Returns (admitted_tempo, factor), or
    None if nothing in {1x, 2x, 0.5x} lands in range.
    """
    for factor in (1.0, 2.0, 0.5):
        candidate = detected * factor
        if target.contains(candidate):
            return candidate, factor
    return None


def _format_detected_line(
    detected: float,
    admitted: float,
    factor: float,
    fit: tuple[int, float] | None,
) -> str:
    """Compose the candidate line for one unlabelled detection.

    Never asserts a tempo -- always hedged ("~", "detected", "no BPM in the
    name") -- because confidence cannot distinguish a real loop from a
    one-shot (a one-shot measured at 1.00 confidence, the maximum) and
    sustained tonal content can still reach here after the duration guard.
    Kept separate from the search loop for the same reason _format_bpm_line
    is: the trickiest logic in the change, unit-testable with plain numbers.
    """
    if factor == 2.0:
        octave_note = " at double time"
    elif factor == 0.5:
        octave_note = " at half time"
    else:
        octave_note = ""
    line = f"~{admitted:.0f} (detected {detected:.1f}{octave_note}"
    if fit is not None:
        bars, _ = fit
        line += f"; length fits {bars} bar{'s' if bars != 1 else ''} at {admitted:.0f}"
    line += ") — no BPM in the name"
    return line


def _label_bpm(path: str, library_name: str, target: BpmTarget) -> float | None:
    """The in-range number that satisfied a tempo filter, for display.

    The rule itself lives in ``_query.label_bpm`` so the search's total count
    of labelled files uses exactly the same one.
    """
    root = get_libraries().get(library_name)
    return label_bpm(file_tokens(path, root=root), target)


def _decode_and_detect(audio, path: str, filename: str):
    """Load and detect once -- returns (tempo, duration, source, detected).

    Shared by the labelled-confirmation pass and the unlabelled-detection pass
    so both go through identical decode logic; raises on decode failure, which
    callers handle.

    ``source`` and ``detected`` are carried out because ``tempo`` is not
    always a measurement: when the filename holds an explicit BPM tag the
    engine may return that tag verbatim. A caller that presents such a value
    as detected would be comparing the label against itself.
    """
    y, sr = audio.load_audio(path, duration=_DETECT_SECONDS)
    duration = len(y) / sr
    result = audio.detect_tempo_with_hint(y, sr=sr, filename=filename)
    return result.tempo, duration, result.source, result.detected


class _ResultRow(NamedTuple):
    """One displayed match, either a confirmed label or a detected candidate."""

    path: str
    library_name: str
    filename: str
    bpm_line: str


def _listed(rows: list[_ResultRow]) -> list[ListedFile]:
    """Rows as the shared list prints them: the tempo is the file's detail."""
    return [ListedFile(r.path, r.library_name, f"BPM: {r.bpm_line}") for r in rows]


def _confirm_labelled(
    audio, path: str, library_name: str, label: float
) -> _ResultRow:
    """Detect a labelled-in-range match only to confirm it."""
    filename = Path(path).name
    if is_ableton_compressed_aiff(path):
        # Never worth a decode attempt -- it can only ever fail -- but the
        # filename label is still real information, so the match stays, with
        # an explanation instead of a doomed decode.
        bpm_line = f"{label:.0f} (labelled) — {UNREADABLE_AIFF_CODEC_REASON}, can't confirm by detection"
    else:
        try:
            tempo, duration, source, detected = _decode_and_detect(audio, path, filename)
            bpm_line = _format_bpm_line(tempo, duration, label, source, detected)
        except Exception as e:
            bpm_line = f"Unable to detect ({e})"
    return _ResultRow(path, library_name, filename, bpm_line)


def _discover_unlabelled(
    audio, candidates: list[tuple[str, str]], target: BpmTarget
) -> tuple[list[_ResultRow], int]:
    """Order unlabelled candidates by bar-grid fit (header only, no decode),
    then decode within budget, admitting an octave-aware in-range reading.

    Returns (admitted rows, considered_count). ``considered_count`` is how
    many of ``candidates`` were actually looked at -- decoded OR rejected via
    the duration guard or an unreadable header -- before the budget or
    deadline stopped the pass. The caller compares it against
    ``len(candidates)`` to report truncation honestly: a file rejected by the
    (near-free) duration guard was still "checked", so it must not be
    reported as lost to the (expensive) decode budget.
    """
    staged: list[tuple[str, str, float, list[tuple[int, float]]]] = []
    for path, library_name in candidates:
        try:
            duration = audio.get_native_duration(path)
        except Exception:
            # Unreadable header -- folds into the duration guard below rather
            # than a separate error path, so it is honestly "considered",
            # not silently dropped from the count.
            duration = 0.0
        fits = _bar_grid_fits(duration, target) if duration > 0 else []
        staged.append((path, library_name, duration, fits))
    # Bar-grid-fit-first; a stable sort keeps each group's existing order
    # (`candidates` arrives already ranked by the search engine's own score).
    staged.sort(key=lambda c: 0 if c[3] else 1)

    rows: list[_ResultRow] = []
    decoded_count = 0
    considered_count = 0
    deadline = time.monotonic() + DETECTION_DEADLINE_SECONDS
    for path, library_name, duration, fits in staged:
        if decoded_count >= DETECTION_BUDGET_FILES or time.monotonic() >= deadline:
            break
        considered_count += 1
        # target.high is the fastest tempo this search could admit, so it
        # gives the shortest bar length a genuine candidate could have here --
        # anything under that can't be >= 1 bar at any tempo in range.
        # Rejected before spending any decode budget -- confidence cannot
        # do this job (a one-shot measures as the MOST confident thing in
        # the library), so duration is the only defence that works.
        if is_one_shot_duration(duration, target.high):
            continue
        filename = Path(path).name
        try:
            tempo, _, _, _ = _decode_and_detect(audio, path, filename)
        except Exception:
            decoded_count += 1
            continue
        decoded_count += 1
        if tempo == 0.0:
            continue
        admission = _admit_unlabelled(tempo, target)
        if admission is None:
            continue
        admitted, factor = admission
        fit = min(
            (f for f in fits if abs(f[1] - admitted) <= admitted * BPM_LABEL_TOLERANCE),
            key=lambda f: abs(f[1] - admitted),
            default=None,
        )
        if fit is not None:
            admitted = fit[1]
        line = _format_detected_line(tempo, admitted, factor, fit)
        rows.append(_ResultRow(path, library_name, filename, line))
    return rows, considered_count


async def search_samples(keyword: str, max_results: int = 100) -> str:
    """Search for audio samples and MIDI files across all configured sample libraries.

    Matches keywords against the full file path including folder names.
    Multiple keywords are matched independently (all must appear).
    Results are balanced across libraries.

    Results are grouped by folder: each folder is printed once with its full
    path, and a file's full path is the folder line above it plus its name.
    The header gives the total ("showing 100 of 422"), or "at least" when the
    search ran out of time. Use the result numbers and the search code with
    collect_search_results.
    """
    outcome = search_libraries(keyword, max_results, allow_partial=True)
    matches = outcome.matches

    if not matches:
        set_last_search_results([])
        if outcome.deadline_reached:
            return f"No samples found matching '{keyword}' yet.\n{TRUNCATION_NOTE}"
        return (
            f"No samples found matching '{keyword}' across all libraries.\n"
            f"Hint: Check that libraries are mounted with list_libraries. "
            f"Try simpler keywords (e.g., 'kick' instead of 'dark punchy kick')."
        )

    # Cut short by the time limit means every count below is a floor, not the
    # real number, and the wording has to say so.
    at_least = outcome.deadline_reached
    sections: list[str] = []

    def _count_phrase(count: int, starts_sentence: bool = False) -> str:
        noun = "file" if count == 1 else "files"
        phrase = f"{'at least ' if at_least else ''}{count} {noun}"
        return phrase[:1].upper() + phrase[1:] if starts_sentence else phrase

    matched = " + ".join(f"'{t}'" for t in outcome.matched_terms)
    missing = " or ".join(f"'{t}'" for t in outcome.missing_terms)

    if outcome.partial:
        # Nothing satisfied every word. Say which words DID land and show
        # those files, rather than returning a dead end.
        count = outcome.partial_total
        sections.append(
            f"No exact match for '{keyword}'. "
            f"{_count_phrase(count, starts_sentence=True)} matched {matched} "
            f"but not {missing} — {showing(len(matches), count, at_least)}:"
        )
    else:
        sections.append(
            f"Found samples matching '{keyword}' "
            f"({showing(len(matches), outcome.total_matches, at_least)}):"
        )

    text, shown = render_files([ListedFile(path, lib) for path, lib in matches])
    sections.append(text)

    if outcome.near_misses:
        # Exact hits led; these dropped a word and have to SAY which one. An
        # incomplete answer that reads like a complete one is the failure this
        # whole path exists to remove. Printed as their own section, numbered
        # on from the exact hits, never mixed into their folders.
        count = outcome.partial_total
        near_text, near_shown = render_files(
            [ListedFile(path, lib) for path, lib in outcome.near_misses],
            start=len(shown) + 1,
        )
        sections.append(
            f"Near misses — {_count_phrase(count)} matched {matched} but not "
            f"{missing} ({showing(len(outcome.near_misses), count, at_least)}):"
        )
        sections.append(near_text)
        shown += near_shown

    # What collect_search_results indexes into is what render_files says it
    # printed, in that order -- never the engine's own ranked list, which the
    # grouping reorders. A cache that disagrees with the numbers on screen
    # makes "copy number 7" copy a different file.
    code = set_last_search_results(shown, f"search for '{keyword}'")

    if outcome.deadline_reached:
        sections.append(TRUNCATION_NOTE)
    sections.append(code_line(code))
    sections.append(COLLECT_HINT)

    return "\n\n".join(sections)


async def _search_by_bpm_no_range(keyword: str, max_results: int, audio) -> str:
    """No tempo range in play -- plain keyword search, no BPM filtering at all."""
    outcome = search_libraries(keyword, max_results)
    matches = outcome.matches

    if not matches:
        set_last_search_results([])
        if outcome.deadline_reached:
            return f"No samples found matching '{keyword}' yet.\n{TRUNCATION_NOTE}"
        return f"No samples found matching '{keyword}' across all libraries"

    rows: list[_ResultRow] = []
    for path, library_name in matches:
        filename = Path(path).name

        if is_ableton_compressed_aiff(path):
            bpm_line = f"{UNREADABLE_AIFF_CODEC_REASON} — can't detect BPM"
        else:
            try:
                tempo, duration, source, _ = _decode_and_detect(audio, path, filename)
                bpm_line = _format_bpm_line(tempo, duration, None, source)
            except Exception as e:
                bpm_line = f"Unable to detect ({e})"

        rows.append(_ResultRow(path, library_name, filename, bpm_line))

    text, shown = render_files(_listed(rows))
    # What render_files printed, in the order it printed it -- not `matches`,
    # which the grouping reorders.
    code = set_last_search_results(shown, f"tempo search for '{keyword}'")

    sections = [
        f"Found samples matching '{keyword}' "
        f"({showing(len(rows), outcome.total_matches, outcome.deadline_reached)}):",
        text,
    ]
    if outcome.deadline_reached:
        sections.append(TRUNCATION_NOTE)
    sections.append(code_line(code))
    sections.append(COLLECT_HINT)

    return "\n\n".join(sections)


async def _search_by_bpm_ranged(
    keyword: str,
    target: BpmTarget,
    range_note: str,
    max_results: int,
    audio,
) -> str:
    """A tempo range is in play. Two families of match: files whose own
    filename/folder label puts them in range (free, trustworthy), and
    files with NO tempo label at all, run through detection and offered only
    if an octave-aware reading lands in range (the real differentiator,
    since free search can only ever find a labelled range).
    """
    outcome = search_libraries(
        keyword, CANDIDATE_POOL_SIZE, bpm_filter=target, allow_unlabelled=True
    )
    pool = outcome.matches
    if not pool:
        set_last_search_results([])
        if outcome.deadline_reached:
            return (
                f"No samples found matching '{keyword}'{range_note} yet.\n"
                f"{TRUNCATION_NOTE}"
            )
        return f"No samples found matching '{keyword}'{range_note} across all libraries"

    labelled_pool: list[tuple[str, str, float]] = []
    unlabelled_pool: list[tuple[str, str]] = []
    for path, library_name in pool:
        label = _label_bpm(path, library_name, target)
        if label is not None:
            labelled_pool.append((path, library_name, label))
        elif not is_ableton_compressed_aiff(path):
            # An unlabelled file in an undecodable codec can never produce a
            # detected tempo -- it must not enter the candidate pool at all,
            # so it never costs a header read, a decode-budget slot, or a
            # spot in "checked N of M candidates".
            unlabelled_pool.append((path, library_name))

    labelled_rows = [
        _confirm_labelled(audio, path, library_name, label)
        for path, library_name, label in labelled_pool[:max_results]
    ]

    total_candidates = len(unlabelled_pool)
    unlabelled_rows, considered_count = _discover_unlabelled(
        audio, unlabelled_pool, target
    )

    # Matches with no BPM in the name that the candidate pool left out. The
    # pool holds the best-ranked files and every labelled one outranks every
    # unlabelled one, so a big labelled set can crowd the unlabelled out of
    # the pool entirely. These were never looked at, and the reply says so.
    unlabelled_total = outcome.total_matches - outcome.labelled_total
    unlabelled_in_pool = len(pool) - len(labelled_pool)
    not_looked_at = unlabelled_total - unlabelled_in_pool
    left_out_note = ""
    if not_looked_at > 0:
        # A search the time limit cut short has only a floor for this count.
        lead = "at least " if outcome.deadline_reached else ""
        if total_candidates > 0:
            lead += "another "
        noun, verb = ("match", "was") if not_looked_at == 1 else ("matches", "were")
        left_out_note = (
            f"{lead}{not_looked_at} {noun} with no BPM in the name {verb} "
            "not looked at."
        )
        left_out_note = left_out_note[:1].upper() + left_out_note[1:]

    if not labelled_rows and not unlabelled_rows:
        set_last_search_results([])
        if total_candidates > 0:
            message = (
                f"No confirmed matches for '{keyword}'{range_note}. Checked "
                f"{considered_count} of {total_candidates} unlabelled candidates, "
                f"none confirmed a tempo in range."
            )
        else:
            message = (
                f"No samples found matching '{keyword}'{range_note} across all "
                "libraries"
            )
        # Matches the pool left out, and a search cut short, change what
        # "nothing found" means, so neither may be dropped from this reply.
        if left_out_note:
            message += f"\n{left_out_note}"
        if outcome.deadline_reached:
            message += f"\n{TRUNCATION_NOTE}"
        return message

    at_least = outcome.deadline_reached
    total_shown = len(labelled_rows) + len(unlabelled_rows)
    if not unlabelled_rows:
        shown_phrase = showing(len(labelled_rows), outcome.labelled_total, at_least)
    elif not labelled_rows:
        shown_phrase = f"{showing(len(unlabelled_rows))}, found by detection"
    else:
        shown_phrase = showing(total_shown)

    sections = [f"Found samples matching '{keyword}'{range_note} ({shown_phrase}):"]
    shown: list[tuple[str, str]] = []

    # Only split into headed sections once both have something to show -- the
    # common labelled-only case keeps the single-section layout.
    show_headers = bool(labelled_rows) and bool(unlabelled_rows)
    if labelled_rows:
        if show_headers:
            if len(labelled_rows) == outcome.labelled_total and not at_least:
                count_phrase = f"{len(labelled_rows)} files"
            else:
                bound = (
                    f"at least {outcome.labelled_total}"
                    if at_least
                    else outcome.labelled_total
                )
                count_phrase = f"{len(labelled_rows)} of {bound} files"
            sections.append(f"Labelled{range_note} ({count_phrase})")
        text, section_shown = render_files(_listed(labelled_rows))
        sections.append(text)
        shown += section_shown
    if unlabelled_rows:
        if show_headers:
            sections.append(
                f"Detected, not labelled — worth auditioning "
                f"({len(unlabelled_rows)} files)"
            )
        text, section_shown = render_files(
            _listed(unlabelled_rows), start=len(shown) + 1
        )
        sections.append(text)
        shown += section_shown

    # What render_files printed, in printed order, across both sections --
    # collect_search_results indexes into this, and the grouping reorders each
    # section, so the rows' own order would copy the wrong file.
    code = set_last_search_results(shown, f"tempo search for '{keyword}'{range_note}")

    notes: list[str] = []
    if total_candidates > 0:
        truncated = considered_count < total_candidates
        notes.append(
            f"Checked {considered_count} of {total_candidates} unlabelled "
            f"candidates{' (detection budget reached)' if truncated else ''}."
        )
    if left_out_note:
        notes.append(left_out_note)
    if notes:
        sections.append("\n".join(notes))

    if outcome.deadline_reached:
        sections.append(TRUNCATION_NOTE)
    sections.append(code_line(code))
    sections.append(COLLECT_HINT)

    return "\n\n".join(sections)


async def search_samples_by_bpm(
    keyword: str,
    min_bpm: int | None = None,
    max_bpm: int | None = None,
    max_results: int = 20,
) -> str:
    """Search samples by keyword and tempo, using the tempo in the name or estimating it from the audio.

    Pass min_bpm and/or max_bpm to search a tempo RANGE, e.g. min_bpm=170,
    max_bpm=178 for "shakers between 170 and 178 BPM". A range typed straight
    into the keyword also works ("shaker 170-178", "shaker around 174") --
    the params are the reliable way to trigger it, not the only way.

    With a range, results are already filtered to samples whose filename or
    folder carries an in-range tempo, so this shows that label as the BPM
    and estimates each one's tempo only to confirm it. It ALSO estimates the tempo of
    matching files that carry NO tempo label at all, offering any whose
    estimate (allowing an exact half/double reading) lands in range as
    a candidate worth auditioning -- clearly separated from the confirmed,
    labelled matches and never asserted as certain. That's the real
    value: keyword search can only ever find a labelled range.

    Without a range, the best matches are shown, up to max_results, each with
    its tempo if one was found. Recommended 5-20 results for speed. Results are
    balanced across all configured libraries.

    Results are grouped by folder, with each folder's full path printed once;
    a file's full path is the folder line above it plus its name. Use the
    result numbers and the search code with collect_search_results.
    """
    bpm_filter = _resolve_bpm_filter(min_bpm, max_bpm)
    effective_range = bpm_filter
    if effective_range is None:
        keyword_targets = parse_query(keyword).bpm_targets
        effective_range = keyword_targets[0] if keyword_targets else None

    # If the heavy audio stack is still cold-loading in the background, return a
    # fast note instead of blocking past Claude's 240s tool-call timeout.
    warming = audio_warming_message()
    if warming:
        return warming

    audio, np = _require_audio()

    if effective_range is None:
        return await _search_by_bpm_no_range(keyword, max_results, audio)

    low, high = int(effective_range.low), int(effective_range.high)
    range_note = (
        f" ({low}-{high} BPM)" if effective_range.is_range else f" ({low} BPM)"
    )
    return await _search_by_bpm_ranged(
        keyword, effective_range, range_note, max_results, audio
    )
