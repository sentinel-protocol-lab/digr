"""Shared utilities for all tools: search engine, file helpers, state cache."""

import errno
import hashlib
import heapq
import json
import ntpath
import os
import re
import secrets
import shutil
import string
import sys
import threading
import time
import unicodedata
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

try:
    import fcntl
except ImportError:  # Windows has no fcntl
    fcntl = None

from ._query import (
    BpmTarget,
    file_tokens,
    label_bpm,
    match_query,
    parse_query,
    prefilter_hits,
    prefilter_probes,
    rank_key,
    strip_separators,
    with_bpm_filter,
)

# Supported audio and MIDI file extensions, as suffixes rather than glob
# patterns: search makes ONE traversal and tests each filename against this
# set, instead of one rglob pass per extension. The set is the shared
# definition of "a file Digr can work with" -- browse.py still keeps its own
# hardcoded copies and should be pointed here.
AUDIO_SUFFIXES = frozenset({".wav", ".aif", ".aiff", ".mp3", ".flac", ".ogg"})
MIDI_SUFFIXES = frozenset({".mid", ".midi"})
SAMPLE_SUFFIXES = AUDIO_SUFFIXES | MIDI_SUFFIXES

# str.endswith takes a tuple and does the whole test in C, which is what the
# per-file check in the walk actually uses. Sorted only for a stable repr.
_SUFFIX_MATCH = tuple(sorted(SAMPLE_SUFFIXES))

# The most recent results list printed, by any chat.
_last_search_results: list[tuple[str, str]] = []  # [(path, library_name), ...]


class SavedList(NamedTuple):
    """A numbered list as it was printed, and what produced it."""

    results: list[tuple[str, str]]
    label: str


# Chats in one app talk to the same running Digr, and nothing in a request says
# which chat it came from. So each list gets a code of its own, and copying by number
# needs the code: "the last list" could be another chat's. Oldest first.
_saved_lists: dict[str, SavedList] = {}
MAX_SAVED_LISTS = 50

# Letters only, so a code can never be read as a number, and no vowels, so it
# never spells a word.
_CODE_LETTERS = "bcdfghjkmnpqrstvwxz"
_CODE_LENGTH = 5

# Moving and renaming change the user's own files, so neither happens without
# the code its preview printed. Each code stands for exactly what that preview
# showed, and works once. Oldest first.
MAX_PREVIEWS = 50


class Preview(NamedTuple):
    """What a preview's code stands for, and what its card shows."""

    action: str
    changes: tuple
    inside: str
    button: str = ""
    other: str = "Cancel"
    text: str = ""
    # Made for an app that shows cards, so only a press on the card approves it,
    # whichever app asks.
    for_card: bool = False

    @property
    def promise(self) -> str:
        """One digest of everything the yes covers."""
        return _fingerprint((self.action, self.changes, self.inside))


_previews: dict[str, Preview] = {}


@dataclass
class ToolCall:
    """What Digr knows about the tool call it is answering."""

    # Whether the app said, when it connected, that it shows cards.
    shows_cards: bool = False
    preview_code: str = ""
    # The preview this call may not go ahead with yet, and whether the user
    # turned it down on its card.
    held_back: str = ""
    turned_down: bool = False
    for_assistant: list[str] = field(default_factory=list)
    # Names of files and folders in the preview that have a line break in them.
    broken_names: set[str] = field(default_factory=set)


# Set around every call the server answers; None when a tool is run directly.
current_call: ContextVar[ToolCall | None] = ContextVar("digr_tool_call", default=None)

# Where programs are usually installed. Going by place and not by product means
# no program has to be known by name. ProgramData is where many Windows programs
# keep the content they install. Content a program puts anywhere else, such as
# /Library on a Mac, is not recognised.
_PROGRAM_FOLDERS = ("/Applications", "/usr", "/opt", "/snap")
_PROGRAM_FOLDER_VARIABLES = (
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA",
)

# Libraries dict set at server startup from config
_libraries: dict[str, Path] = {}

# --- Audio stack warm-up state ---
# The audio tools (analyze_sample, search_samples_by_bpm, rename_with_metadata)
# need numpy/scipy/soundfile. Importing that stack is only a few seconds on the
# MAIN thread -- but where and when the import happens matters enormously:
#   * lazily, on the first audio call -> it sits on Claude Desktop's 240s tool-call
#     path and a slow cold load blows the timeout (first BPM search hangs);
#   * on a BACKGROUND daemon thread -> a C-extension import there starves for the
#     GIL against the idle asyncio/stdio loop and can stall for MINUTES (observed
#     on Windows: a 56-minute idle stall that only finished once tool-call
#     traffic woke the loop) -- NOT antivirus; the same import is ~seconds on
#     the main thread.
#   * synchronously BEFORE the transport starts reading stdio -> a slow cold
#     import (old/cold hardware) delays the `initialize` reply past the
#     client's own connect-handshake timeout, and the client gives up before
#     the server ever answers -- observed for real on a customer Mac ("could
#     not attach to MCP server").
#
# So the import is done ONCE, SYNCHRONOUSLY, on the MAIN thread, but scheduled
# to start just AFTER the transport is already up -- see server.py's
# _audio_warmup_lifespan, which lets `initialize` get answered first and then
# runs warm_audio_stack() as a lifespan task. Two pieces live here:
#   1. warm_audio_stack() does the main-thread import, times it, and sets
#      _audio_ready.
#   2. audio_warming_message() is a belt-and-suspenders gate: if an audio call
#      arrives before _audio_ready is set (the import is still running, or a
#      request queued up behind it) it returns a fast "still warming up" note
#      instead of blocking, so an audio tool can never hang on a cold import.
_audio_ready = threading.Event()  # set once the warm-up import attempt completes


def _log_warmup(message: str) -> None:
    """Print a timestamped warm-up line to stderr.

    MCPServer/stdio forwards the server's stderr into the client's MCP log, so
    these lines are how we observe the real cold-import cost on a customer
    machine without attaching a debugger.
    """
    print(f"[digr audio-warmup] {message}", file=sys.stderr, flush=True)


def warm_audio_stack() -> None:
    """Import the heavy audio stack once, timing it, then flag it ready.

    Called SYNCHRONOUSLY on the MAIN thread, as a lifespan task scheduled
    from server.py's _audio_warmup_lifespan (after `initialize` has had a
    head start, not before it) -- never on a background thread, where a
    C-extension import starves for the GIL and can stall for minutes.
    Importing ``_audio_analysis`` pulls in numpy + scipy + soundfile, forcing
    their native code to load now. ``_audio_ready`` is set in a ``finally``
    so it fires on SUCCESS OR FAILURE: a free-tier install (no ``[audio]``
    extras) must not leave the tools stuck on "warming up" -- it falls
    through to ``_require_audio`` which raises the proper "install the
    extras" error, and the synchronous import fails fast so it never delays
    a free-tier startup.
    """
    start = time.monotonic()
    _log_warmup("starting cold import of numpy/scipy/soundfile...")
    try:
        from . import _audio_analysis  # noqa: F401  (the import IS the work)
        import numpy  # noqa: F401

        _log_warmup(f"ready after {time.monotonic() - start:.1f}s")
    except Exception as exc:  # free-tier (no extras) or a transient failure
        _log_warmup(f"import failed after {time.monotonic() - start:.1f}s: {exc!r}")
    finally:
        _audio_ready.set()


