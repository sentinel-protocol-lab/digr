"""Tests for the compact result layout: honest totals, and result numbers that
always mean the file printed beside them.

Every library here is built in a temporary folder with made-up names.
"""

import dataclasses
import os
import re
import sys
from pathlib import Path, PureWindowsPath

import pytest

from digr.tools import _shared
from digr.tools._listing import COLLECT_HINT, ListedFile, render_files, showing
from digr.tools._query import BpmTarget
from digr.tools._shared import (
    get_last_search_results,
    search_libraries,
    set_last_search_results,
    set_libraries,
)
from digr.tools.organize import (
    collect_samples,
    collect_search_results,
    sort_samples,
)
from digr.tools import search as search_module
from digr.tools.browse import (
    LISTING_TRUNCATION_NOTE,
    count_samples_in_folder,
    list_all_samples_in_folder,
)
from digr.tools.search import TRUNCATION_NOTE, search_samples, search_samples_by_bpm
from tests.conftest import search_code

# Windows drops a trailing space from a folder name, so a name that ends in one
# can only exist on the other systems.
SPACE_ENDED_FOLDER = "Pack C" if sys.platform == "win32" else "Pack C "


def _touch(folder: Path, names) -> list[Path]:
    """Create small placeholder files and return their paths."""
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for name in names:
        path = folder / name
        path.write_bytes(b"RIFF" + b"\x00" * 40)
        made.append(path)
    return made


def _write_unique(folder: Path, names) -> list[Path]:
    """Create files whose CONTENT is their own path, so a copy of the wrong file
    is detectable by reading it back."""
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for name in names:
        path = folder / name
        path.write_bytes(str(path).encode())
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


# ---------------------------------------------------------------------------
# search_samples: a result number always means the file printed beside it
# ---------------------------------------------------------------------------


async def _copy_by_number(number: int, destination: Path, code: str) -> bytes:
    """Copy result ``number`` with the real tool and return what was copied."""
    reply = await collect_search_results(
        str(number), str(destination), confirm=True, search_code=code
    )
    assert "copied 1/1" in reply.lower(), reply
    (copied,) = list(destination.iterdir())
    return copied.read_bytes()


async def _assert_every_number_is_the_file_beside_it(text: str, tmp_path_factory):
    """For every printed number: the path rebuilt from the text exists, and
    collect_search_results copies a file with exactly that file's contents."""
    rebuilt = read_back(text)
    assert rebuilt, text
    originals = {}
    for number, path in rebuilt.items():
        assert Path(path).is_file(), f"result {number} rebuilds to a path that does not exist: {path!r}"
        originals[number] = Path(path).read_bytes()
    # The check is only meaningful if no two files share contents.
    assert len(set(originals.values())) == len(originals)
    for number in rebuilt:
        copied = await _copy_by_number(
            number, tmp_path_factory.mktemp(f"copy_{number}"), search_code(text)
        )
        assert copied == originals[number], f"result {number} copied a different file"
    return rebuilt


@pytest.fixture
def alternating_library(tmp_path):
    """Ranking alternates between folders; one folder name ends in a space
    (where the system allows that).

    Equal scores are ordered by path length, so the engine ranks the files
    Pack A, Pack B, Pack C, Pack A, ... while the printed layout has to group
    them. "kick.wav" exists in every folder with different contents.
    """
    for folder in ("Pack A", "Pack B", SPACE_ENDED_FOLDER):
        _write_unique(tmp_path / folder, ["kick.wav", "kick_01.wav", "kick_0001.wav"])
    set_libraries({"Test Library": tmp_path})
    return tmp_path


@pytest.mark.asyncio
async def test_search_numbers_mean_the_file_beside_them(
    alternating_library, tmp_path_factory
):
    ranked = [p for p, _ in search_libraries("kick", 100, allow_partial=True).matches]

    text = await search_samples("kick")

    saved = [p for p, _ in get_last_search_results()]
    # Guard: the printed order really differs from the ranked order, so a cache
    # of the engine's own list would be wrong and this cannot pass by luck.
    assert saved != ranked
    assert sorted(saved) == sorted(ranked)
    rebuilt = await _assert_every_number_is_the_file_beside_it(text, tmp_path_factory)
    assert len(rebuilt) == 9
    # Each folder is named exactly once, trailing-space folder included.
    for folder in ("Pack A", "Pack B", SPACE_ENDED_FOLDER):
        assert text.count(f"{alternating_library}{os.sep}{folder}{os.sep}\n") == 1


