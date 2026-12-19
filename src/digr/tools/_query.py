"""Plain-English query engine for sample search.

Pure stdlib, no new dependencies -- this module is imported by the FREE
``search_samples`` path, so it must never reach for numpy/scipy/soundfile.

The old engine lowercased the query, split it on spaces, and asked whether
every keyword appeared as a SUBSTRING anywhere in the full path. That has
three failure classes producers hit constantly:

  (a) plural/variant misses -- ``breaks`` never finds ``..._break.wav``;
  (b) no synonym normalisation -- ``hi-hat`` / ``hihat`` / ``hat`` are three
      different searches, as are ``perc`` / ``percussion``;
  (c) unintended substring hits -- ``loop`` matches the pack folder
      ``Loopmasters``, and ``.mid`` matches a folder called
      ``...WAV.MiDi.SERUM.PRESETS``.

The pipeline that replaces it::

    raw query  -> parse_query() -> QuerySpec { terms[], bpm_targets[] }
    file path  -> file_tokens() -> TokenBag { name{}, folder{}, bpm_hint }
                  match_query(QuerySpec, TokenBag) -> (matched, score, terms)

Both tiers benefit: ``search_samples_by_bpm`` goes through the same
``search_all_libraries``, and so do ``collect_samples`` and ``sort_samples``.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

# ---------------------------------------------------------------------------
# Stage 1 -- normalisation & tokenisation
# ---------------------------------------------------------------------------

# Anything that is not a letter or a digit separates tokens. One rule subsumes
# the whole zoo of pack-naming punctuation (space - _ . / \ ( ) [ ] ' &),
# including Windows path separators.
_SEPARATORS = re.compile(r"[^0-9A-Za-z]+")

# Within a chunk, split camelCase and letter<->digit boundaries:
#   DarkReese -> Dark, Reese      MIDIFile -> MIDI, File
#   174dnb    -> 174, dnb         kick808  -> kick, 808
#
# This split is also what stops the query ".mid" from matching a FOLDER called
# "...2019.WAV.MiDi.SERUM.PRESETS": "MiDi" becomes "mi" + "di", so the token
# "mid" is simply not there. The extension therefore does NOT need dropping --
# and keeping it is what preserves searching by file type ("wav", "mid").
_SUBTOKENS = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]*|[a-z]+|[0-9]+")


def tokenize(text: str) -> list[str]:
    """Split text into lowercase tokens. Used on BOTH queries and paths."""
    tokens: list[str] = []
    for chunk in _SEPARATORS.split(text):
        if chunk:
            tokens.extend(piece.lower() for piece in _SUBTOKENS.findall(chunk))
    return tokens


def compound_join(tokens: list[str]) -> list[str]:
    """Join each adjacent pair, so ``hi`` + ``hat`` also yields ``hihat``."""
    return [a + b for a, b in zip(tokens, tokens[1:])]


# ---------------------------------------------------------------------------
# Stage 3 -- stemming: plurals ONLY
# ---------------------------------------------------------------------------


def stem(token: str) -> str:
    """Strip plural endings. Deliberately NOT a Porter stemmer.

    Porter would turn ``string`` into ``str``; here we only want
    ``break``<->``breaks`` and ``pad``<->``pads``. Applied to both sides, so
    any over-stemming is at least symmetric. Tokens of 3 characters or fewer
    are untouched (``fx``, ``sub``), as are non-alphabetic ones (``808``), and
    ``...ss`` is protected so ``bass`` survives. Tense (``-ing``/``-ed``) is
    explicitly not handled.
    """
    if len(token) <= 3 or not token.isalpha():
        return token
    if token.endswith("ies"):
        return token[:-3] + "y"
    if token.endswith(("sses", "shes", "ches")):
        return token[:-2]
    if token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


# ---------------------------------------------------------------------------
# Stage 2 -- alias/synonym expansion (OVERLAPPING sets, not disjoint groups)
# ---------------------------------------------------------------------------
#
# A token may belong to several groups, because real vocabulary collides:
# "cb" is cowbell (TR-808) AND contrabass (orchestral); "cl" is claves AND
# clarinet. So the API is expansions(token) -> set, and two tokens match when
# their groups overlap -- a structure equivalence classes cannot express.

_ALIAS_GROUPS: list[set[str]] = [
    {"hihat", "hi-hat", "hihats", "hat", "hats"},
    {"percussion", "perc", "percs"},
    {"vocal", "vox", "vocals", "voc"},
    {"snare", "snr"},
    {"reese", "reece"},
    {"fx", "sfx", "effect", "effects"},
    {"oneshot", "one-shot", "hit"},
    # Producers use these interchangeably for the same low-end role.
    {"sub", "808"},
    # --- Stage 2b: drum-machine abbreviations, safe tier ---
    # Free MusicRadar/SampleRadar packs label kicks "E808_Loop_BD_*", so this
    # is a real customer-facing vocabulary gap. Under TOKEN matching the old
    # substring false positives are structurally dead: Abduction_FX.wav
    # tokenises to {abduction, fx} and Seabed_pad.wav to {seabed, pad} --
    # neither contains a token "bd".
    {"bd", "kick"},
    {"sd", "snare"},
    {"cp", "clap"},
    {"rs", "rimshot"},
    {"cy", "cymbal"},
    {"hh", "hihat"},
]

# Allowed but ranked lower: each collides with a real word or with another
# instrument (a vocal "Oh" is a real sample name; "cb" is two instruments).
_WEAK_ALIAS_GROUPS: list[set[str]] = [
    {"oh", "hihat"},
    {"ch", "hihat"},
    {"cb", "cowbell", "contrabass"},
    {"ma", "maraca", "maracas"},
    {"cl", "claves", "clave", "clarinet"},
]


def _normalize_alias(member: str) -> str:
    """Reduce a written alias to the single token matching will actually see."""
    tokens = tokenize(member)
    if not tokens:
        return ""
    return stem("".join(tokens))


def _build_alias_index(groups: list[set[str]]) -> dict[str, frozenset[str]]:
    index: dict[str, set[str]] = {}
    for group in groups:
        members = {_normalize_alias(m) for m in group}
        members.discard("")
        for member in members:
            index.setdefault(member, set()).update(members)
    return {token: frozenset(members) for token, members in index.items()}


_ALIAS_INDEX = _build_alias_index(_ALIAS_GROUPS)
_WEAK_ALIAS_INDEX = _build_alias_index(_WEAK_ALIAS_GROUPS)


def expansions(token: str) -> frozenset[str]:
    """Every stem this token is interchangeable with, itself included."""
    key = stem(token)
    return _ALIAS_INDEX.get(key, frozenset()) | {key}


def weak_expansions(token: str) -> frozenset[str]:
    """Lower-confidence expansions, or empty if the token has none.

    The token itself is NOT included -- the strong tiers already cover
    identity, and this set exists only to be scored lower.
    """
    return _WEAK_ALIAS_INDEX.get(stem(token), frozenset())


# ---------------------------------------------------------------------------
# Stage 4 -- BPM-token tolerance
# ---------------------------------------------------------------------------

BPM_MIN = 40.0
BPM_MAX = 300.0

# The lowest BPM a filename label is believed at: where the detector's own
# search starts, so any tempo it can measure can also be stated in a name.
BPM_LABEL_MIN = 30.0

# How far a detected tempo may drift from a filename/folder label before it is
# shown as a disagreement rather than a confirmation -- matches
# detect_tempo_with_hint's own harmonic tolerance. Lives here, not in
# _audio_analysis or search, because both need the SAME number: it used to be
# spelled twice, once per module, with nothing to stop the two drifting apart.
BPM_LABEL_TOLERANCE = 0.08

# A leading bare number with no "bpm" token attached (extract_bpm_from_filename
# Pattern 3, e.g. "120-GitterBreak") is read as a tempo only above this floor.
# Deliberately stricter than BPM_LABEL_MIN: an EXPLICIT "45bpm" is unambiguous
# even though 45 is a rare tempo, but a bare leading "45" is far more often a
# catalogue or track index than a tempo -- indices in that range are common,
# genuine sub-60 tempos in this kind of library are not. Not the same question
# BPM_LABEL_MIN answers (is a stated value plausible at all), so not merged
# with it.
_LEADING_NUMBER_BPM_MIN = 60.0

# A loop is conventionally at least one whole 4/4 bar; below that fraction of
# a bar there is no rhythm to autocorrelate against regardless of tempo, so
# treating it as a one-shot is safe. Held under 1.0 rather than at it only to
# tolerate a file trimmed a little short of its nominal grid length.
ONE_SHOT_BAR_FRACTION = 0.9


def is_one_shot_duration(duration: float, bpm: float) -> bool:
    """Is ``duration`` too short to be >= 1 bar at ``bpm``?

    The guard has to be relative to tempo. One bar of 4/4 is under three
    seconds at any tempo above 80 BPM, so a fixed few-second threshold would
    refuse essentially every one-bar loop in existence, while detection
    handles them perfectly well. ``bpm <= 0`` -- no rhythm detected at all --
    is always a one-shot.

    Lives here, beside the other tempo arithmetic, rather than in either
    caller: search and analyze both need it, and one rule spelled separately
    in two modules drifts apart silently. Pure stdlib, so the free path can
    import it.
    """
    if bpm <= 0:
        return True
    bar_seconds = 240.0 / bpm
    return duration < bar_seconds * ONE_SHOT_BAR_FRACTION

# Where a reported tempo OR key came from. Defined here, beside the filename
# parsers, rather than in the audio engine: the engine is an optional extra
# that the free path must never import, but the code that DISPLAYS a value
# needs to name these cases. Same reason extract_bpm_from_filename lives here.
#
# The distinction is load-bearing. A value read off the filename is not a
# measurement, and presenting one as "confirmed by detection" compares a label
# against itself and tells the user something false.
#
# Tempo and key share this vocabulary because they share the rule: the label is
# the producer's statement about their own file, detection is an estimate, and
# the statement wins. Only the partial-corroboration case differs, because a
# near-miss means something different for each -- an octave out for tempo, the
# relative major/minor for key.
SOURCE_DETECTED = "detected"
SOURCE_LABEL_CONFIRMED = "label_confirmed"  # label kept; detection independently agreed
SOURCE_LABEL_HARMONIC = "label_harmonic"  # label kept; detection found an octave of it
SOURCE_LABEL_RELATIVE = "label_relative"  # label kept; detection found its relative key
SOURCE_LABEL_ONLY = "label_only"  # label kept; detection did not agree at all


class BpmTarget(NamedTuple):
    """A tempo the query asked for. ``low == high`` means an exact target.

    Ranges are normalised into the same shape as exact targets so a later
    BPM-range filter can compose with this parse rather than inventing a
    second grammar for tempo.
    """

    low: float
    high: float

    @property
    def is_range(self) -> bool:
        return self.low != self.high

    def contains(self, value: float) -> bool:
        return self.low <= value <= self.high


# ---------------------------------------------------------------------------
# Unreadable codec detection (pure header read, no audio decode)
# ---------------------------------------------------------------------------

# Ableton's own closed AIFF-C compression, used throughout its factory Packs.
# libsndfile, macOS CoreAudio and ffmpeg all fail to open a file in this
# codec outright -- not a missing feature to add, a format nothing but
# Ableton itself can decode. Detecting it from the header costs a handful of
# bytes; attempting to decode it costs a doomed library call every time.
_AIFC_ABLE_COMPRESSION = b"able"

_AIFF_EXTENSIONS = {".aif", ".aiff", ".afc", ".aifc"}

# Named once so every caller (search's decode paths, analyze_sample,
# rename_with_metadata) describes the same file the same way, rather than
# three independently-worded guesses drifting apart.
UNREADABLE_AIFF_CODEC_REASON = "Ableton's proprietary compressed AIFF format"


def is_ableton_compressed_aiff(path: str) -> bool:
    """Is ``path`` an AIFF-C file using Ableton's own 'able' compression?

    Reads only the FORM header and the COMM chunk via direct seeks -- no
    full read and no soundfile/numpy/scipy import, so the free search path
    could use this too if it ever needed to. Any failure to parse (wrong
    extension, not AIFF-C, truncated/malformed file, missing file, no COMM
    chunk within a bounded scan) returns False rather than raising: this
    exists to recognise ONE specific undecodable format cheaply, not to
    validate AIFF files in general, and a file it can't make sense of is one
    the normal decode path is left to handle on its own.
    """
    if Path(path).suffix.lower() not in _AIFF_EXTENSIONS:
        return False
    try:
        with open(path, "rb") as f:
            header = f.read(12)
            if len(header) < 12 or header[0:4] != b"FORM" or header[8:12] != b"AIFC":
                return False
            # Walk chunks looking for COMM. Bounded so a malformed file with
            # no COMM chunk can't spin the loop forever.
            for _ in range(64):
                chunk_header = f.read(8)
                if len(chunk_header) < 8:
                    return False
                chunk_id = chunk_header[0:4]
                chunk_size = int.from_bytes(chunk_header[4:8], "big")
                if chunk_id == b"COMM":
                    # AIFF-C COMM layout: numChannels(2) + numSampleFrames(4)
                    # + sampleSize(2) + sampleRate(10) = 18 bytes, then the
                    # 4-byte compressionType FourCC this function wants.
                    comm = f.read(chunk_size)
                    if len(comm) < 22:
                        return False
                    return comm[18:22] == _AIFC_ABLE_COMPRESSION
                # Chunk data is padded to an even byte count in the file.
                f.seek(chunk_size + (chunk_size & 1), 1)
            return False
    except OSError:
        return False


# Digit guards rather than \b: "_174_bpm" has no word boundary before the 1,
# because "_" counts as a word character.
_RANGE_RE = re.compile(r"(?<!\d)(\d{2,3})\s*(?:[-–—]|to)\s*(\d{2,3})(?!\d)")
_BPM_AFTER_RE = re.compile(r"(?<!\d)(\d{2,3})\s*[-_]?\s*bpm")
_BPM_BEFORE_RE = re.compile(r"bpm\s*[-_]?\s*(\d{2,3})(?!\d)")


# How much of a file analyze_sample and rename read before judging it.
ANALYSIS_SECONDS = 30


def nothing_heard(what: str, whole_file: bool) -> str:
    """Why there is no measurement, e.g. "no pitched sound in the file".

    Only the first ANALYSIS_SECONDS of a file are analysed, so silence there
    says nothing about the rest of a longer one.
    """
    if whole_file:
        return f"no {what} in the file"
    return f"no {what} in the first {ANALYSIS_SECONDS} seconds, which is all Digr reads"


def extract_bpm_from_filename(filename: str) -> float | None:
    """Extract BPM value from a filename if present.

    Matches patterns like "170 bpm", "117BPM", "170_bpm", "bpm_170",
    "BPM 117", and leading-number formats like "120-BreakName".
    Returns None if no BPM pattern is found. A number outside
    BPM_LABEL_MIN..BPM_MAX is not a tempo, so it is passed over.

    Lives here rather than in ``_audio_analysis`` (which imports it back for
    its own caller) because it is pure stdlib and the FREE search path needs
    it: importing ``_audio_analysis`` would drag in numpy/scipy/soundfile and
    break every install without the ``[audio]`` extras.
    """
    if not filename:
        return None

    # Strip extension for cleaner matching
    name = re.sub(r'\.[^.]+$', '', filename)

    # Pattern 1: number followed by "bpm" (with optional separator)
    match = re.search(r'(\d{2,3})\s*[-_]?\s*bpm', name, re.IGNORECASE)
    if match and BPM_LABEL_MIN <= float(match.group(1)) <= BPM_MAX:
        return float(match.group(1))

    # Pattern 2: "bpm" followed by number
    match = re.search(r'bpm\s*[-_]?\s*(\d{2,3})', name, re.IGNORECASE)
    if match and BPM_LABEL_MIN <= float(match.group(1)) <= BPM_MAX:
        return float(match.group(1))

    # Pattern 3: leading number followed by separator then text
    # e.g. "120-GitterBreak", "140_HouseLoop", "170 DnB Roller"
    match = re.match(r'^(\d{2,3})[-_\s]', name)
    if match:
        bpm = float(match.group(1))
        if _LEADING_NUMBER_BPM_MIN <= bpm <= BPM_MAX:
            return bpm

    return None


# Pitch classes as semitones above C. Both spellings of every accidental are
# listed because packs use all of them interchangeably -- "Ds", "D#" and "Eb"
# name the same pitch, and a dedup check that missed that would append a tag
# the file already carries in a different notation.
_PITCH_CLASSES = {
    "c": 0, "cs": 1, "c#": 1, "db": 1, "d": 2, "ds": 3, "d#": 3, "eb": 3,
    "e": 4, "fb": 4, "f": 5, "fs": 6, "f#": 6, "gb": 6, "g": 7, "gs": 8,
    "g#": 8, "ab": 8, "a": 9, "as": 10, "a#": 10, "bb": 10, "b": 11, "cb": 11,
}

# The inverse of _PITCH_CLASSES, for turning a detected or parsed pitch back
# into something to show. Sharps throughout: one spelling has to be picked, and
# a flat-keyed file carries its own spelling in its name anyway.
PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

MODE_MAJOR = "major"
MODE_MINOR = "minor"

# Which written modes count as which. "m" is minor: "Am" is how every pack on
# earth writes A minor, and no pack writes major that way.
_MINOR_WORDS = frozenset({"m", "min", "minor"})

# A key tag is a pitch name standing alone as a token, optionally followed by a
# mode. Requiring a token boundary is what keeps "As" out of "Assault" and the
# "F" of "F.wav" apart from the "f" inside "Reverb_fx".
_KEY_TOKEN_RE = re.compile(
    r'(?:^|[\s_\-\[\(])([A-Ga-g](?:[#sb])?)(?:[\s_\-]?(m|min|minor|maj|major))?'
    r'(?=$|[\s_\-\]\)\.])'
)


class KeyLabel(NamedTuple):
    """A key stated in a filename: a pitch class, and a mode when written.

    ``mode`` is None for a bare pitch ("Bass_A.wav"). That is not the same as
    major -- it is the producer not having said, and a caller must not fill it
    in, because the difference between A major and A minor is the whole point
    of knowing the key.
    """

    pitch: int
    mode: str | None


def relative_pitch(pitch: int, mode: str) -> int:
    """The tonic of the relative major/minor -- the key sharing these notes.

    A minor and C major contain the same seven notes, so a detector that finds
    one when the other is written has not failed the way a tritone away is a
    failure. Naming the relationship is what lets a caller say so.
    """
    return (pitch + 3) % 12 if mode == MODE_MINOR else (pitch + 9) % 12


def extract_key_label_from_filename(filename: str) -> KeyLabel | None:
    """Extract a key tag from a filename, keeping the mode when it is written.

    Enharmonics normalise to one pitch number, so "D#m" and "Ds" both give 3.
    Returns None when no token reads as a key.

    Lives beside ``extract_bpm_from_filename`` and for the same reason: pure
    stdlib, so the free path can use it without importing the audio extra.
    """
    if not filename:
        return None

    name = re.sub(r'\.[^.]+$', '', filename)

    # Last match wins: producers append key tags to the end of a name, so when
    # a stem carries more than one candidate the trailing one is the tag and an
    # earlier one is far more likely a word that happens to look like a pitch.
    found = None
    for match in _KEY_TOKEN_RE.finditer(name):
        token, mode_word = match.group(1), match.group(2)
        # A bare single letter is only a key when written in the conventional
        # upper case. Lower case is how ordinary words are spelled, and "a"
        # and "b" in particular are far more often English than music.
        if len(token) == 1 and not token.isupper():
            continue
        pitch = _PITCH_CLASSES.get(token.lower())
        if pitch is not None:
            mode = None
            if mode_word is not None:
                mode = MODE_MINOR if mode_word in _MINOR_WORDS else MODE_MAJOR
            found = KeyLabel(pitch, mode)
    return found


def extract_key_from_filename(filename: str) -> int | None:
    """The pitch class of a filename's key tag (0=C .. 11=B), or None.

    A view over ``extract_key_label_from_filename`` for callers that only need
    to know which pitch is stated -- deduping an appended tag, say. One parser
    spelled once: a second copy of the regex would drift from this one silently.
    """
    label = extract_key_label_from_filename(filename)
    return None if label is None else label.pitch


# ---------------------------------------------------------------------------
# Stage 7 -- stopwords: QUERY ONLY, never applied to file tokens
# ---------------------------------------------------------------------------
#
# File tokens are opportunities, never requirements, so keeping everything on
# that side can only improve recall.
#
# "a" is EXCLUDED -- it is a musical key ("Bass_A_minor.wav") -- and for the
# same reason there is no length-based rule. Vendor prefixes ("tsp") are not
# stopwords either: somebody searching TSP should find TSP files.
#
# "bpm" and "tempo" are CONSUMED AS GRAMMAR rather than discarded: they tell
# the parser the adjacent number is a tempo, not a catalogue index. As a
# required AND-term "bpm" would eliminate the majority of correctly labelled
# files, because most packs write "_174_", not "174bpm".
_STOPWORDS = frozenset(
    {"the", "an", "of", "and", "me", "my", "find", "get", "some", "any", "bpm", "tempo"}
)


@dataclass(frozen=True)
class QueryTerm:
    """One thing the user asked for. All terms must match (AND), unchanged."""

    text: str  # the literal typed token -- the ONLY thing substring may use
    stem: str
    aliases: frozenset[str]
    weak_aliases: frozenset[str]
    bpm: "BpmTarget | None" = None
    # Detection-discovery of unlabelled files. When True, a file with NO
    # in-band tempo marker of its own (no bpm_hint, no in-band filename
    # number) still satisfies this term -- as a CANDIDATE for the caller to run
    # detection on, not a confirmed match. Only ever set on the synthetic BPM
    # term search_samples_by_bpm builds; never on an ordinary word term.
    allow_unlabelled: bool = False


@dataclass(frozen=True)
class QuerySpec:
    raw: str
    terms: tuple[QueryTerm, ...]
    bpm_targets: tuple[BpmTarget, ...]


def _make_term(text: str, bpm: BpmTarget | None = None) -> QueryTerm:
    return QueryTerm(
        text=text,
        stem=stem(text),
        aliases=expansions(text),
        weak_aliases=weak_expansions(text),
        bpm=bpm,
    )


def range_term(target: BpmTarget, allow_unlabelled: bool = False) -> QueryTerm:
    """Build the synthetic AND-term for a tempo range or exact target.

    A range TYPED into a query ("170-178") and an explicit min/max filter
    passed to a search tool must produce the IDENTICAL term, or the two paths
    could match differently -- a divergence that stays invisible until a user
    hits it. So both go through here. The term carries no word vocabulary
    (empty stem/aliases), so it is satisfied ONLY via its ``bpm``: an in-range
    filename hint or number. That loose number path is deliberate -- it is what
    catches bare "_174_" labels that the strict ``extract_bpm_from_filename``
    misses (no literal "bpm" token, number not leading).

    ``allow_unlabelled`` additionally admits a file with NO in-band tempo
    marker at all, as a detection candidate rather than a confirmed match --
    see ``QueryTerm.allow_unlabelled`` and ``search_samples_by_bpm``.
    """
    low, high = int(target.low), int(target.high)
    text = f"{low}-{high}" if target.is_range else f"{low}"
    return QueryTerm(
        text=text,
        stem="",
        aliases=frozenset(),
        weak_aliases=frozenset(),
        bpm=target,
        allow_unlabelled=allow_unlabelled,
    )


def _is_synthetic_range_term(term: QueryTerm, target: BpmTarget) -> bool:
    """True for a term built by ``range_term`` (or ``parse_query``'s own
    range/bare-digit parsing) for exactly ``target`` -- i.e. a pure BPM
    marker with no word vocabulary of its own, as opposed to an ordinary
    word term that merely happens to carry the same ``bpm`` side-channel.
    """
    return term.bpm == target and term.stem == "" and not term.aliases and not term.weak_aliases


def with_bpm_filter(
    spec: QuerySpec, target: BpmTarget, allow_unlabelled: bool = False
) -> QuerySpec:
    """Fold an explicit min/max range into an already-parsed spec.

    Adds ``target`` as one more required (AND) term, via the same
    ``range_term`` constructor a typed range uses, so calling a tool with
    ``min_bpm=170, max_bpm=178`` behaves identically to typing "170-178" in
    the keyword.

    Without ``allow_unlabelled``, this is a no-op if the keyword already
    parsed an equal target, so "shaker 170-178" called with that same
    explicit range doesn't end up AND-ing two copies of it together.

    With ``allow_unlabelled=True``, a plain no-op is wrong: a
    typed range like "shaker 170-178" already produced a STRICT range term
    via ``parse_query``, and skipping would mean unlabelled discovery never
    fires on a typed range at all -- only on the explicit-param path. So this
    REPLACES the existing synthetic range term with the relaxed version
    instead of skipping, and still appends one if none exists (the
    explicit-only case).
    """
    if target in spec.bpm_targets:
        if not allow_unlabelled:
            return spec
        relaxed = range_term(target, allow_unlabelled=True)
        replaced = False
        terms: list[QueryTerm] = []
        for term in spec.terms:
            if not replaced and _is_synthetic_range_term(term, target):
                terms.append(relaxed)
                replaced = True
            else:
                terms.append(term)
        if not replaced:
            terms.append(relaxed)
        return QuerySpec(raw=spec.raw, terms=tuple(terms), bpm_targets=spec.bpm_targets)
    return QuerySpec(
        raw=spec.raw,
        terms=spec.terms + (range_term(target, allow_unlabelled=allow_unlabelled),),
        bpm_targets=spec.bpm_targets + (target,),
    )


def _collapse_compounds(tokens: list[str]) -> list[str]:
    """Fuse an adjacent pair ONLY when the fusion is known vocabulary.

    Asymmetric with the file side on purpose. File tokens can afford every
    join, but query tokens are AND-requirements: emitting "hi", "hat" AND
    "hihat" for "hi-hat" would demand all three and match nothing. Fusing only
    known aliases collapses "hi hat" into one term while leaving "dark reese"
    as two.
    """
    collapsed: list[str] = []
    i = 0
    while i < len(tokens):
        if i + 1 < len(tokens):
            joined = tokens[i] + tokens[i + 1]
            key = stem(joined)
            if key in _ALIAS_INDEX or key in _WEAK_ALIAS_INDEX:
                collapsed.append(joined)
                i += 2
                continue
        collapsed.append(tokens[i])
        i += 1
    return collapsed


def parse_query(raw: str) -> QuerySpec:
    """Turn a plain-English query into terms plus any tempo targets."""
    text = raw.lower()
    targets: list[BpmTarget] = []
    range_terms: list[QueryTerm] = []

    def _take_range(match: "re.Match[str]") -> str:
        low, high = float(match.group(1)), float(match.group(2))
        if low > high:
            low, high = high, low
        if low < BPM_MIN or high > BPM_MAX:
            return match.group(0)  # not a tempo range -- leave it as tokens
        target = BpmTarget(low, high)
        targets.append(target)
        # A range is consumed whole: leaving "170" and "178" behind would AND
        # them together and match nothing. Same constructor as an explicit
        # min/max filter (see range_term).
        range_terms.append(range_term(target))
        return " "

    text = _RANGE_RE.sub(_take_range, text)

    for pattern in (_BPM_AFTER_RE, _BPM_BEFORE_RE):
        for match in pattern.finditer(text):
            value = float(match.group(1))
            if BPM_MIN <= value <= BPM_MAX:
                targets.append(BpmTarget(value, value))

    tokens = [t for t in tokenize(text) if t not in _STOPWORDS]

    terms: list[QueryTerm] = []
    seen: set[str] = set()
    for token in _collapse_compounds(tokens):
        if token in seen:
            continue
        seen.add(token)
        bpm: BpmTarget | None = None
        if token.isdigit() and BPM_MIN <= float(token) <= BPM_MAX:
            # A bare in-band integer becomes a tempo target AND stays a
            # literal token, so "_174_" matches either way. 808 sits above the
            # band and stays an ordinary token.
            bpm = BpmTarget(float(token), float(token))
            targets.append(bpm)
        terms.append(_make_term(token, bpm))

    terms.extend(range_terms)

    unique_targets: list[BpmTarget] = []
    for target in targets:
        if target not in unique_targets:
            unique_targets.append(target)

    return QuerySpec(raw=raw, terms=tuple(terms), bpm_targets=tuple(unique_targets))


# ---------------------------------------------------------------------------
# File side -- tokenising a path
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TokenBag:
    """Tokens of one file, split into filename and folder buckets for ranking.

    The stem sets and ``numbers`` are precomputed rather than derived per
    query term: search walks every file in every library, so the per-file work
    has to stay flat.
    """

    name: frozenset[str]
    folder: frozenset[str]
    name_stems: frozenset[str]
    folder_stems: frozenset[str]
    numbers: frozenset[int]
    # Filename-only numbers, kept separate from ``numbers`` (folder ∪ name).
    # Detection-discovery must exclude a file from candidacy only on a marker
    # the FILE ITSELF carries -- a folder like "Samples 192kHz" or "House 124"
    # must not silently exclude every file inside it.
    name_numbers: frozenset[int]
    bpm_hint: float | None


def _numbers_in(tokens: frozenset[str]) -> frozenset[int]:
    return frozenset(int(t) for t in tokens if t.isdigit() and len(t) <= 4)


def file_tokens(
    path,
    root: Path | None = None,
    folder_cache: dict | None = None,
    want_bpm_hint: bool = True,
) -> TokenBag:
    """Tokenise one file into filename and folder buckets.

    ``root`` should be the library root: folders are taken RELATIVE to it, so
    the machine's own path ("/Users/<name>/...", "/private/var/folders/...")
    never contributes tokens a query could hit by accident.

    ``folder_cache`` is keyed by the folder parts and shared across a whole
    library walk, so a pack folder is tokenised once rather than once per
    sample inside it.
    """
    file_path = Path(path)
    relative = file_path
    if root is not None:
        try:
            relative = file_path.relative_to(root)
        except ValueError:
            relative = file_path

    folder_parts = relative.parts[:-1]
    cached = folder_cache.get(folder_parts) if folder_cache is not None else None
    if cached is None:
        folder_tokens: list[str] = []
        for part in folder_parts:
            part_tokens = tokenize(part)
            folder_tokens.extend(part_tokens)
            folder_tokens.extend(compound_join(part_tokens))
        folder = frozenset(folder_tokens)
        cached = (
            folder,
            frozenset(stem(t) for t in folder),
            _numbers_in(folder),
        )
        if folder_cache is not None:
            folder_cache[folder_parts] = cached
    folder, folder_stems, folder_numbers = cached

    name_tokens = tokenize(file_path.name)
    name = frozenset(name_tokens + compound_join(name_tokens))
    name_numbers = _numbers_in(name)

    return TokenBag(
        name=name,
        folder=folder,
        name_stems=frozenset(stem(t) for t in name),
        folder_stems=folder_stems,
        numbers=folder_numbers | name_numbers,
        name_numbers=name_numbers,
        bpm_hint=extract_bpm_from_filename(file_path.name) if want_bpm_hint else None,
    )


def label_bpm(bag: TokenBag, target: BpmTarget) -> float | None:
    """The in-range number a file carries for a tempo filter, or None.

    This is the one rule for "this file is LABELLED with a tempo in range",
    shared by the counter in ``search_libraries`` and by the display, so the
    total a search reports and the rows it prints can never disagree.

    It reads the SAME loose hint/number tokens the matcher uses rather than
    the strict ``extract_bpm_from_filename``, which would miss bare "_174_"
    labels (no literal "bpm" token) -- exactly the files a range filter exists
    to catch: the filename BPM hint if it is in range, else the lowest
    in-range number token from the filename or folder.
    """
    if bag.bpm_hint is not None and target.contains(bag.bpm_hint):
        return bag.bpm_hint
    in_range = sorted(n for n in bag.numbers if target.contains(n))
    return float(in_range[0]) if in_range else None


# ---------------------------------------------------------------------------
# Stages 5 & 6 -- matching and ranking
# ---------------------------------------------------------------------------

SCORE_FILENAME_EXACT = 3.0
SCORE_FOLDER_EXACT = 2.0
SCORE_ALIAS = 1.5
SCORE_BPM = 1.5
SCORE_WEAK_ALIAS = 0.75
SCORE_SUBSTRING = 0.5
# Below every real tier, including substring -- a labelled hit (of any kind)
# must always outrank an unlabelled candidate awaiting detection, for free,
# through the existing rank_key ordering. See QueryTerm.allow_unlabelled.
SCORE_UNLABELLED_CANDIDATE = 0.1
BONUS_ALL_IN_FILENAME = 2.0
BONUS_BPM_HINT = 3.0

# How long a typed term must be before the substring fallback will fire.
SUBSTRING_MIN_LEN = 4


class MatchResult(NamedTuple):
    """``matched`` is the AND verdict; ``matched_terms`` drives Stage 8."""

    matched: bool
    score: float
    matched_terms: frozenset[int]


def _score_term(term: QueryTerm, bag: TokenBag) -> tuple[float | None, bool]:
    """Best-first satisfaction of one term -> (score, matched_in_filename).

    ``None`` means the term is unsatisfied. Tiers are tried in descending
    score order, so the first hit is the best available one.
    """
    if term.text in bag.name:
        return SCORE_FILENAME_EXACT, True
    if term.text in bag.folder:
        return SCORE_FOLDER_EXACT, False
    if term.aliases:
        if term.aliases & bag.name_stems:
            return SCORE_ALIAS, True
        if term.aliases & bag.folder_stems:
            return SCORE_ALIAS, False
    if term.bpm is not None:
        if bag.bpm_hint is not None and term.bpm.contains(bag.bpm_hint):
            return SCORE_BPM, True
        if any(term.bpm.contains(n) for n in bag.numbers):
            return SCORE_BPM, False
        # Detection-discovery candidate: the file carries NO in-band tempo
        # marker of its own -- no bpm_hint, no in-band filename
        # number -- so it is neither confirmed in-range nor confirmed
        # out-of-range (a labelled-out-of-range file must fall through and
        # stay unmatched, trusting its own label). "In-band" is the engine's
        # full BPM_MIN..BPM_MAX span, not this term's narrower target range.
        if (
            term.allow_unlabelled
            and bag.bpm_hint is None
            and not any(BPM_MIN <= n <= BPM_MAX for n in bag.name_numbers)
        ):
            return SCORE_UNLABELLED_CANDIDATE, False
    if term.weak_aliases:
        if term.weak_aliases & bag.name_stems:
            return SCORE_WEAK_ALIAS, True
        if term.weak_aliases & bag.folder_stems:
            return SCORE_WEAK_ALIAS, False
    # CRITICAL: the substring fallback uses term.text -- the LITERAL typed
    # term -- and NEVER an alias expansion. Stacking the two guesses would let
    # kick -> bd -> substring resurrect Abduction_FX and Seabed_pad, silently
    # reintroducing the exact bug this module exists to fix.
    #
    # It is also filename-only. Folder names are vendor and pack branding
    # (Loopmasters, Ghosthack) where long accidental substrings live;
    # filenames are where the user's own vocabulary lives. That is what keeps
    # "loop" off the Loopmasters folder while still finding "verb" in
    # "reverb". A folder genuinely called "Loops" still matches, one tier up,
    # via the stemmer.
    if len(term.text) >= SUBSTRING_MIN_LEN:
        for token in bag.name:
            if term.text in token:
                return SCORE_SUBSTRING, True
    return None, False


def match_query(spec: QuerySpec, bag: TokenBag) -> MatchResult:
    """Score one file against one query. A file matches when EVERY term does."""
    if not spec.terms:
        return MatchResult(False, 0.0, frozenset())

    score = 0.0
    matched_terms: set[int] = set()
    all_in_filename = True

    for index, term in enumerate(spec.terms):
        term_score, in_filename = _score_term(term, bag)
        if term_score is None:
            all_in_filename = False
            continue
        matched_terms.add(index)
        score += term_score
        if not in_filename:
            all_in_filename = False

    if matched_terms and all_in_filename:
        score += BONUS_ALL_IN_FILENAME
    if bag.bpm_hint is not None and any(
        target.contains(bag.bpm_hint) for target in spec.bpm_targets
    ):
        score += BONUS_BPM_HINT

    return MatchResult(
        matched=len(matched_terms) == len(spec.terms),
        score=score,
        matched_terms=frozenset(matched_terms),
    )


def rank_key(
    score: float, path: str, matched_count: int
) -> tuple[int, float, int, str]:
    """Ordering: most terms satisfied, then best score, shorter path, A-Z.

    Term count LEADS, and it has to. ``_score_term`` sums per-term scores, so a
    file that satisfied FEWER terms can still carry the larger number: two
    filename-exact hits (3.0 + 3.0, plus the all-in-filename bonus) outscore
    three substring hits (0.5 x 3). Ordering on score alone would put a result
    that ignored a word the user typed ABOVE one that honoured every word.

    With term count first, "a full match always outranks a near-miss" stops
    being a rule anything has to enforce and becomes a property of the order.
    """
    return (-matched_count, -score, len(path), path)


# ---------------------------------------------------------------------------
# The prefilter -- a NECESSARY condition for match_query, asked of a string
# ---------------------------------------------------------------------------
#
# Search has to consider every file in every library, and tokenise-and-match
# is the dominant cost of doing so -- measured on a real 351,719-file library
# at ~7.1s against 2.45s for the traversal itself. Ranking every file, rather
# than the first N the walk happens to reach, is only affordable if most files
# never reach the tokeniser at all.
#
# So before building a TokenBag, ask a much cheaper question of the path
# string -- one that can never say "no" to a file match_query would have said
# "yes" to. Every tier in _score_term ultimately needs some expansion of the
# term to appear inside a file token, and every file token is a contiguous run
# of alphanumerics in the path. Strip the separators out of the path and every
# token becomes a plain substring of one string.
#
# 🔴 Testing the RAW path instead is wrong, and loses results SILENTLY. A file
# named "..._C#m-A-B-D.mid" tokenises to "b" and "d", which compound_join
# fuses into "bd", which the alias map maps to "kick" -- but the raw path has
# a hyphen between the letters and never contains "bd", so a raw-path
# prefilter drops the file. Measured: 1,007 of 9,137 "kick" results, 11%, lost
# exactly that way. Stripping the separators first is what makes a joined
# token visible again.


def strip_separators(text: str) -> str:
    """Lowercase ``text`` and delete everything ``tokenize`` treats as a break.

    The result is the one string that every token of ``text`` is a substring
    of -- compound joins included, because the separator between the two
    halves is gone.
    """
    return _SEPARATORS.sub("", text).lower()


def _probe(expansion: str) -> str:
    """Shorten an expansion to a form guaranteed to sit inside any token that
    could stem to it.

    ``stem`` only ever trims a suffix -- except for "-ies" -> "-y", where
    "bodies" stems to "body" and that final "y" is a letter the original token
    never contained. Dropping the "y" ("bod") restores the guarantee for the
    one rule that breaks it, at the cost of a slightly weaker test. Every
    other stem is already a prefix of the token it came from.
    """
    return expansion[:-1] if expansion.endswith("y") else expansion


def prefilter_probes(spec: QuerySpec) -> tuple[tuple[str, ...], ...]:
    """Substring alternatives per term: one group per term that can be tested.

    A file can only be a full match if SOME probe of EVERY group appears in
    its separator-stripped path. Groups are the weaker, string-only shadow of
    ``_score_term``'s tiers -- exact token, alias, weak alias and the
    substring fallback all reduce to "this text appears inside a token".

    Terms carrying a tempo target get NO group at all rather than an
    untestable one. They are satisfied by a number landing in range or -- for
    a detection-discovery term -- by the ABSENCE of any tempo marker, and
    neither is a question about vocabulary. Omitting them makes the filter
    weaker, never wrong; the caller can compare the group count against
    ``len(spec.terms)`` to see that some terms went untested.
    """
    groups: list[tuple[str, ...]] = []
    for term in spec.terms:
        if term.bpm is not None:
            continue
        probes = {term.text}
        probes.update(_probe(alias) for alias in term.aliases)
        probes.update(_probe(alias) for alias in term.weak_aliases)
        probes.discard("")
        if probes:
            groups.append(tuple(sorted(probes)))
    return tuple(groups)


def prefilter_hits(groups: tuple[tuple[str, ...], ...], stripped_path: str) -> int:
    """How many of ``groups`` are satisfied by ``stripped_path``.

    The count, not a yes/no, because the two callers need different verdicts:
    a full match needs every group, while the Stage 8 partial fallback is
    still interested in a file that hit only some of them.
    """
    return sum(
        1 for group in groups if any(probe in stripped_path for probe in group)
    )