def audio_warming_message() -> str | None:
    """Return a friendly "still warming up" message if the audio stack isn't
    ready yet, else None so the caller proceeds immediately.

    This is a single instant check -- it never waits. That's deliberate: an
    in-process wait here can stall on Python's GIL while the warm-up thread is
    mid-import (numpy/scipy's C extensions hold it for long stretches), so a
    "bounded wait" can silently degrade into an unbounded one. Returning
    immediately guarantees the tool call itself is always fast; the cost is
    that the user must ask again once the engine is warm.
    """
    if _audio_ready.is_set():
        return None
    _log_warmup("an audio tool was called before warm-up finished; asked to retry")
    return (
        "Digr's audio engine is still warming up -- a one-time background load "
        "of the BPM/key-detection libraries that runs when Digr starts. This is "
        "normal and it is loading correctly; it can take a while the first time "
        "on Windows (antivirus scans the libraries on first load). Do NOT "
        "restart Digr or Claude -- that would start the load over. Just wait a "
        "moment and ask me to try again; it will be instant once warm-up "
        "finishes."
    )


def set_libraries(libraries: dict[str, Path]) -> None:
    """Set the active sample libraries. Called once at server startup."""
    global _libraries
    _libraries = dict(libraries)


def get_libraries() -> dict[str, Path]:
    """Get the active sample libraries."""
    return _libraries


def add_library_entry(name: str, path: Path) -> None:
    """Add a library to the in-memory store AND persist it to config.yaml."""
    global _libraries
    _libraries[name] = path
    _save_libraries_to_config()


def remove_library_entry(name: str) -> bool:
    """Remove a library from the in-memory store AND persist the change. Returns True if found.

    The path is also recorded as excluded, otherwise auto-detect would find it
    again on the next start and the removal would silently undo itself.
    """
    global _libraries
    if name not in _libraries:
        return False
    removed_path = _libraries.pop(name)
    _save_libraries_to_config(exclude_path=removed_path)
    return True


def _save_libraries_to_config(exclude_path: Path | None = None) -> None:
    """Persist the current libraries dict (and any newly excluded path) to config.yaml."""
    from ..platform_detect import default_config_path

    try:
        import yaml
    except ImportError:
        yaml = None

    config_path = default_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)

    # Read existing config to preserve other settings
    existing: dict = {}
    if config_path.exists():
        content = config_path.read_text(encoding="utf-8")
        if yaml is not None:
            try:
                existing = yaml.safe_load(content) or {}
            except Exception:
                existing = {}

    existing["libraries"] = {name: str(p) for name, p in _libraries.items()}

    if exclude_path is not None:
        excluded = existing.get("excluded_paths")
        if not isinstance(excluded, list):
            excluded = []
        if str(exclude_path) not in excluded:
            excluded.append(str(exclude_path))
        existing["excluded_paths"] = excluded

    if yaml is not None:
        config_path.write_text(
            yaml.dump(existing, default_flow_style=False, sort_keys=False),
            encoding="utf-8",
        )
    else:
        # Fallback: write as JSON if pyyaml not available
        import json

        config_path.with_suffix(".json").write_text(
            json.dumps(existing, indent=2), encoding="utf-8"
        )


def _new_code() -> str:
    """A random code that nothing else is using."""
    code = ""
    while not code or code in _saved_lists or code in _previews:
        code = "".join(secrets.choice(_CODE_LETTERS) for _ in range(_CODE_LENGTH))
    return code


def set_last_search_results(results: list[tuple[str, str]], label: str = "") -> str:
    """Save a printed list and return the code that gets it back.

    ``label`` says what produced it ("search for 'kick'"), so a preview can name
    it. An empty list has nothing to pick from and gets no code. Exactly the same
    list printed again keeps its code; any difference in the files or their order
    makes it a new list, so an old code never changes what its numbers mean.

    Codes are random rather than counted, because Digr forgets its lists when it
    restarts: a counted code from before would then point at a new search.
    """
    global _last_search_results
    _last_search_results = results
    if not results:
        return ""
    saved = SavedList(results, label)
    code = next((known for known, kept in _saved_lists.items() if kept == saved), "")
    # Taken out and put back, so a list in use again counts as the newest.
    _saved_lists.pop(code, None)
    code = code or _new_code()
    _saved_lists[code] = saved
    while len(_saved_lists) > MAX_SAVED_LISTS:
        del _saved_lists[next(iter(_saved_lists))]
    return code


def get_saved_list(code: str) -> SavedList | None:
    """The list saved under ``code``, or None."""
    return _saved_lists.get(code.strip().lower())


def file_state(path: Path) -> tuple[int, int] | None:
    """The size and date that tell one version of a file from another."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns)


def _as_shown(action: str, changes: list[tuple[Path, Path]], contents: tuple = ()) -> tuple:
    """Everything a preview promised: each file as it is now, and its new path.

    The real folder is kept beside the path as typed, because a shortcut can be
    pointed somewhere else and still read the same. ``contents`` is everything
    inside a folder being moved, so a yes covers exactly what was shown. Only
    its fingerprint is kept: a folder can hold tens of thousands of files, and
    up to ``MAX_PREVIEWS`` previews wait at once.
    """
    return (
        action,
        tuple(
            (str(old), file_state(old), str(new), os.path.realpath(new.parent))
            for old, new in changes
        ),
        _fingerprint(contents),
    )


def _fingerprint(contents: tuple) -> str:
    """A short digest that changes whenever anything in ``contents`` does."""
    return hashlib.sha256(repr(contents).encode("utf-8", "surrogateescape")).hexdigest()


def save_preview(
    action: str, changes: list[tuple[Path, Path]], contents: tuple = (),
    button: str = "", other: str = "Cancel",
) -> str:
    """Remember what a preview showed and return the code that approves it.

    ``button`` and ``other`` are what the card's two buttons say.
    """
    call = current_call.get()
    preview = Preview(
        *_as_shown(action, changes, contents), button, other,
        for_card=bool(call and call.shows_cards),
    )
    code = _new_code()
    # The same preview printed again because its card has no yes keeps its code,
    # or the card already on screen would be answering for another one.
    if call and call.held_back:
        waiting = _previews.get(call.held_back)
        if waiting and waiting.promise == preview.promise:
            code = call.held_back
    _previews[code] = preview
    while len(_previews) > MAX_PREVIEWS:
        del _previews[next(iter(_previews))]
    if call:
        call.preview_code = code
        note_names(path for pair in changes for path in pair)
    return code


def for_assistant(text: str) -> str:
    """The same text, noted as one the card leaves out: codes and instructions
    mean nothing to a user looking at a button."""
    if call := current_call.get():
        call.for_assistant.append(text)
    return text


def ask_for_yes(code: str, then: str) -> str:
    """The lines that ask for the user's yes, and the code that carries it.

    ``then`` says how to go ahead: "call again with confirm=true and ...".
    """
    call = current_call.get()
    if call and call.turned_down:
        return for_assistant(
            f"Preview code: {code}\n"
            "The user turned this down on its card. Leave it alone, and make a new preview "
            "only if they ask for it again."
        )
    if call and call.shows_cards:
        return for_assistant(
            f"Preview code: {code}\n"
            "ACTION REQUIRED: Call show_confirmation_card with this preview_code, unless its "
            "card is already on screen. Then stop and wait: only the user's press on the card "
            f"counts, not a yes in the chat. Once they have pressed the button, {then}"
        )
    return for_assistant(
        f"Preview code: {code}\n"
        "ACTION REQUIRED: Show the user this preview and ask for their go-ahead. Only after "
        f"they say yes, {then}"
    )


# What a file's name can hold that would change how the card reads: control
# characters, line breaks, and the marks that turn text back to front. The line
# feed isn't here, because Digr's own lines end with it.
_ODD_CHARACTER = "\N{REPLACEMENT CHARACTER}"
_ODD_CHARACTERS = {
    c: _ODD_CHARACTER
    for c in (
        *range(0x09), *range(0x0B, 0x20), *range(0x7F, 0xA0), 0x2028, 0x2029,
        *range(0x202A, 0x202F), *range(0x2066, 0x206A),
    )
}


def note_names(paths: Iterable[Path | str]) -> None:
    """Note the names a preview prints, so that one with a line break in it
    can't add a line of its own to the card."""
    if call := current_call.get():
        for path in paths:
            if "\n" in str(path):
                call.broken_names.update(part for part in Path(path).parts if "\n" in part)