@pytest.fixture
def sections_library(tmp_path):
    """Full matches and near misses that share the same two folders."""
    for folder in ("Pack A", "Pack B"):
        _write_unique(tmp_path / folder, [f"kick_808_{folder[-1].lower()}.wav"])
        _write_unique(
            tmp_path / folder,
            [f"kick_only_{folder[-1].lower()}.wav", f"kick_soft_{folder[-1].lower()}.wav"],
        )
    set_libraries({"Test Library": tmp_path})
    return tmp_path


@pytest.mark.asyncio
async def test_full_matches_and_near_misses_stay_in_their_own_sections(
    sections_library, tmp_path_factory
):
    text = await search_samples("kick 808")

    full_part, near_part = text.split("Near misses", 1)
    assert sorted(
        Path(p).name for p in read_back(full_part).values()
    ) == ["kick_808_a.wav", "kick_808_b.wav"]
    near_names = {Path(p).name for p in read_back(near_part).values()}
    assert near_names == {
        "kick_only_a.wav", "kick_soft_a.wav", "kick_only_b.wav", "kick_soft_b.wav",
    }
    # Numbers run on across the sections, and each section names its folders itself.
    assert sorted(read_back(text)) == [1, 2, 3, 4, 5, 6]
    assert full_part.count(f"Pack A{os.sep}") == 1
    assert near_part.count(f"Pack A{os.sep}") == 1
    await _assert_every_number_is_the_file_beside_it(text, tmp_path_factory)


# ---------------------------------------------------------------------------
# search_samples: the near-miss limit, totals and wording
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_full_match_is_followed_by_at_most_ten_near_misses(tmp_path):
    _touch(tmp_path / "Pack A", ["kick_808_full.wav"])
    _touch(tmp_path / "Pack B", [f"kick_only_{i:02d}.wav" for i in range(30)])
    set_libraries({"Test Library": tmp_path})

    text = await search_samples("kick 808")

    assert (
        "Near misses — 30 files matched 'kick' but not '808' (showing 10 of 30):"
        in text
    )
    assert len(read_back(text)) == 11
    assert len(get_last_search_results()) == 11


@pytest.mark.asyncio
async def test_with_no_full_match_the_limit_does_not_apply(tmp_path):
    _touch(tmp_path / "Pack B", [f"kick_only_{i:02d}.wav" for i in range(30)])
    set_libraries({"Test Library": tmp_path})

    text = await search_samples("kick 808")

    assert (
        "No exact match for 'kick 808'. 30 files matched 'kick' but not '808' "
        "— showing 30 of 30:"
    ) in text
    assert len(read_back(text)) == 30


@pytest.mark.asyncio
async def test_header_gives_the_real_total_not_just_what_is_shown(tmp_path):
    _touch(tmp_path / "Pack A", [f"kick_{i:02d}.wav" for i in range(60)])
    set_libraries({"Test Library": tmp_path})

    text = await search_samples("kick", max_results=5)

    assert text.startswith("Found samples matching 'kick' (showing 5 of 60):\n\n")
    assert len(read_back(text)) == 5


@pytest.mark.asyncio
async def test_header_names_the_total_even_when_everything_is_shown(tmp_path):
    _touch(tmp_path / "Pack A", ["kick_01.wav", "kick_02.wav", "kick_03.wav"])
    set_libraries({"Test Library": tmp_path})

    text = await search_samples("kick")

    assert text.startswith("Found samples matching 'kick' (showing 3 of 3):")


@pytest.mark.asyncio
async def test_the_footer_explains_how_to_rebuild_a_path(tmp_path):
    _touch(tmp_path / "Pack A", ["kick_01.wav"])
    set_libraries({"Test Library": tmp_path})

    text = await search_samples("kick")

    assert text.endswith(COLLECT_HINT)
    assert "Path:" not in text and "Library:" not in text and "Folder:" not in text


