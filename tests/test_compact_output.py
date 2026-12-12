"""Tests for the compact result layout: honest totals, and result numbers that
always mean the file printed beside them.

Every library here is built in a temporary folder with made-up names.
"""

import re
from pathlib import Path, PureWindowsPath

import pytest

from digr.tools._listing import ListedFile, render_files, showing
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


def read_back(text: str) -> dict[int, str]:
    """Read printed results back into {number: folder line + name}.

    This is what a reader of the output can rebuild for each number, which is
    exactly what an assistant reading the output does: the folder line above
    plus the file's name.
    """
    rebuilt: dict[int, str] = {}
    folder = None
    for line in text.splitlines():
        if line.startswith("["):
            folder = line.split("] ", 1)[1]
            continue
        match = re.match(r"^(\d+)\. (.*)$", line)
        if match and folder is not None:
            rebuilt[int(match.group(1))] = folder + match.group(2).split(" | ", 1)[0]
    return rebuilt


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


# ---------------------------------------------------------------------------
# The shared print function: grouping, numbering, paths
# ---------------------------------------------------------------------------

LIB = "/path/to/Test Library"


def _listed(*relative_paths: str, library: str = "Test Library") -> list[ListedFile]:
    return [ListedFile(f"{LIB}/{rel}", library) for rel in relative_paths]


def test_files_are_grouped_by_folder_and_numbered_in_printed_order():
    """Ranking alternates between folders; the printed order must not."""
    ranked = _listed("A/one.wav", "B/two.wav", "A/three.wav", "B/four.wav", "A/five.wav")

    text, shown = render_files(ranked)

    ranked_pairs = [(f.path, f.library_name) for f in ranked]
    # Guard: the printed order really is a regrouping, so this cannot pass by luck.
    assert shown != ranked_pairs
    assert [Path(p).name for p, _ in shown] == [
        "one.wav", "three.wav", "five.wav", "two.wav", "four.wav",
    ]
    # Every printed number maps to the file saved at that position.
    rebuilt = read_back(text)
    assert len(rebuilt) == 5
    for number, (path, _) in enumerate(shown, 1):
        assert rebuilt[number] == path


def test_numbering_starts_where_the_caller_says():
    text, shown = render_files(_listed("A/one.wav", "A/two.wav"), start=11)

    assert sorted(read_back(text)) == [11, 12]
    assert [p for p, _ in shown] == [f"{LIB}/A/one.wav", f"{LIB}/A/two.wav"]


def test_same_folder_in_two_libraries_is_two_groups():
    files = [
        ListedFile("/path/to/One/Pack/x.wav", "One"),
        ListedFile("/path/to/Two/Pack/x.wav", "Two"),
    ]

    text, _ = render_files(files)

    assert "[One] /path/to/One/Pack/" in text
    assert "[Two] /path/to/Two/Pack/" in text


def test_nothing_to_print_gives_empty_text_and_no_files():
    assert render_files([]) == ("", [])


def test_each_folder_path_is_printed_once_even_when_a_file_cannot_be_read():
    """An unreadable file's error quotes its own full path; that repeats the
    folder line above it, so it is replaced by the name."""
    unreadable = f"{LIB}/Pack A/broken.wav"
    files = [
        ListedFile(f"{LIB}/Pack A/good_1.wav", "Test Library", "BPM: 172"),
        ListedFile(f"{LIB}/Pack B/good_2.wav", "Test Library", "BPM: 172"),
        ListedFile(
            unreadable,
            "Test Library",
            f"BPM: Unable to detect (Error opening '{unreadable}': Format not recognised.)",
        ),
        ListedFile(f"{LIB}/Pack B/good_3.wav", "Test Library", "BPM: 172"),
    ]

    text, _ = render_files(files)

    assert text.count(f"{LIB}/Pack A/") == 1
    assert text.count(f"{LIB}/Pack B/") == 1
    assert "Error opening 'broken.wav'" in text


def test_a_folder_name_ending_in_a_space_is_kept_exactly():
    """Folders like this exist on real drives. The line must still name the
    folder exactly, so folder line + name is a path that exists."""
    path = f"{LIB}/Pack A /Kick.wav"

    text, shown = render_files([ListedFile(path, "Test Library")])

    assert f"[Test Library] {LIB}/Pack A /\n" in text + "\n"
    assert read_back(text)[1] == path
    assert shown == [(path, "Test Library")]


def test_a_file_in_the_library_top_folder_prints_the_library_folder():
    text, _ = render_files([ListedFile(f"{LIB}/Kick.wav", "Test Library")])

    assert text.splitlines()[0] == f"[Test Library] {LIB}/"
    assert read_back(text)[1] == f"{LIB}/Kick.wav"


def test_a_file_at_the_filesystem_root_does_not_double_the_separator():
    text, _ = render_files([ListedFile("/Kick.wav", "Test Library")])

    assert text.splitlines()[0] == "[Test Library] /"


def test_a_windows_path_uses_backslashes_and_one_at_the_end():
    path = str(PureWindowsPath("C:/Test Library/Pack A/Kick.wav"))
    assert "\\" in path  # the fixture really is a Windows-style path

    text, _ = render_files([ListedFile(path, "Test Library")])

    folder_line = text.splitlines()[0]
    assert folder_line == "[Test Library] C:\\Test Library\\Pack A\\"
    assert "/" not in folder_line
    assert read_back(text)[1] == path


def test_a_windows_drive_root_does_not_double_the_separator():
    text, _ = render_files([ListedFile("C:\\Kick.wav", "Test Library")])

    assert text.splitlines()[0] == "[Test Library] C:\\"


def test_detail_is_squeezed_onto_one_line():
    files = [ListedFile(f"{LIB}/A/one.wav", "Test Library", "BPM: 172\n  (checked\tonce)")]

    text, _ = render_files(files)

    assert text.splitlines()[1] == "1. one.wav | BPM: 172 (checked once)"


def test_a_file_without_detail_has_no_separator_bar():
    text, _ = render_files(_listed("A/one.wav"))

    assert text.splitlines()[1] == "1. one.wav"


# ---------------------------------------------------------------------------
# The totals wording
# ---------------------------------------------------------------------------


def test_showing_always_names_the_total():
    assert showing(5, 5) == "showing 5 of 5"
    assert showing(100, 422) == "showing 100 of 422"


def test_showing_says_at_least_when_the_search_was_cut_short():
    assert showing(100, 422, at_least=True) == "showing 100 of at least 422"


def test_showing_without_a_total_says_only_how_many():
    assert showing(5) == "showing 5"