def keep_card_text(call: ToolCall, reply: str) -> None:
    """Keep the preview a call printed, for its card: all of it but the lines
    marked ``for_assistant``, and with every odd character in a name showing."""
    preview = _previews.get(call.preview_code)
    if preview is None:
        return
    for lines in call.for_assistant:
        reply = reply.replace(lines, "")
    for name in sorted(call.broken_names, key=len, reverse=True):
        reply = reply.replace(name, name.replace("\n", _ODD_CHARACTER))
    reply = reply.translate(_ODD_CHARACTERS)
    text = re.sub(r"\n{3,}", "\n\n", reply).strip("\n")
    _previews[call.preview_code] = preview._replace(text=text)


def get_preview(code: str) -> Preview | None:
    """The preview waiting under ``code``, or None."""
    return _previews.get(code.strip().lower())


def why_not_approved(
    code: str, action: str, changes: list[tuple[Path, Path]], contents: tuple = ()
) -> str:
    """Why these changes may not go ahead, or "" when their preview was shown.

    An accepted code is used up here, so one preview allows one run.
    """
    code = code.strip().lower()
    if not code:
        return "no preview code was given"
    if code not in _previews:
        return f"no preview is waiting with the code '{code}'"
    shown = _previews[code]
    if shown[:2] != _as_shown(action, changes)[:2]:
        return (
            "the files, their new places or their names are not the ones in that preview, "
            "or a file was edited since"
        )
    if shown.inside != _fingerprint(contents):
        return "something inside the folder was added, removed or changed since that preview"
    if reason := _no_yes_on_the_card(code, shown):
        return reason
    del _previews[code]
    return ""


def _no_yes_on_the_card(code: str, shown: Preview) -> str:
    """Why the card doesn't allow this preview, or "" when it does.

    In an app that shows cards, the user's press is the only yes: a code alone
    can come from the assistant. The same goes for a preview made for such an
    app, whichever app asks. Elsewhere there is no card to ask.
    """
    call = current_call.get() or ToolCall()
    if not call.shows_cards and not shown.for_card:
        return ""
    # Imported here because that module needs this one first.
    from . import _rename_log

    # Only where the card is on screen. An app without cards gets a preview of
    # its own, with its own code, and asks the user itself.
    if call.shows_cards:
        call.held_back = code
    try:
        answer = _rename_log.take_answer(code, shown.promise)
    except (_rename_log.HistoryError, OSError) as e:
        return f"the user's answer on the card could not be read ({e})"
    if answer == _rename_log.APPROVED:
        call.held_back = ""
        return ""
    if answer == _rename_log.CANCELLED:
        call.turned_down = True
        return f'the user pressed "{shown.other}" on its card'
    if answer == _rename_log.RAN_OUT:
        # A new code for the preview that follows: with the old one, the
        # assistant could take the answered card for one still waiting.
        call.held_back = ""
        del _previews[code]
        return (
            "the user's yes has run out: it lasts "
            f"{_rename_log.YES_LASTS_MINUTES} minutes from the press"
        )
    return "the user has not pressed the button on its card"


def installed_program(path: Path) -> str:
    """The installed program's folder that ``path`` is inside, or ""."""
    roots = [Path(folder) for folder in _PROGRAM_FOLDERS]
    roots += [Path(os.environ[v]) for v in _PROGRAM_FOLDER_VARIABLES if os.environ.get(v)]
    written = Path(os.path.abspath(path))
    # A library can be a shortcut to a folder inside a program.
    real = Path(os.path.realpath(written.parent)) / written.name
    for full in (written, real):
        for folder in reversed(full.parents):
            if folder.suffix.lower() == ".app":
                return str(folder)
            # The folder just below one of the roots is the program's own.
            if any(_name_key(folder.parent) == _name_key(root) for root in roots):
                if folder != folder.parent:
                    return str(folder)
    return ""


def get_last_search_results() -> list[tuple[str, str]]:
    """Get the cached search results."""
    return _last_search_results


def is_junk_path(file_path: Path) -> bool:
    """True for metadata litter that only looks like a sample.

    When audio is zipped or copied on a Mac and unpacked on another
    filesystem, two kinds of junk appear with audio-looking names:
    AppleDouble sidecar files (``._Track.wav``) and the ``__MACOSX``
    folder. They carry an audio extension but contain no audio, so they
    must never be searched, counted, analysed, or organised as samples.

    A third kind comes from Ableton itself: every installed Pack has an
    ``Ableton Folder Info`` housekeeping folder (Properties.cfg,
    Metadata.cfg, Sample Reference.als, and a ``Previews`` tree of Live's
    own preset-preview clips). The subfolder names under it vary per pack,
    so the folder name itself is the only reliable anchor -- everything
    beneath it is pack housekeeping, never something a producer wants
    returned as a sample.
    """
    if file_path.name.startswith("._"):
        return True
    if "__MACOSX" in file_path.parts:
        return True
    return "Ableton Folder Info" in file_path.parts