@pytest.mark.asyncio
async def test_a_search_cut_short_says_at_least(tmp_path, monkeypatch):
    _touch(tmp_path / "Loops", [f"loop_{i:02d}.wav" for i in range(20)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(_shared, "SEARCH_DEADLINE_SECONDS", 0.0)

    text = await search_samples("loop")

    assert "of at least" in text
    assert TRUNCATION_NOTE in text


@pytest.mark.asyncio
async def test_a_partial_search_cut_short_says_at_least_too(tmp_path, monkeypatch):
    _touch(tmp_path / "Loops", [f"loop_{i:02d}.wav" for i in range(20)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(_shared, "SEARCH_DEADLINE_SECONDS", 0.0)

    text = await search_samples("loop 808")

    assert "No exact match for 'loop 808'. At least " in text
    assert "of at least" in text


# ---------------------------------------------------------------------------
# The copy/move-by-keyword tools act on the same files as before
# ---------------------------------------------------------------------------
#
# collect_samples and sort_samples share the search engine but COPY AND MOVE
# files. The search now reports near misses and totals; none of that may reach
# them, or a "kick 808" copy would quietly take every file that only said "kick".


@pytest.mark.asyncio
async def test_collect_samples_copies_only_full_matches(
    sections_library, tmp_path_factory
):
    destination = tmp_path_factory.mktemp("collect_destination")

    await collect_samples("kick 808", str(destination), flatten=True, confirm=True)

    assert sorted(f.name for f in destination.iterdir()) == [
        "kick_808_a.wav",
        "kick_808_b.wav",
    ]


@pytest.mark.asyncio
async def test_collect_samples_still_stops_at_max_results(tmp_path, tmp_path_factory):
    _touch(tmp_path / "Pack A", [f"kick_{i:02d}.wav" for i in range(60)])
    set_libraries({"Test Library": tmp_path})
    destination = tmp_path_factory.mktemp("collect_destination")

    await collect_samples("kick", str(destination), max_results=5, flatten=True, confirm=True)

    assert len(list(destination.iterdir())) == 5


@pytest.mark.asyncio
async def test_sort_samples_sorts_only_full_matches(sections_library, tmp_path_factory):
    destination = tmp_path_factory.mktemp("sort_destination")

    await sort_samples("kick 808", str(destination), confirm=True)

    copied = sorted(f.name for f in destination.rglob("*") if f.is_file())
    assert copied == ["kick_808_a.wav", "kick_808_b.wav"]


# ---------------------------------------------------------------------------
# Tempo search
# ---------------------------------------------------------------------------


def _write_loop(path: Path, seed: int) -> None:
    """A real, decodable 172 BPM loop (different seeds give different bytes)."""
    import soundfile as sf

    from tests.test_search import _synth_break_loop

    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), _synth_break_loop(bpm=172.0, bars=4, seed=seed), 22050)


@pytest.mark.asyncio
async def test_tempo_search_without_a_range_numbers_mean_the_file_beside_them(
    alternating_library, tmp_path_factory
):
    ranked = [p for p, _ in search_libraries("kick", 20).matches]

    text = await search_samples_by_bpm("kick", max_results=20)

    saved = [p for p, _ in get_last_search_results()]
    assert saved != ranked  # guard: grouping really reordered the list
    assert sorted(saved) == sorted(ranked)
    await _assert_every_number_is_the_file_beside_it(text, tmp_path_factory)
    assert text.startswith("Found samples matching 'kick' (showing 9 of 9):")
    assert "Analyzing BPM" not in text
    assert "Path:" not in text and "Folder:" not in text
    assert text.endswith(COLLECT_HINT)


@pytest.mark.asyncio
async def test_an_unreadable_file_does_not_repeat_its_folder_in_the_tempo_search(
    alternating_library,
):
    """The files here are not real audio, so every one fails to decode and its
    error quotes its own full path."""
    text = await search_samples_by_bpm("kick", max_results=20)

    assert "Unable to detect" in text
    for folder in ("Pack A", "Pack B", SPACE_ENDED_FOLDER):
        assert text.count(f"{alternating_library}{os.sep}{folder}{os.sep}") == 1
    for path in alternating_library.rglob("*.wav"):
        assert str(path) not in text


@pytest.fixture
def labelled_and_detected_library(tmp_path):
    """Four labelled files (ranking alternates between two folders) and two
    real loops with no tempo in the name, one in each folder."""
    for folder in ("Shakers A", "Shakers B"):
        _write_unique(tmp_path / folder, ["shaker_172.wav", "shaker_172_long.wav"])
    _write_loop(tmp_path / "Shakers A" / "amen_chop_a.wav", seed=0)
    _write_loop(tmp_path / "Shakers B" / "amen_chop_b.wav", seed=1)
    set_libraries({"Test Library": tmp_path})
    return tmp_path


@pytest.mark.asyncio
async def test_tempo_range_sections_number_on_and_every_number_is_the_file_beside_it(
    labelled_and_detected_library, tmp_path_factory
):
    ranked = [
        p
        for p, _ in search_libraries(
            "", 300, bpm_filter=BpmTarget(170.0, 178.0), allow_unlabelled=True
        ).matches
    ]

    text = await search_samples_by_bpm("", min_bpm=170, max_bpm=178)

    saved = [p for p, _ in get_last_search_results()]
    assert len(saved) == 6
    assert saved[:4] != ranked[:4]  # guard: the labelled section was regrouped
    assert text.startswith(
        "Found samples matching '' (170-178 BPM) (showing 6):\n\n"
        "Labelled (170-178 BPM) (4 files)\n\n"
    )
    labelled_part, detected_part = text.split("Detected, not labelled", 1)
    assert {Path(p).name for p in read_back(labelled_part).values()} == {
        "shaker_172.wav", "shaker_172_long.wav",
    }
    assert sorted(read_back(labelled_part)) == [1, 2, 3, 4]
    assert sorted(read_back(detected_part)) == [5, 6]
    assert "worth auditioning (2 files)" in detected_part
    await _assert_every_number_is_the_file_beside_it(text, tmp_path_factory)


@pytest.mark.asyncio
async def test_labelled_heading_says_how_many_of_the_total_are_shown(
    labelled_and_detected_library,
):
    text = await search_samples_by_bpm("", min_bpm=170, max_bpm=178, max_results=3)

    assert "Labelled (170-178 BPM) (3 of 4 files)" in text
    assert "(showing 5):" in text


@pytest.mark.asyncio
async def test_a_range_search_finding_only_detected_files_says_so(tmp_path):
    _write_loop(tmp_path / "Loops" / "amen_chop_a.wav", seed=0)
    set_libraries({"Test Library": tmp_path})

    text = await search_samples_by_bpm("", min_bpm=170, max_bpm=178)

    assert "(170-178 BPM) (showing 1, found by detection):" in text
    assert "Labelled" not in text


@pytest.mark.asyncio
async def test_labelled_total_and_unseen_matches_are_right_when_the_pool_overflows(
    tmp_path_factory, monkeypatch
):
    _tempo_libraries(tmp_path_factory)
    # 12 labelled in range + 7 unlabelled = 19 matches; the pool keeps only 10:
    # 9 labelled and 1 unlabelled, so 6 unlabelled matches are never looked at.
    monkeypatch.setattr(search_module, "CANDIDATE_POOL_SIZE", 10)

    text = await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178, max_results=5)

    assert "(170-178 BPM) (showing 5 of 12):" in text
    assert "Checked 1 of 1 unlabelled candidates." in text
    assert "Another 6 matches with no BPM in the name were not looked at." in text


@pytest.mark.asyncio
async def test_nothing_is_said_about_unseen_matches_when_the_pool_held_them_all(
    tmp_path_factory,
):
    _tempo_libraries(tmp_path_factory)

    text = await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178, max_results=5)

    assert "(showing 5 of 12)" in text
    assert "not looked at" not in text


