"""Tests for the compact result layout: honest totals, and result numbers that
always mean the file printed beside them.

Every library here is built in a temporary folder with made-up names.
"""

from pathlib import Path

import pytest

from digr.tools._query import BpmTarget
from digr.tools._shared import search_libraries, set_libraries


def _touch(folder: Path, names) -> list[Path]:
    """Create small placeholder files and return their paths."""
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for name in names:
        path = folder / name
        path.write_bytes(b"RIFF" + b"\x00" * 40)
        made.append(path)
    return made


# ---------------------------------------------------------------------------
# Totals are counted in the walk, not read back off the bounded heap
# ---------------------------------------------------------------------------


def test_total_counts_every_match_not_just_the_heap(tmp_path):
    """60 matches is past the 50-per-library heap; the total must still say 60.

    The heap keeps only the best ``per_library_cap`` entries, so a total read
    from it would stop at 50 and the layout would claim the search was smaller
    than it was.
    """
    _touch(tmp_path / "Pack A", [f"kick_{i:02d}.wav" for i in range(60)])
    set_libraries({"Test Library": tmp_path})

    outcome = search_libraries("kick", max_results=5)

    assert len(outcome.matches) == 5
    assert outcome.total_matches == 60


def test_total_adds_up_across_libraries(tmp_path_factory):
    first = tmp_path_factory.mktemp("first")
    second = tmp_path_factory.mktemp("second")
    _touch(first / "Pack A", [f"kick_{i:02d}.wav" for i in range(60)])
    _touch(second / "Pack B", [f"kick_{i:02d}.wav" for i in range(30)])
    set_libraries({"Test Library": first, "Other Library": second})

    outcome = search_libraries("kick", max_results=5)

    assert outcome.total_matches == 90


def test_total_does_not_count_near_misses(tmp_path):
    """Near misses dropped a word, so they are not "matches" for the total."""
    _touch(tmp_path / "Pack A", ["kick_808_01.wav", "kick_808_02.wav"])
    _touch(tmp_path / "Pack A", [f"kick_only_{i}.wav" for i in range(5)])
    _touch(tmp_path / "Pack B", [f"sub_808_only_{i}.wav" for i in range(3)])
    set_libraries({"Test Library": tmp_path})

    outcome = search_libraries("kick 808", max_results=50, allow_partial=True)

    assert outcome.total_matches == 2
    # The near misses are real and are counted in their own number.
    assert outcome.partial_total > 0


def test_no_full_match_means_a_total_of_zero(tmp_path):
    _touch(tmp_path / "Pack A", [f"kick_only_{i}.wav" for i in range(4)])
    set_libraries({"Test Library": tmp_path})

    outcome = search_libraries("kick 808", max_results=50, allow_partial=True)

    assert outcome.partial is True
    assert outcome.total_matches == 0


# ---------------------------------------------------------------------------
# The labelled count uses the same rule as the display
# ---------------------------------------------------------------------------

TARGET = BpmTarget(170.0, 178.0)


def _tempo_libraries(tmp_path_factory):
    """Two libraries holding in-range labelled, out-of-range and unlabelled."""
    first = tmp_path_factory.mktemp("tempo_first")
    second = tmp_path_factory.mktemp("tempo_second")
    _touch(first / "Shakers", [f"shaker_{172 + i % 6}_{i:02d}.wav" for i in range(8)])
    _touch(first / "Shakers", [f"shaker_plain_{i:02d}.wav" for i in range(5)])
    _touch(first / "Shakers", ["shaker_200_out.wav", "shaker_90_out.wav"])
    _touch(second / "Shakers", [f"shaker_{170 + i}_{i:02d}.wav" for i in range(4)])
    _touch(second / "Shakers", [f"shaker_free_{i:02d}.wav" for i in range(2)])
    set_libraries({"Test Library": first, "Other Library": second})
    # 12 labelled in range, 7 unlabelled, 2 labelled out of range (not matches).


def test_labelled_total_survives_a_small_heap_and_two_libraries(tmp_path_factory):
    _tempo_libraries(tmp_path_factory)

    outcome = search_libraries(
        "shaker",
        max_results=300,
        per_library_cap=3,
        bpm_filter=TARGET,
        allow_unlabelled=True,
    )

    assert outcome.labelled_total == 12
    assert outcome.total_matches == 19
    # The heap really did overflow, so the counts are not read off it.
    assert len(outcome.matches) < outcome.total_matches


def test_labelled_total_is_zero_without_a_tempo_filter(tmp_path_factory):
    _tempo_libraries(tmp_path_factory)

    outcome = search_libraries("shaker", max_results=300)

    assert outcome.labelled_total == 0
    assert outcome.total_matches > 0