@dataclass
class SearchOutcome:
    """Results of one search, plus what to say when nothing matched fully.

    ``partial`` is the Stage 8 fallback: when no file satisfied every term we
    return the files that satisfied the largest subset, and name which term
    was dropped, instead of a dead end.

    ``near_misses`` is the same idea when full matches DO exist -- they lead,
    and the best near-misses follow them under their own heading. Returning
    only the full matches lets a single incidental full-AND hit suppress the
    whole near-miss set, which answers the query worse than a library that did
    not contain that one file would have.
    ``matched_terms`` / ``missing_terms`` / ``partial_total`` describe whichever
    near-miss group is being shown, in either mode.

    ``deadline_reached`` says the walk was cut short by the wall-clock ceiling
    before every library was seen. It exists so the tools can SAY SO: a
    truncated search that reads like a complete one is the defect this whole
    module was rewritten to remove.

    ``total_matches`` is how many files satisfied EVERY term, counted in the
    walk. It is not ``len(matches)``: ``matches`` is only the best few, and
    the heap behind it keeps just the top ``per_library_cap`` per library, so
    counting either would understate the real number. Near-misses are not in
    it. ``labelled_total`` is the part of it that carries a tempo label in
    range, counted only when a tempo filter is set (0 otherwise).
    """

    matches: list[tuple[str, str]]
    partial: bool = False
    matched_terms: tuple[str, ...] = ()
    missing_terms: tuple[str, ...] = ()
    partial_total: int = 0
    deadline_reached: bool = False
    near_misses: list[tuple[str, str]] = field(default_factory=list)
    total_matches: int = 0
    labelled_total: int = 0


# The most near-misses shown UNDER real full matches. A handful is enough to
# say "these dropped a word"; more would bury the exact hits the user asked
# for. It does not apply when nothing matched every word -- then the
# near-misses ARE the result and fill the whole list.
NEAR_MISS_LIMIT = 10

# Wall-clock ceiling on one search across ALL libraries.
#
# The per-library cap used to bound time as well as memory, and it did so by
# BIASING the results -- stopping the walk meant the answer was "the first N
# files", never "the best N". The heap below bounds memory on its own, so the
# cap is out of the timing business and this takes over: a limit that costs
# completeness only when it actually fires, and says so when it does.
#
# 60s is deliberately loose. A full ranked walk of a 351k-file library on a
# warm USB SSD measured ~3.5s typical and ~8.2s for a query matching most of
# the library -- and that drive is close to BEST case.
# The number that matters at the other end is Claude Desktop's 240s tool-call
# timeout: this has to fire well before that, so a cold or network drive
# degrades into a ranked partial answer instead of a dead client. Do NOT tune
# it down towards the measured figures; they are not the bad case.
SEARCH_DEADLINE_SECONDS = 60.0


def _ignore_walk_error(error: OSError) -> None:
    """Swallow an unreadable directory and let the traversal continue.

    With one walk per library instead of one per extension, an exception that
    escapes would abandon the ENTIRE library -- a single permission-denied
    subtree would silently cost every result below it. os.walk's onerror hook
    keeps the failure local to the directory that raised.
    """


def walk_samples(library: Path):
    """Yield ``(path, path_relative_to_library)`` for every sample under ``library``.

    ONE traversal, filtered by suffix -- replacing a pass per extension. That
    was not only ~5x slower on a real library, it also gave the extensions an
    ORDER: ``*.mid`` was globbed seventh of eight, so on a library that is
    half MIDI the per-library cap was routinely spent on .wav files before a
    single .mid was seen. There is no ordering left to starve.

    The suffix test is case-insensitive, where ``rglob("*.wav")`` was not. On
    the measured library that alone makes 83 previously invisible files
    searchable.

    The relative path is yielded alongside because the prefilter needs the
    same text ``file_tokens`` sees -- folders relative to the library root, so
    the machine's own path can never contribute a match.
    """
    root = str(library)
    for dirpath, _dirnames, filenames in os.walk(root, onerror=_ignore_walk_error):
        dir_path = Path(dirpath)
        relative_dir = os.path.relpath(dirpath, root)
        prefix = "" if relative_dir == "." else f"{relative_dir}/"
        for filename in filenames:
            if filename.lower().endswith(_SUFFIX_MATCH):
                yield dir_path / filename, prefix + filename


class _WorstFirst:
    """A ``rank_key`` with its ordering REVERSED, for use in a heap.

    ``heapq`` is a min-heap and ``rank_key`` ascends from best to worst, so a
    plain heap would keep the best entry at the root -- the opposite of what a
    bounded top-K needs. Reversing ``__lt__`` puts the WORST kept entry at the
    root, which is the one a better candidate should evict.

    The key carries the path as its last element. ``terms`` rides alongside
    because the display has to say WHICH words a near-miss dropped, and that
    cannot be recovered from the key.
    """

    __slots__ = ("key", "terms")

    def __init__(
        self, key: tuple[int, float, int, str], terms: frozenset[int]
    ) -> None:
        self.key = key
        self.terms = terms

    def __lt__(self, other: "_WorstFirst") -> bool:
        return self.key > other.key


def _rank_paths(scored: list[tuple[float, str, int]]) -> list[str]:
    """Order one library's hits by the shared ``rank_key``."""
    return [
        path
        for _, path, _ in sorted(scored, key=lambda s: rank_key(s[0], s[1], s[2]))
    ]