@pytest.mark.asyncio
async def test_a_range_search_cut_short_says_at_least(tmp_path, monkeypatch):
    # Every file is labelled and in range, so whichever one the walk meets first
    # (the order differs between systems) is a labelled match.
    _touch(tmp_path / "Shakers", [f"shaker_{172 + i}_{i:02d}.wav" for i in range(6)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(_shared, "SEARCH_DEADLINE_SECONDS", 0.0)

    text = await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178)

    assert "of at least" in text
    assert TRUNCATION_NOTE in text


@pytest.mark.asyncio
async def test_a_tempo_search_without_a_range_cut_short_says_at_least(
    alternating_library, monkeypatch
):
    monkeypatch.setattr(_shared, "SEARCH_DEADLINE_SECONDS", 0.0)

    text = await search_samples_by_bpm("kick")

    assert "of at least" in text


@pytest.mark.asyncio
async def test_unseen_matches_are_reported_when_the_pool_held_no_unlabelled_file(
    tmp_path_factory, monkeypatch
):
    _tempo_libraries(tmp_path_factory)
    # 6 slots, filled by the 12 labelled files: none of the 7 unlabelled matches
    # were looked at, and there is no "checked" line to add "another" to.
    monkeypatch.setattr(search_module, "CANDIDATE_POOL_SIZE", 6)

    text = await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178, max_results=5)

    assert "7 matches with no BPM in the name were not looked at." in text
    assert "Another 7" not in text
    assert "Checked" not in text