def _balance_across_libraries(
    library_matches: dict[str, list[str]], max_results: int
) -> list[tuple[str, str]]:
    """Distribute results evenly across libraries, then fill the remainder."""
    num_libs = len(library_matches)
    per_lib = max(1, max_results // num_libs)
    matches: list[tuple[str, str]] = []

    for lib_name, paths in library_matches.items():
        for path in paths[:per_lib]:
            matches.append((path, lib_name))

    remaining = max_results - len(matches)
    if remaining > 0:
        for lib_name, paths in library_matches.items():
            for path in paths[per_lib:]:
                if remaining <= 0:
                    break
                matches.append((path, lib_name))
                remaining -= 1

    return matches


def search_libraries(
    keyword: str,
    max_results: int,
    per_library_cap: int | None = None,
    allow_partial: bool = False,
    bpm_filter: BpmTarget | None = None,
    allow_unlabelled: bool = False,
) -> SearchOutcome:
    """Search all libraries with the plain-English engine (see ``_query``).

    ``allow_partial`` is opt-in and only the search tools set it. ``bpm_filter``
    is opt-in and set ONLY by ``search_samples_by_bpm`` -- it folds a tempo
    range into matching as one more required term, via the same constructor a
    typed range uses (``_query.with_bpm_filter``), so the two paths can never
    behave differently. ``allow_unlabelled`` additionally admits files with
    no tempo marker of their own as detection CANDIDATES, and is
    likewise set ONLY by ``search_samples_by_bpm``. The organise tools share
    this engine but COPY AND MOVE files, so neither opt-in flag may ever reach
    them -- quietly filtering or widening what they act on would touch files
    the user never asked for.
    """
    spec = parse_query(keyword)
    if bpm_filter is not None:
        spec = with_bpm_filter(spec, bpm_filter, allow_unlabelled=allow_unlabelled)
    if not spec.terms:
        return SearchOutcome(matches=[])

    if per_library_cap is None:
        per_library_cap = max(max_results, 50)
    per_library_cap = max(1, per_library_cap)

    # One group per term the prefilter can actually test. A term carrying a
    # tempo target gets none, so a shortfall here means some term was never
    # asked about and the filter's verdict is weaker than the matcher's.
    probe_groups = prefilter_probes(spec)
    untested_terms = len(probe_groups) < len(spec.terms)

    library_matches: dict[str, list[str]] = {}
    near_miss_paths: dict[str, list[tuple[float, str, int, frozenset[int]]]] = {}
    # Every near-miss candidate is COUNTED, not kept. The count is what the
    # user is told ("2,500 files matched ... but not ..."), and counting is
    # free; only the handful actually shown has to survive the heap.
    group_counts: dict[frozenset[int], int] = {}
    group_scores: dict[frozenset[int], float] = {}
    total_matches = 0
    labelled_total = 0
    deadline = time.monotonic() + SEARCH_DEADLINE_SECONDS
    deadline_reached = False

    for library_name, library in _libraries.items():
        if deadline_reached:
            break
        if not library.exists():
            continue

        # Bounded top-K by rank_key. The walk NEVER stops early for it: the
        # heap holds the best `per_library_cap` seen so far and a later,
        # better file evicts the worst one. That is the whole defect -- the
        # old code kept the first N and threw the rest away unread, so on any
        # library bigger than the cap the "ranking" only ever ordered an
        # arbitrary traversal-order prefix.
        best: list[_WorstFirst] = []
        folder_cache: dict = {}
        for file_path, relative in walk_samples(library):
            stripped = strip_separators(relative)
            hits = prefilter_hits(probe_groups, stripped)
            could_match_all = hits == len(probe_groups)
            # The partial fallback needs a LOWER bar than a full match: it
            # collects files that satisfied SOME terms. Applying the
            # all-groups test to it would quietly shrink the near-miss pool
            # and change what Stage 8 reports. A term the prefilter could not
            # test might be satisfied on its own, so once one exists every
            # file stays a possible near-miss.
            could_match_some = untested_terms or hits > 0
            # Near-misses are gathered for the WHOLE walk, not only until the
            # first full match. Stopping there lets one incidental full-AND hit
            # hide a larger, better set, and leaves the pool holding whatever
            # the walk reached first -- traversal order in a ranking's clothes.
            if not could_match_all and not (allow_partial and could_match_some):
                continue
            if is_junk_path(file_path):
                continue

            bag = file_tokens(file_path, root=library, folder_cache=folder_cache)
            result = match_query(spec, bag)
            if result.matched:
                # Counted here, for every full match, rather than read back
                # off the heap below: the heap only keeps the best
                # `per_library_cap`, so its size is not the number of matches.
                total_matches += 1
                if bpm_filter is not None and label_bpm(bag, bpm_filter) is not None:
                    labelled_total += 1
            else:
                if not (allow_partial and result.matched_terms):
                    continue
                group_counts[result.matched_terms] = (
                    group_counts.get(result.matched_terms, 0) + 1
                )
                group_scores[result.matched_terms] = (
                    group_scores.get(result.matched_terms, 0.0) + result.score
                )

            # Full matches and near-misses share ONE bounded heap. rank_key
            # puts every full match above every near-miss, so a full match can
            # never be evicted by one -- the ordering does that work, no
            # separate pool and no cap of its own.
            key = rank_key(result.score, str(file_path), len(result.matched_terms))
            if len(best) < per_library_cap:
                heapq.heappush(best, _WorstFirst(key, result.matched_terms))
            elif key < best[0].key:
                heapq.heapreplace(best, _WorstFirst(key, result.matched_terms))

            # Checked after the file, not before it, so a deadline that has
            # already passed still yields the ranked results gathered so far
            # rather than nothing at all.
            if time.monotonic() >= deadline:
                deadline_reached = True
                break

        # rank_key is (-matched_count, -score, len(path), path), so score, path
        # and term count all come straight back out of it.
        full: list[tuple[float, str, int]] = []
        near: list[tuple[float, str, int, frozenset[int]]] = []
        for entry in best:
            count = -entry.key[0]
            row = (-entry.key[1], entry.key[3], count)
            if count == len(spec.terms):
                full.append(row)
            else:
                near.append((*row, entry.terms))

        if full:
            library_matches[library_name] = _rank_paths(full)
        if near:
            near_miss_paths[library_name] = near

    if not group_counts and not library_matches:
        return SearchOutcome(matches=[], deadline_reached=deadline_reached)

    # Stage 8: group near-misses by exactly which terms they satisfied and show
    # the biggest, best subset -- "matched 174 + break but not dark". The group
    # is chosen from the COMPLETE counts, not from the survivors in the heap,
    # so the number the user is told is the real one.
    best_terms: frozenset[int] | None = None
    if group_counts:
        best_terms = max(
            group_counts,
            key=lambda terms: (len(terms), group_counts[terms], group_scores[terms]),
        )

    def _near_miss_slice(budget: int) -> list[tuple[str, str]]:
        if best_terms is None or budget <= 0:
            return []
        by_library = {
            lib: _rank_paths([row[:3] for row in rows if row[3] == best_terms])
            for lib, rows in near_miss_paths.items()
        }
        by_library = {lib: paths for lib, paths in by_library.items() if paths}
        if not by_library:
            return []
        return _balance_across_libraries(by_library, budget)

    describe = {
        "matched_terms": tuple(spec.terms[i].text for i in sorted(best_terms))
        if best_terms is not None
        else (),
        "missing_terms": tuple(
            term.text
            for i, term in enumerate(spec.terms)
            if best_terms is not None and i not in best_terms
        ),
        "partial_total": group_counts.get(best_terms, 0) if best_terms else 0,
    }

    if library_matches:
        matches = _balance_across_libraries(library_matches, max_results)
        # Near-misses fill only what the full matches left over, so a query
        # with plenty of exact hits shows none at all -- and never more than
        # NEAR_MISS_LIMIT, so a single exact hit is not followed by a hundred
        # files that dropped a word. Their real count is still reported.
        return SearchOutcome(
            matches=matches,
            near_misses=_near_miss_slice(
                min(NEAR_MISS_LIMIT, max_results - len(matches))
            ),
            deadline_reached=deadline_reached,
            total_matches=total_matches,
            labelled_total=labelled_total,
            **describe,
        )

    # Nothing matched every term: the near-misses ARE the result, and the
    # wording says so. Unchanged from before.
    return SearchOutcome(
        matches=_near_miss_slice(max_results),
        partial=True,
        deadline_reached=deadline_reached,
        **describe,
    )


def search_all_libraries(
    keyword: str,
    max_results: int,
    per_library_cap: int | None = None,
    bpm_filter: BpmTarget | None = None,
    allow_unlabelled: bool = False,
) -> list[tuple[str, str]]:
    """Search all libraries and return balanced results as (path, library_name) tuples."""
    return search_libraries(
        keyword,
        max_results,
        per_library_cap,
        bpm_filter=bpm_filter,
        allow_unlabelled=allow_unlabelled,
    ).matches


def parse_filepaths(filepaths) -> list[str]:
    """Parse filepaths from various formats.

    Handles: JSON array, pipe-delimited string, newline-delimited, or single path.
    Robust against LLMs that send strings instead of arrays.
    """
    # Already a list
    if isinstance(filepaths, list):
        return [p.strip() for p in filepaths if isinstance(p, str) and p.strip()]

    # String input
    if isinstance(filepaths, str):
        s = filepaths.strip()

        # Try JSON array (e.g., '["path1", "path2"]')
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [
                        p.strip() for p in parsed if isinstance(p, str) and p.strip()
                    ]
            except (json.JSONDecodeError, ValueError):
                pass

        # Try pipe delimiter
        if "|" in s:
            return [p.strip() for p in s.split("|") if p.strip()]

        # Try newline delimiter
        if "\n" in s:
            return [p.strip() for p in s.split("\n") if p.strip()]

        # Single path
        if s:
            return [s]

    return []


def check_destination(destination: str) -> tuple[Path | None, str]:
    """Turn a caller's destination into a full folder path, or say why not.

    Returns ``(path, "")`` when the destination is usable and ``(None, error)``
    when it is not. ``~`` means the home folder. Anything that is still not a
    full path afterwards is refused: a relative name resolves against whatever
    folder the server happens to be running from, which is never where the
    caller meant, and the caller cannot see that folder to notice.

    The path returned is the one to write to AND the one to show, so a reply
    always names the place the files land.
    """
    typed = destination.strip()
    full = typed
    # Only "~" on its own or "~" and a separator. "~name" means another user's
    # home folder, which is never what a producer naming a folder intends, and
    # on Windows it resolves to a place that need not exist.
    if typed == "~" or (typed[:1] == "~" and typed[1:2] in ("/", os.sep)):
        home = os.path.expanduser("~")
        # With no home folder set, "~" comes back unchanged or as the top of
        # the disk, and "~/Brass" must not become "/Brass".
        if not os.path.isabs(home) or home == os.path.dirname(home):
            return None, (
                f"ERROR: '{typed}' starts from the home folder, and the home folder "
                "could not be found. Nothing was copied or moved.\n"
                "Ask where the files should go, and give a full path without '~'."
            )
        full = home + typed[1:]

    if not Path(full).is_absolute():
        return None, (
            f"ERROR: '{typed or '(empty)'}' is not a full folder path, so there is no "
            "way to tell where the files would land. Nothing was copied or moved.\n"
            "Ask where the files should go, and give a full path "
            "(for example ~/Music/Brass sketch, or on Windows "
            "C:\\Users\\name\\Music\\Brass sketch)."
        )

    path = Path(os.path.normpath(full))
    if os.path.exists(path) and not os.path.isdir(path):
        return None, (
            f"ERROR: '{path}' is a file, not a folder. Nothing was copied or moved.\n"
            "Ask which folder the files should go in."
        )
    return path, ""


def is_plain_name(name: str) -> bool:
    """True when ``name`` can only ever be part of a file name.

    Both kinds of slash and the colon are refused on every system, not only
    where they separate folders, so a name behaves the same wherever it is used.
    """
    return not any(c in name for c in "/\\:")


def stays_inside(subfolder: str) -> bool:
    """True when ``subfolder`` lands inside whatever folder it is joined to.

    Nested folders ("Drums/Kicks") are fine. Starting from the top of a disk,
    naming a drive or going up with ".." is not: joining any of those can
    replace or climb out of the folder in front of it.
    """
    parts = subfolder.replace("\\", "/").split("/")
    return ":" not in subfolder and ".." not in parts and not subfolder.startswith(("/", "\\"))


def same_folder(first: Path, second: Path) -> bool:
    """True when two paths are one folder on the disk, however each was typed.

    Asking the disk sees through a shortcut, and through capitals and accents
    wherever the disk itself ignores them. Comparing the text would not.
    """
    try:
        one, two = os.stat(first), os.stat(second)
    except OSError:
        return False
    if one.st_ino and two.st_ino:
        return os.path.samestat(one, two)
    # Some disks have no file numbers, which would make every folder look alike.
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(
        os.path.realpath(second)
    )


def same_contents(first: Path, second: Path) -> bool:
    """True when both files hold exactly the same bytes.

    Anything that cannot be read counts as different: that keeps both files,
    where a wrong "same" would leave one behind.
    """
    try:
        if not (os.path.isfile(first) and os.path.isfile(second)):
            return False
        if os.path.getsize(first) != os.path.getsize(second):
            return False
        with open(first, "rb") as one, open(second, "rb") as two:
            while True:
                chunk = one.read(1024 * 1024)
                if chunk != two.read(1024 * 1024):
                    return False
                if not chunk:
                    return True
    except OSError:
        return False


@dataclass(frozen=True)
class Place:
    """Where one file would land, or why it is left alone.

    ``target`` is the path to write, or None when the file stays where it is.
    ``existing`` is then the file that is already there: the file itself when
    it is in the folder already, otherwise one with the same contents.
    ``problem`` says why a file stays when it is neither: the name asked for
    can't be used. ``chosen`` marks a target named by the user.
    """

    target: Path | None
    existing: Path | None = None
    problem: str = ""
    chosen: bool = False


def _name_key(path: Path) -> str:
    """Equal for two names that most disks treat as one."""
    return unicodedata.normalize("NFC", str(path)).casefold()


# Characters some disk can't hold in a name, replaced in a folder's name
# before it becomes part of a file's.
_UNSAFE_IN_NAMES = frozenset('/\\:*?"<>|')
# The most of a folder's name that goes into a file's name.
FOLDER_LABEL_LENGTH = 40


def folder_label(folder: Path) -> str:
    """A folder's name as it can go into a file's name: "909 Kit"."""
    text = "".join(
        "_" if c in _UNSAFE_IN_NAMES or ord(c) < 32 else c for c in folder.name
    )
    text = text.strip(" .")[:FOLDER_LABEL_LENGTH].rstrip(" .")
    return text or "copy"


def choose_place(
    src: Path,
    dest_dir: Path,
    promised: dict[str, Path] | None = None,
    wanted: str = "",
) -> Place:
    """Decide where ``src`` lands in ``dest_dir``, without touching the disk.

    The preview and the real run both ask this, so they follow the same rules.
    A name taken by a different file gets the name of the folder the file came
    from: ``kick (909 Kit).wav``, then ``kick (909 Kit) 2.wav``. A file whose
    exact contents are already there is left alone.

    ``wanted`` is a name the user gave. It is never changed: if it is taken by
    a different file, the file stays where it is and ``problem`` says why.

    A preview passes ``promised``, one dict for the whole batch. It remembers
    which names earlier files will have taken by then, and is added to here.
    """
    # A file that has gone is not "already there": let the copy report it.
    if os.path.lexists(src) and same_folder(src.parent, dest_dir):
        return Place(None, existing=src)

    def holder(dest: Path) -> Path | None:
        # lexists, not exists: a copy onto a broken shortcut would be written
        # wherever the shortcut points, outside this folder.
        if os.path.lexists(dest):
            return dest
        return (promised or {}).get(_name_key(dest))

    if wanted:
        dest = dest_dir / wanted
        there = holder(dest)
        if there is not None:
            if same_contents(src, there):
                return Place(None, existing=dest)
            return Place(None, problem=f"the name asked for, {wanted}, is taken in that folder")
        if promised is not None:
            promised[_name_key(dest)] = src
        return Place(dest, chosen=True)

    label = folder_label(src.parent)
    dest = dest_dir / src.name
    tries = 0
    while True:
        there = holder(dest)
        if there is None:
            break
        # Compared with each new name too, so running the same copy again
        # does not add another one every time.
        if same_contents(src, there):
            return Place(None, existing=dest)
        tries += 1
        # The folder's name first, then numbers from 2: (909 Kit), (909 Kit) 2.
        extra = f" {tries}" if tries > 1 else ""
        dest = dest_dir / f"{src.stem} ({label}){extra}{src.suffix}"
    if promised is not None:
        promised[_name_key(dest)] = src
    return Place(dest)


# Read where it is checked, so tests can stand in for another system.
ON_WINDOWS = os.name == "nt"
ON_MAC = sys.platform == "darwin"


def same_drive(first: Path, second: Path) -> bool:
    """True when both paths are on one drive.

    A path that does not exist yet is judged by the nearest folder above it
    that does, so a destination can be asked about before it is made.
    """

    def drive(path: Path) -> int | None:
        path = Path(os.path.abspath(path))
        while True:
            try:
                return os.stat(path).st_dev
            except OSError:
                if path.parent == path:
                    return None
                path = path.parent

    one, two = drive(first), drive(second)
    return one is not None and one == two


def _drive_root(path: Path) -> str:
    """The top of the drive ``path`` is on, on a Mac (under /Volumes) or on
    Windows (any drive letter or network share). "" anywhere else, Linux
    included: there the top isn't known from the path alone."""
    text = str(path)
    if ON_WINDOWS:
        drive, _ = ntpath.splitdrive(text)
        return drive + "\\" if drive else ""
    parts = Path(text).parts
    if ON_MAC and parts[:2] == ("/", "Volumes") and len(parts) >= 3:
        return str(Path(*parts[:3]))
    return ""


# Where Linux puts drives that come and go.
_LINUX_AREAS = (("/", "run", "media"), ("/", "media"), ("/", "mnt"))


def _linux_drive_folders(path: Path) -> list[Path]:
    """On Linux, each folder from the drives' area down to ``path``, the area
    itself included: the drive is mounted on one of them, at a depth that
    depends on the system (/media/<user>/<label>, /media/<label>, /mnt)."""
    parts = Path(str(path)).parts
    for area in _LINUX_AREAS:
        if parts[: len(area)] == area and len(parts) > len(area):
            return [Path(*parts[:i]) for i in range(len(area), len(parts) + 1)]
    return []


def _connected(folder: Path) -> bool:
    """A drive is there: a folder with a drive mounted on it, or a shortcut
    (/Volumes/Macintosh HD is a shortcut to /)."""
    return os.path.isdir(folder) and (os.path.ismount(folder) or os.path.islink(folder))


def drive_missing(path: Path) -> bool:
    """True when the drive ``path`` was on isn't connected now. A path not on
    a drive that comes and goes is on one that is always there.

    A folder at the drive's place is not the drive: Linux keeps mount folders
    made by hand or by fstab, and a Mac can leave an empty /Volumes/X after a
    forced eject.
    """
    if ON_WINDOWS:
        root = _drive_root(path)
        return bool(root) and not os.path.isdir(root)
    if ON_MAC:
        root = _drive_root(path)
        return bool(root) and not _connected(Path(root))
    folders = _linux_drive_folders(path)
    return bool(folders) and not any(_connected(folder) for folder in folders)


def renamed_drive_hint(path: Path) -> str:
    """What to do when a drive came back under another name."""
    root = _drive_root(path)
    example = f' (such as "{Path(root).name} 1")' if root and not ON_WINDOWS else ""
    return f"If it now shows under another name{example}, eject it and plug it in again."


# Asking for a rename that never replaces: macOS's renamex_np and Linux's
# renameat2 take these flags (from <stdio.h> and <linux/fs.h>).
_RENAME_EXCL = 0x4
_RENAME_NOREPLACE = 0x1
_AT_FDCWD = -100
# What a system or drive says when it can't do a rename that never replaces.
_CANNOT_REFUSE = {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}
_no_replace_call = None


def _rename_excl(src: Path, dst: Path) -> bool:
    """Rename with the system's own promise never to replace ``dst``.

    Returns False when this system or drive can't make that promise, so the
    caller falls back. Raises ``FileExistsError`` when ``dst`` is taken, and
    ``OSError`` for anything else.
    """
    global _no_replace_call
    if _no_replace_call is None:
        _no_replace_call = _find_no_replace_call()
    if not _no_replace_call:
        return False
    import ctypes

    if _no_replace_call(os.fsencode(src), os.fsencode(dst)) == 0:
        return True
    code = ctypes.get_errno()
    if code in _CANNOT_REFUSE:
        return False
    # Given EEXIST, OSError makes a FileExistsError.
    raise OSError(code, os.strerror(code), str(src), None, str(dst))


def _find_no_replace_call():
    """The system's rename that never replaces, or False when it has none."""
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
    except (ImportError, OSError):
        return False
    if ON_MAC:
        call = getattr(libc, "renamex_np", None)
        if call is None:
            return False
        call.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        call.restype = ctypes.c_int
        return lambda one, two: call(one, two, _RENAME_EXCL)
    if sys.platform.startswith("linux"):
        call = getattr(libc, "renameat2", None)
        if call is None:
            return False
        call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        call.restype = ctypes.c_int
        return lambda one, two: call(_AT_FDCWD, one, _AT_FDCWD, two, _RENAME_NOREPLACE)
    return False


def _same_entry(one: Path, two: Path) -> bool:
    """True when both names are one file or folder: a rename that only
    changes capitals, on a disk that ignores them.

    Two hard links of one file are one file too, so the names must also be
    in the same folder and differ only in their capitals.
    """
    one, two = Path(one), Path(two)
    if one.name.casefold() != two.name.casefold():
        return False
    try:
        return os.path.samestat(os.stat(one.parent), os.stat(two.parent)) and os.path.samestat(
            os.lstat(one), os.lstat(two)
        )
    except OSError:
        return False


def rename_no_replace(src: Path, dst: Path) -> None:
    """Rename ``src`` to ``dst``, never replacing anything that has the name.

    On macOS and Linux a plain rename replaces a file, or an empty folder,
    that took the name after the last check. Here the system itself refuses,
    where it can: a name taken at the last moment raises ``FileExistsError``.
    Where it can't (an older system, or a drive that doesn't support it),
    the name is checked just before the rename, as before. On Windows the
    name is checked first too: Windows' own rename lets one hard link of a
    file be renamed onto another without a word.
    """
    if ON_WINDOWS:
        if os.path.lexists(dst) and not _same_entry(src, dst):
            raise FileExistsError(errno.EEXIST, f"{Path(dst).name} is already taken", str(dst))
        os.rename(src, dst)
        return
    if _same_entry(src, dst):
        os.rename(src, dst)
        # Between two hard links of one file a rename does nothing and says
        # nothing, leaving the file under both names.
        try:
            still_there = Path(src).name in os.listdir(Path(src).parent)
        except OSError:
            still_there = False
        if still_there:
            raise FileExistsError(errno.EEXIST, f"{Path(dst).name} is already taken", str(dst))
        return
    if _rename_excl(src, dst):
        return
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, f"{Path(dst).name} is already taken", str(dst))
    os.rename(src, dst)


def copy_or_move(
    src: Path, dest_dir: Path, move: bool = False, place: Place | None = None
) -> Path:
    """Copy or move a file into a folder and return where it is now.

    Pass ``place`` when ``choose_place`` has already been asked. A file that is
    to be left alone is not touched. A folder is refused: everything inside
    would go with it, and no preview lists that.
    """
    if os.path.isdir(src):
        raise IsADirectoryError("this is a folder, not a file, so it was left alone")
    if place is None:
        place = choose_place(src, dest_dir)
    if place.target is None:
        return place.existing
    dest_dir.mkdir(parents=True, exist_ok=True)
    if not move:
        _copy_whole(src, place.target)
        return place.target
    # Copying and deleting is only for a file really going to another drive.
    # On the same drive a failed rename means the file can't be moved (locked,
    # or in a folder that can't be changed); copying it then would leave it
    # in both places.
    if same_drive(src.parent, dest_dir):
        try:
            rename_no_replace(src, place.target)
            return place.target
        except OSError as e:
            # The system can still say "another drive", for instance across a
            # mounted folder that looks like part of this one.
            if e.errno != errno.EXDEV:
                if isinstance(e, FileExistsError):
                    raise
                raise OSError(
                    f"it could not be moved, so it stayed where it was ({e.strerror or e})"
                ) from e
    if os.path.lexists(place.target):
        raise FileExistsError(f"{place.target.name} appeared in that folder")
    if os.path.islink(src):
        # The shortcut itself moves, not a copy of what it points to.
        os.symlink(os.readlink(src), place.target)
    else:
        _copy_whole(src, place.target, force=True)
    try:
        os.unlink(src)
    except OSError as e:
        raise OSError(
            f"copied to {place.target}, but the original could not be deleted, "
            f"so the file is now in both places ({e.strerror or e})"
        ) from e
    return place.target