@pytest.mark.asyncio
async def test_a_search_that_confirms_nothing_still_reports_unseen_matches(
    tmp_path, monkeypatch
):
    _touch(tmp_path / "Shakers", [f"shaker_plain_{i}.wav" for i in range(5)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(search_module, "CANDIDATE_POOL_SIZE", 2)

    text = await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178)

    assert text.startswith(
        "No confirmed matches for 'shaker' (170-178 BPM). Checked 2 of 2 "
        "unlabelled candidates, none confirmed a tempo in range."
    )
    assert text.endswith("Another 3 matches with no BPM in the name were not looked at.")
    assert get_last_search_results() == []


# ---------------------------------------------------------------------------
# Folder listing
# ---------------------------------------------------------------------------


@pytest.fixture
def drums_library(tmp_path):
    """A "Drums" folder with sub-packs (one named with a trailing space where the
    system allows that), and a separate folder a keyword search would also find."""
    for pack in ("Pack A", "Pack B", SPACE_ENDED_FOLDER):
        _write_unique(tmp_path / "Drums" / pack, ["kick.wav", "snare.wav", "kick_01.wav"])
    _write_unique(tmp_path / "Other", ["kick_other.wav"])
    set_libraries({"Test Library": tmp_path})
    return tmp_path


@pytest.mark.asyncio
async def test_listing_numbers_work_with_collect_even_after_a_different_search(
    drums_library, tmp_path_factory
):
    await search_samples("kick")
    stale = get_last_search_results()
    assert stale  # guard: a search left its results behind

    text = await list_all_samples_in_folder("Drums")

    saved = get_last_search_results()
    assert saved != stale
    assert all(f"{os.sep}Drums{os.sep}" in path for path, _ in saved)
    assert text.startswith("Listing samples in 'Drums' (showing 9 of 9):")
    rebuilt = await _assert_every_number_is_the_file_beside_it(text, tmp_path_factory)
    assert [rebuilt[n] for n in sorted(rebuilt)] == [path for path, _ in saved]


@pytest.mark.asyncio
async def test_an_empty_listing_clears_the_saved_results(drums_library):
    await search_samples("kick")
    assert get_last_search_results()

    text = await list_all_samples_in_folder("Folder That Is Not There")

    assert text == "No samples found in folder 'Folder That Is Not There' across any library"
    assert get_last_search_results() == []


@pytest.fixture
def numbered_library(tmp_path):
    root = tmp_path / "Soulful Keys"
    names = {
        "Pack 10": ["Loop 2.wav", "Loop 1.wav"],
        "Pack 2": ["Loop 10.wav", "Loop 2.wav", "Loop 1.wav"],
        "": ["Intro.wav"],
    }
    for folder, files in names.items():
        _touch(root / folder if folder else root, files)
    set_libraries({"Test Library": tmp_path})
    return tmp_path


@pytest.mark.asyncio
async def test_listing_orders_by_folder_then_name_with_numbers_in_natural_order(
    numbered_library,
):
    text = await list_all_samples_in_folder("Soulful Keys")

    assert [Path(p).relative_to(numbered_library / "Soulful Keys").as_posix()
            for p, _ in get_last_search_results()] == [
        "Intro.wav",
        "Pack 2/Loop 1.wav",
        "Pack 2/Loop 2.wav",
        "Pack 2/Loop 10.wav",
        "Pack 10/Loop 1.wav",
        "Pack 10/Loop 2.wav",
    ]
    # A second call gives exactly the same text.
    assert await list_all_samples_in_folder("Soulful Keys") == text


@pytest.mark.asyncio
async def test_listing_cut_takes_the_first_in_order_and_gives_the_true_total(tmp_path):
    _touch(tmp_path / "Big", [f"Loop {i}.wav" for i in range(1, 151)])
    set_libraries({"Test Library": tmp_path})

    default = await list_all_samples_in_folder("Big")
    assert default.startswith("Listing samples in 'Big' (showing 100 of 150):")
    assert "Increase max_results to see more." in default

    text = await list_all_samples_in_folder("Big", max_results=3)
    assert "(showing 3 of 150)" in text
    assert [Path(p).name for p, _ in get_last_search_results()] == [
        "Loop 1.wav", "Loop 2.wav", "Loop 3.wav",
    ]


@pytest.mark.asyncio
async def test_listing_always_shows_at_least_one_file(tmp_path):
    _touch(tmp_path / "Big", ["a.wav", "b.wav"])
    set_libraries({"Test Library": tmp_path})

    text = await list_all_samples_in_folder("Big", max_results=0)

    assert "(showing 1 of 2)" in text
    assert len(read_back(text)) == 1


@pytest.mark.asyncio
async def test_listing_keeps_libraries_in_their_configured_order(tmp_path_factory):
    first = tmp_path_factory.mktemp("first")
    second = tmp_path_factory.mktemp("second")
    _touch(first / "Pack", ["z_last.wav"])
    _touch(second / "Pack", ["a_first.wav"])
    set_libraries({"Test Library": first, "Other Library": second})

    text = await list_all_samples_in_folder("Pack")

    assert [Path(p).name for p, _ in get_last_search_results()] == [
        "z_last.wav", "a_first.wav",
    ]
    assert "[Test Library]" in text and "[Other Library]" in text


@pytest.mark.asyncio
async def test_listing_says_at_least_when_cut_short(tmp_path, monkeypatch):
    _touch(tmp_path / "Big", [f"Loop {i}.wav" for i in range(1, 21)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(_shared, "SEARCH_DEADLINE_SECONDS", 0.0)

    text = await list_all_samples_in_folder("Big")

    assert "of at least" in text
    assert LISTING_TRUNCATION_NOTE in text
    assert len(read_back(text)) >= 1


@pytest.mark.asyncio
async def test_listing_and_count_agree_on_names_ending_in_capitals(tmp_path):
    _touch(tmp_path / "Mixed", ["a.wav", "b.WAV", "c.AIF", "d.Mid", "e.FLAC"])
    set_libraries({"Test Library": tmp_path})

    count = await count_samples_in_folder("Mixed")
    listing = await list_all_samples_in_folder("Mixed")

    assert "WAV files: 2" in count
    assert "AIF/AIFF files: 1" in count
    assert "MP3/FLAC/OGG files: 1" in count
    assert "MIDI files: 1" in count
    assert "Grand Total: 5 files" in count
    assert "(showing 5 of 5)" in listing


# ---------------------------------------------------------------------------
# Listing sort keys, saved order per section, "nothing found" replies
# ---------------------------------------------------------------------------


def _cut_short(monkeypatch):
    """Make every search in the search module report that its time limit fired."""
    real = search_module.search_libraries

    def wrapper(*args, **kwargs):
        return dataclasses.replace(real(*args, **kwargs), deadline_reached=True)

    monkeypatch.setattr(search_module, "search_libraries", wrapper)


@pytest.mark.asyncio
async def test_listing_copes_with_a_folder_named_like_another_plus_digits(tmp_path):
    """A folder named like another plus digits ("Kicks", "Kicks2") sorts without error."""
    for folder in ("Kicks", "Kicks2", "Kicks 10", "Kicks 9"):
        _touch(tmp_path / "Box" / folder, ["a.wav"])
    set_libraries({"Test Library": tmp_path})
    set_last_search_results([("/old/search/result.wav", "Test Library")])

    text = await list_all_samples_in_folder("Box")

    assert "(showing 4 of 4)" in text
    assert [Path(p).parent.name for p, _ in get_last_search_results()] == [
        "Kicks", "Kicks2", "Kicks 9", "Kicks 10",
    ]


@pytest.mark.asyncio
async def test_listing_copes_with_a_file_named_like_another_plus_digits(tmp_path):
    _touch(tmp_path / "Box", ["kick.wav", "kick.wav2.wav", "kick.wav10.wav"])
    set_libraries({"Test Library": tmp_path})

    text = await list_all_samples_in_folder("Box")

    assert "(showing 3 of 3)" in text


@pytest.mark.asyncio
async def test_listing_copes_with_a_superscript_digit_in_a_name(tmp_path):
    """A character like a superscript 2 is a "digit" to Python but not a number."""
    _touch(tmp_path / "Box" / "Vol 1\u00b2", ["Loop 1\u00b23.wav", "Loop 2.wav"])
    set_libraries({"Test Library": tmp_path})

    text = await list_all_samples_in_folder("Box")

    assert "(showing 2 of 2)" in text


@pytest.mark.asyncio
async def test_listing_sorts_ignoring_capitals(tmp_path):
    _touch(tmp_path / "Box", ["a_one.wav", "B_two.wav", "c_three.wav"])
    set_libraries({"Test Library": tmp_path})

    await list_all_samples_in_folder("Box")

    assert [Path(p).name for p, _ in get_last_search_results()] == [
        "a_one.wav", "B_two.wav", "c_three.wav",
    ]


@pytest.mark.asyncio
async def test_listing_stops_reading_when_the_time_limit_fires(tmp_path, monkeypatch):
    _touch(tmp_path / "Big", [f"Loop {i}.wav" for i in range(1, 21)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(_shared, "SEARCH_DEADLINE_SECONDS", 0.0)

    text = await list_all_samples_in_folder("Big")

    # One file was read, then the walk stopped: the count says exactly that.
    assert "(showing 1 of at least 1)" in text


@pytest.mark.asyncio
async def test_a_listing_cut_short_before_any_sample_does_not_say_nothing_is_there(
    tmp_path, monkeypatch
):
    """The limit can fire on a junk sidecar file before a real sample is seen."""
    (tmp_path / "Box").mkdir()
    (tmp_path / "Box" / "._sidecar.wav").write_bytes(b"\x00\x05\x16\x07")
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(_shared, "SEARCH_DEADLINE_SECONDS", 0.0)

    text = await list_all_samples_in_folder("Box")

    assert "No samples found in folder 'Box' yet." in text
    assert LISTING_TRUNCATION_NOTE in text
    assert "across any library" not in text


# --- The saved order is the printed order in EACH section ---


@pytest.fixture
def alternating_near_misses_library(tmp_path):
    """One full match, and near misses whose ranking alternates between folders."""
    _write_unique(tmp_path / "Pack A", ["kick_808.wav"])
    _write_unique(tmp_path / "Pack A", ["kick_a.wav", "kick_aa.wav"])
    _write_unique(tmp_path / "Pack B", ["kick_b.wav", "kick_bb.wav"])
    set_libraries({"Test Library": tmp_path})
    return tmp_path


@pytest.mark.asyncio
async def test_near_miss_numbers_mean_the_file_beside_them(
    alternating_near_misses_library, tmp_path_factory
):
    ranked_near = [
        p for p, _ in search_libraries("kick 808", 100, allow_partial=True).near_misses
    ]

    text = await search_samples("kick 808")

    saved_near = [p for p, _ in get_last_search_results()][1:]
    assert len(ranked_near) == 4
    # Guard: the near-miss section really was regrouped.
    assert saved_near != ranked_near
    assert sorted(saved_near) == sorted(ranked_near)
    await _assert_every_number_is_the_file_beside_it(text, tmp_path_factory)


@pytest.fixture
def alternating_detected_library(tmp_path):
    """Four real loops with no tempo in the name; the ranking alternates folders."""
    _write_loop(tmp_path / "Pack A" / "amen_a.wav", seed=0)
    _write_loop(tmp_path / "Pack B" / "amen_b.wav", seed=1)
    _write_loop(tmp_path / "Pack A" / "amen_aa.wav", seed=2)
    _write_loop(tmp_path / "Pack B" / "amen_bb.wav", seed=3)
    set_libraries({"Test Library": tmp_path})
    return tmp_path


@pytest.mark.asyncio
async def test_detected_section_numbers_mean_the_file_beside_them(
    alternating_detected_library, tmp_path_factory
):
    ranked = [
        p
        for p, _ in search_libraries(
            "", 300, bpm_filter=BpmTarget(170.0, 178.0), allow_unlabelled=True
        ).matches
    ]

    text = await search_samples_by_bpm("", min_bpm=170, max_bpm=178)

    saved = [p for p, _ in get_last_search_results()]
    assert len(ranked) == 4 and len(saved) == 4
    assert saved != ranked  # guard: the detected section was regrouped
    assert sorted(saved) == sorted(ranked)
    await _assert_every_number_is_the_file_beside_it(text, tmp_path_factory)


# --- An empty reply clears the saved list, in every tool that can give one ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "empty_search",
    [
        lambda: search_samples("nonexistent_xyzzy"),
        lambda: search_samples_by_bpm("nonexistent_xyzzy"),
        lambda: search_samples_by_bpm("nonexistent_xyzzy", min_bpm=170, max_bpm=178),
    ],
    ids=["search", "tempo without a range", "tempo with a range"],
)
async def test_a_search_with_no_results_clears_the_saved_list(
    drums_library, empty_search
):
    await search_samples("kick")
    assert get_last_search_results()

    text = await empty_search()

    assert "No samples found" in text
    assert get_last_search_results() == []


# --- "at least" and the time-limit note survive in every layout ---


@pytest.mark.asyncio
async def test_near_miss_section_says_at_least_when_cut_short(
    sections_library, monkeypatch
):
    _cut_short(monkeypatch)

    text = await search_samples("kick 808")

    assert (
        "Near misses — at least 4 files matched 'kick' but not '808' "
        "(showing 4 of at least 4):"
    ) in text


@pytest.mark.asyncio
async def test_labelled_heading_says_at_least_when_cut_short(
    labelled_and_detected_library, monkeypatch
):
    _cut_short(monkeypatch)

    text = await search_samples_by_bpm("", min_bpm=170, max_bpm=178)

    assert "Labelled (170-178 BPM) (4 of at least 4 files)" in text


@pytest.mark.asyncio
async def test_tempo_search_without_a_range_carries_the_time_limit_note(
    alternating_library, monkeypatch
):
    _cut_short(monkeypatch)

    text = await search_samples_by_bpm("kick")

    assert TRUNCATION_NOTE in text


@pytest.mark.asyncio
async def test_no_confirmed_matches_reply_carries_the_time_limit_note(
    tmp_path, monkeypatch
):
    _touch(tmp_path / "Shakers", [f"shaker_plain_{i}.wav" for i in range(3)])
    set_libraries({"Test Library": tmp_path})
    _cut_short(monkeypatch)

    text = await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178)

    assert text.startswith("No confirmed matches for 'shaker' (170-178 BPM).")
    assert text.endswith(TRUNCATION_NOTE)


@pytest.mark.asyncio
async def test_one_unseen_match_is_worded_in_the_singular(tmp_path, monkeypatch):
    _touch(tmp_path / "Shakers", [f"shaker_plain_{i}.wav" for i in range(3)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(search_module, "CANDIDATE_POOL_SIZE", 2)

    text = await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178)

    assert text.endswith("Another 1 match with no BPM in the name was not looked at.")


@pytest.mark.asyncio
async def test_unseen_count_is_a_minimum_when_the_search_was_cut_short(
    tmp_path, monkeypatch
):
    _touch(tmp_path / "Shakers", [f"shaker_plain_{i}.wav" for i in range(5)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(search_module, "CANDIDATE_POOL_SIZE", 2)
    _cut_short(monkeypatch)

    text = await search_samples_by_bpm("shaker", min_bpm=170, max_bpm=178)

    assert "At least another 3 matches with no BPM in the name were not looked at." in text


@pytest.mark.asyncio
async def test_a_pool_of_undecodable_files_still_reports_the_matches_left_out(
    tmp_path, monkeypatch, write_ableton_aifc
):
    """The pool holds four files no detector can read, so nothing is decoded and
    nothing is offered; five ordinary files sit outside it, unseen."""
    (tmp_path / "Loops").mkdir()
    for i in range(4):
        write_ableton_aifc(tmp_path / "Loops" / f"x{i}.aif")
    _touch(tmp_path / "Loops", [f"plain_loop_wav_{i}.wav" for i in range(5)])
    set_libraries({"Test Library": tmp_path})
    monkeypatch.setattr(search_module, "CANDIDATE_POOL_SIZE", 4)

    text = await search_samples_by_bpm("", min_bpm=170, max_bpm=178)

    assert text.startswith("No samples found matching '' (170-178 BPM)")
    assert text.endswith("5 matches with no BPM in the name were not looked at.")


# --- Names, paths and copy order ---


def test_a_mac_name_containing_a_backslash_is_not_taken_for_a_windows_path():
    path = f"{LIB}/Pack A/kick\\01.wav"

    text, _ = render_files([ListedFile(path, "Test Library")])

    assert text.splitlines()[0] == f"[Test Library] {LIB}/Pack A/"
    assert text.splitlines()[1] == "1. kick\\01.wav"


def test_error_text_that_python_quotes_with_escapes_loses_the_full_path():
    """soundfile quotes the path with repr(): a Windows path comes out with every
    backslash doubled, and a path holding both kinds of quote mark gets escapes."""
    windows = str(PureWindowsPath("C:/Test Library/Pack A/broken.wav"))
    quoted = f"{LIB}/It's \"Pack\"/broken.wav"
    files = [
        ListedFile(windows, "Test Library", f"Unable to detect (Error opening {windows!r}: x)"),
        ListedFile(quoted, "Test Library", f"Unable to detect (Error opening {quoted!r}: x)"),
    ]
    assert repr(quoted)[1:-1] != quoted  # the fixture really does escape

    text, _ = render_files(files)

    assert text.count("Pack A") == 1
    assert text.count("It's") == 1
    assert text.count("Error opening 'broken.wav'") == 2


@pytest.mark.asyncio
async def test_collect_samples_previews_the_same_files_in_the_same_order(
    tmp_path, tmp_path_factory
):
    _touch(tmp_path / "Pack A", [f"kick_{i:02d}.wav" for i in range(60)])
    set_libraries({"Test Library": tmp_path})
    destination = tmp_path_factory.mktemp("preview_destination")

    preview = await collect_samples("kick", str(destination), max_results=5)

    listed = [line.strip() for line in preview.splitlines() if line.strip()[:1].isdigit()]
    assert listed == [f"{n}. kick_{n - 1:02d}.wav (Test Library)" for n in range(1, 6)]