# The start of every temporary name Digr writes. A forced quit can leave one
# behind; previews of that folder point them out, and Digr never deletes them,
# except inside the hidden folder of one of its own folder moves.
TEMP_PREFIX = ".digr-"
_TEMP_LETTERS = string.ascii_lowercase + string.digits


def _temp_name() -> str:
    """A short temporary name, always 12 characters, whatever the real name is.

    A name built from the real one made long paths longer still, past what
    Windows allows.
    """
    return TEMP_PREFIX + "".join(secrets.choice(_TEMP_LETTERS) for _ in range(6))


def is_leftover(name: str) -> bool:
    """True for a temporary file Digr was writing when it was stopped."""
    return name.startswith(TEMP_PREFIX) or ".digr-unfinished" in name


def _version(path: Path) -> tuple[int, int] | None:
    """The size and date of what a copy reads: through a shortcut, its target."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns)


def _flush(fd: int, full: bool) -> None:
    """Send what is waiting for ``fd`` to the drive.

    On a Mac only the full flush reaches the drive itself; it empties the whole
    drive's cache, so it is slow, and one after many files covers them all.
    """
    flag = getattr(fcntl, "F_FULLFSYNC", None) if full else None
    if flag is not None:
        try:
            fcntl.fcntl(fd, flag)
            return
        except OSError:
            pass
    os.fsync(fd)


def force_to_disk(path: Path, full: bool = True) -> None:
    """Make sure a file's contents are on the drive, not only on their way.

    Without this, a drive pulled out just after a move can lose the copy after
    the original is already deleted. ``full`` False is an ordinary flush, for
    files that get one full flush of their drive later, before any original goes.
    """
    fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    try:
        _flush(fd, full)
    finally:
        os.close(fd)


# What a drive or system says when it can't flush a folder. Nothing to wait for then.
_CANNOT_FLUSH = {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EBADF}


def force_folder_to_disk(folder: Path, full: bool = True) -> None:
    """Make sure a folder's list of names is on the drive.

    A rename changes the folder, not the file: until the folder is written, a
    drive pulled out can lose the new name, after the original is deleted.
    Windows has no way to open a folder for this, so it does nothing there.
    """
    if ON_WINDOWS:
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError as e:
        if e.errno in _CANNOT_FLUSH:
            return
        raise
    try:
        _flush(fd, full)
    except OSError as e:
        if e.errno not in _CANNOT_FLUSH:
            raise
    finally:
        os.close(fd)


# ``_copy_whole(force=PLAIN_FLUSH)``: each file gets an ordinary flush, for a
# folder move that gives its whole drive one full flush before any original goes.
PLAIN_FLUSH = "plain"


def _copy_whole(src: Path, target: Path, force: bool | str = False) -> None:
    """Copy a file so that ``target`` only ever names a complete one.

    A full disk or an unplugged drive can stop a copy part way. Under the real
    name, that half file would look like a good one. ``force`` makes sure the
    copy, and its name, are on the drive before returning, for a move that
    deletes the original next: True with a full flush, ``PLAIN_FLUSH`` with an
    ordinary one.
    """
    full = force is True
    # Made here and nowhere else: one left by an earlier copy, or by another
    # running now, is not ours to write over or to remove.
    while True:
        partial = target.with_name(_temp_name())
        try:
            open(partial, "xb").close()
            break
        except FileExistsError:
            continue
    before = _version(src)
    try:
        shutil.copyfile(src, partial)
        if full:
            force_to_disk(partial)
        elif force:
            force_to_disk(partial, full=False)
        # Saved again meanwhile, the copy is an older version or a mix of two,
        # and a move would go on to delete the only good one.
        if _version(src) != before:
            raise OSError("it changed while it was being copied, so it was left as it was")
        try:
            rename_no_replace(partial, target)
        except FileExistsError:
            raise FileExistsError(f"{target.name} appeared in that folder during the copy") from None
        if force:
            force_folder_to_disk(target.parent, full=full)
    except BaseException:
        # Also when Digr is being stopped. A clean-up that fails must not hide
        # the reason the copy stopped, so its own error is dropped.
        try:
            os.unlink(partial)
        except OSError:
            pass
        raise
    # Last, because a locked original makes a locked copy, which could not be
    # renamed. The file is whole by now, so a date that won't copy is no failure.
    try:
        shutil.copystat(src, target)
    except OSError:
        pass


def parse_result_numbers(result_numbers: str, highest: int | None = None) -> list[int]:
    """Parse result numbers from a string like '1,3,7' or '1-5' or '1,3-5,7'.

    ``highest``: the last number in the list. A range ends one past it at
    most, so "1-999999999" is never a billion numbers, and the one past the
    end still shows as not in the list. A range that starts past the end
    keeps its first number, which shows as not in the list too.
    """
    indices = []
    for part in result_numbers.split(","):
        part = part.strip()
        if "-" in part:
            try:
                start, end = part.split("-", 1)
                first, last = int(start.strip()), int(end.strip())
                if highest is not None:
                    last = min(last, max(first, highest + 1))
                indices.extend(range(first, last + 1))
            except (ValueError, TypeError):
                continue
        else:
            try:
                indices.append(int(part))
            except (ValueError, TypeError):
                continue
    return indices


def identify_library(file_path: Path) -> str:
    """Determine which library a file belongs to."""
    for lib_name, lib_path in _libraries.items():
        try:
            if lib_path.exists() and file_path.is_relative_to(lib_path):
                return lib_name
        except (ValueError, OSError):
            continue
    return "External"
