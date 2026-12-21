"""The history that makes every move and rename Digr performs reversible.

A change that is wrong but undoable is a nuisance. A change that is wrong and
permanent is data loss. Prefix 500 files with a typo, or move a folder of kits
to the wrong drive, and without this it is a manual repair job.

The history lives in the CONFIG DIR, not beside the samples. That directory is
already the only place Digr writes outside a destination folder, and
``DIGR_CONFIG_DIR`` isolates it for tests. Writing it next to the user's audio
would litter their library and would not survive moving the files.

One JSON object per line, one line per CHANGE -- a change being everything one
confirmed call renamed or moved. Changes are the unit of undo because they are
the unit the user thinks in: "put back what that call did". Each line has:

- ``id``: a short code of its own, so an undo preview approves one change and
  never another that has since taken its place in the list;
- ``kind``: one of ``KINDS``;
- ``timestamp``;
- ``renames``: each ``{"from": ..., "to": ...}`` pair. The key keeps the name it
  had when only renames were recorded, so history written by an older Digr
  still reads (and lines without a kind or id read as file renames).

A change is written BEFORE anything on disk is touched, and updated with what
really happened afterwards. If it cannot be written, nothing is changed: a move
or rename without its undo record is exactly the permanent kind.

Stdlib only, so it never needs the audio extra.
"""

import errno
import hashlib
import json
import os
import secrets
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows has no fcntl
    fcntl = None
try:
    import msvcrt
except ImportError:  # only Windows has msvcrt
    msvcrt = None

from ..platform_detect import default_config_dir
from . import _shared

HISTORY_FILENAME = "rename_history.jsonl"

FILE_RENAME = "file rename"
FILE_MOVE = "file move"
FOLDER_MOVE = "folder move"
FOLDER_RENAME = "folder rename"
KINDS = (FILE_RENAME, FILE_MOVE, FOLDER_MOVE, FOLDER_RENAME)

# How many changes to keep. The history has nothing else to prune it, so it
# needs its own ceiling or it grows for the life of the install. Undo is
# reached for soon after a change that went wrong, so the recent end is the
# end that matters.
MAX_BATCHES = 50

_ID_LETTERS = "bcdfghjkmnpqrstvwxz"


class HistoryError(Exception):
    """The history could not be read or written, so nothing may change."""


class UnconfirmedSave(OSError):
    """A new file was swapped in, but the drive didn't confirm the swap: a
    crash could still bring back the old one. Counted as not saved."""


def history_path() -> Path:
    """Where the history lives. Resolved per call, never cached, because
    ``DIGR_CONFIG_DIR`` is read at call time and the test suite repoints it."""
    return default_config_dir() / HISTORY_FILENAME


# Held by whichever Digr is changing the history or the store of unfinished
# folder moves. Claude Desktop's Digr and Claude Code's Digr share the settings
# folder, and two read-change-writes at once would lose one of the changes.
LOCK_FILENAME = "rename_history.lock"
# How long to wait for the other Digr to finish writing, in seconds. A write
# takes a fraction of a second, so a longer wait means something is stuck.
LOCK_SECONDS = 5.0


# What the system says when another holds the lock: flock says "would
# block"; Windows says "denied", or "deadlock" once its own retries run out.
_BUSY = {errno.EWOULDBLOCK, errno.EAGAIN}
_WINDOWS_BUSY = {errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)}
# What it says when the settings folder can't be locked at all (some network homes).
_CANNOT_LOCK = {errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}


def _try_lock(fd: int) -> str:
    """Take the lock if it is free. Returns "taken", "busy" when another
    holds it, or "unsupported" when this folder can't be locked at all.
    Raises ``HistoryError`` with the real error for anything else."""
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError as e:
        if e.errno in _BUSY or (fcntl is None and e.errno in _WINDOWS_BUSY):
            return "busy"
        if e.errno in _CANNOT_LOCK:
            return "unsupported"
        raise HistoryError(f"the undo history's lock could not be taken ({e})") from e
    return "taken"


def _unlock(fd: int) -> None:
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        elif msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


@contextmanager
def _one_writer():
    """Hold the lock while the history or the store is read, changed and
    written back. Raises ``HistoryError`` when the lock can't be had: the
    caller then changes nothing, as for any history it can't write."""
    path = default_config_dir() / LOCK_FILENAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    except OSError as e:
        raise HistoryError(f"the undo history's lock at {path} could not be opened ({e})") from e
    try:
        deadline = time.monotonic() + LOCK_SECONDS
        while (got := _try_lock(fd)) == "busy":
            if time.monotonic() >= deadline:
                raise HistoryError("the undo history is busy (another Digr is writing it)")
            time.sleep(0.05)
        if got == "unsupported":
            # Where the settings folder can't be locked at all, Digr goes on
            # without the lock, as it did before there was one: two Digrs
            # writing at the same moment can lose a history entry, never a file.
            yield
            return
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def _old_id(line: str) -> str:
    """A steady id for a line written before changes had one."""
    return "h" + hashlib.sha1(line.encode("utf-8", "surrogateescape")).hexdigest()[:6]


def _entry(line: str) -> dict | None:
    """The change on one line, or None when the line is not one Digr can undo.

    A kind this Digr does not know is not undone: a newer Digr may have
    written it, and guessing what it did could put files in the wrong place.
    """
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(entry, dict):
        return None
    renames = entry.get("renames")
    if not isinstance(renames, list) or not renames:
        return None
    if not all(
        isinstance(r, dict) and isinstance(r.get("from"), str) and isinstance(r.get("to"), str)
        for r in renames
    ):
        return None
    entry.setdefault("kind", FILE_RENAME)
    entry.setdefault("id", _old_id(line))
    if entry["kind"] not in KINDS:
        return None
    return entry


def _load() -> list:
    """Every line of the history, oldest first: a dict for each change, and the
    raw text of any line that is not one, so writing the history back never
    drops it.

    Raises ``HistoryError`` when the history exists but cannot be read. It is
    never replaced then, because replacing it would lose every earlier change.
    Bytes that are not valid text are kept as they are rather than failing the
    whole read.
    """
    path = history_path()
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            content = f.read()
    except FileNotFoundError:
        return []
    except OSError as e:
        raise HistoryError(f"the undo history at {path} could not be read ({e})") from e

    items: list = []
    for line in content.splitlines():
        if not line.strip():
            continue
        entry = _entry(line.strip())
        items.append(entry if entry is not None else line)
    return items


def read_history() -> list[dict]:
    """Every change, oldest first. Raises ``HistoryError`` when unreadable."""
    return [item for item in _load() if isinstance(item, dict)]


def read_batches() -> list[dict]:
    """Every change, oldest first, or none when the history cannot be read."""
    try:
        return read_history()
    except HistoryError:
        return []


def _write_batches(items: list) -> None:
    """Write the history as a whole new file, then swap it in.

    Written in place, a full disk or a forced quit part way would leave half a
    history, and the changes in the lost half could never be undone. The swap
    is one step: the old history stays until the new one is complete.

    Paths are stored with unusual characters escaped, so a name that is not
    valid text can always be written and read back exactly.
    """
    entries = [i for i, item in enumerate(items) if isinstance(item, dict)]
    if len(entries) > MAX_BATCHES:
        items = items[entries[-MAX_BATCHES]:]
    lines = [item if isinstance(item, str) else json.dumps(item) for item in items]
    _replace_file(history_path(), "".join(line + "\n" for line in lines))


def _replace_file(path: Path, content: str) -> None:
    """Write ``content`` as a whole new file, then swap it in for ``path``.

    Raises ``UnconfirmedSave`` when the swap happened but the drive didn't
    confirm it; the caller decides whether to put the old content back.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        with open(temp, "x", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    try:
        # The swap is a rename: until the folder is written, a crash can bring
        # back the old file, without the change about to be made.
        _shared.force_folder_to_disk(path.parent)
    except OSError as e:
        raise UnconfirmedSave(e.errno, f"the drive did not confirm it was saved: {e.strerror or e}") from e


def _pairs(pairs) -> list[dict]:
    return [
        pair if isinstance(pair, dict) else {"from": str(pair[0]), "to": str(pair[1])}
        for pair in pairs
    ]


def begin_change(kind: str, pairs, **details) -> str:
    """Record a change before it is made, and return its id.

    ``pairs`` is every ``(old, new)`` the change is about to make. ``details``
    are kept with it, for what a later undo needs to say. Raises
    ``HistoryError`` when the history cannot be read or written: the caller
    then changes nothing.
    """
    with _one_writer():
        return _begin(kind, pairs, details)


def _begin(kind: str, pairs, details: dict) -> str:
    items = _load()
    taken = {item["id"] for item in items if isinstance(item, dict)}
    change_id = ""
    while not change_id or change_id in taken:
        change_id = "".join(secrets.choice(_ID_LETTERS) for _ in range(6))
    entry = {
        "id": change_id,
        "kind": kind,
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "renames": _pairs(pairs),
        **details,
    }
    try:
        _write_batches(items + [entry])
    except UnconfirmedSave as e:
        # Not saved: the old history goes back, and nothing is changed.
        try:
            _write_batches(items)
        except OSError:
            raise HistoryError(
                f"the undo history at {history_path()} could not be saved ({e}), and it may "
                "now list this change, which was not made"
            ) from e
        raise HistoryError(f"the undo history at {history_path()} could not be saved ({e})") from e
    except OSError as e:
        raise HistoryError(
            f"the undo history at {history_path()} could not be saved ({e})"
        ) from e
    return change_id


def finish_change(change_id: str, done, **details) -> bool:
    """Replace a change's pairs with the ones that really happened.

    ``done`` holds ``(old, new)`` pairs or the stored ``{"from", "to"}``
    entries. A change left with none is removed. ``details`` update what is
    kept with it. Returns whether the history was saved; when it was not, the
    caller says so, and undo still checks every file on the disk.
    """
    try:
        with _one_writer():
            return _finish(change_id, done, details)
    except HistoryError:
        return False


def _finish(change_id: str, done, details: dict) -> bool:
    try:
        items = _load()
    except HistoryError:
        return False
    for i, item in enumerate(items):
        if isinstance(item, dict) and item["id"] == change_id:
            break
    else:
        # Already gone: pushed out by newer changes, or removed by an undo.
        return True
    before = list(items)
    remaining = _pairs(done)
    if remaining:
        items[i] = {**items[i], **details, "renames": remaining}
    else:
        del items[i]
    try:
        _write_batches(items)
    except UnconfirmedSave:
        # Not saved: the old history goes back, and the caller says it still lists it.
        try:
            _write_batches(before)
        except OSError:
            pass
        return False
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# Unfinished folder moves
# ---------------------------------------------------------------------------

# Each folder move to another drive that is part way, by its job code, so a
# restart of Digr doesn't lose the code. Its hidden copy and marker are on the
# drive either way; this is what carrying on needs besides them.
FOLDER_JOBS_FILENAME = "folder_jobs.json"


def folder_jobs_path() -> Path:
    return default_config_dir() / FOLDER_JOBS_FILENAME


def read_folder_jobs() -> dict[str, dict]:
    """Every saved unfinished folder move, oldest first. A missing store is
    empty; one that can't be read raises ``HistoryError``, so a caller that
    trusts the store over its own memory can tell "no job" from "don't know"."""
    path = folder_jobs_path()
    try:
        jobs = json.loads(path.read_text(encoding="utf-8", errors="surrogateescape"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise HistoryError(f"the unfinished folder moves at {path} could not be read ({e})") from e
    if not isinstance(jobs, dict):
        raise HistoryError(f"the unfinished folder moves at {path} could not be read")
    return {code: job for code, job in jobs.items() if isinstance(job, dict)}


def saved_folder_jobs() -> dict[str, dict]:
    """Every saved unfinished folder move, oldest first. A store that can't be
    read counts as empty: it only spares the user a new preview."""
    try:
        return read_folder_jobs()
    except HistoryError:
        return {}


def save_folder_job(code: str, job: dict, keep: int) -> list[str]:
    """Save one job, newest last, keeping at most ``keep``. Returns the codes
    of the oldest ones dropped to make room.

    One job is read, changed and written at a time: two Digrs (Claude Desktop's
    and Claude Code's) share this folder, and neither may write the other's
    jobs away. Raises ``HistoryError`` when the other is still writing after
    ``LOCK_SECONDS``, and ``OSError`` when the store can't be written.
    """
    with _one_writer():
        jobs = saved_folder_jobs()
        jobs.pop(code, None)
        jobs[code] = job
        dropped = list(jobs)[: max(0, len(jobs) - keep)]
        for old in dropped:
            del jobs[old]
        _replace_file(folder_jobs_path(), json.dumps(jobs))
    return dropped


def forget_folder_job(code: str) -> None:
    """Remove a job that finished, stopped or was cancelled."""
    with _one_writer():
        jobs = saved_folder_jobs()
        if code in jobs:
            del jobs[code]
            _replace_file(folder_jobs_path(), json.dumps(jobs))


# ---------------------------------------------------------------------------
# Answers from the confirmation card
# ---------------------------------------------------------------------------

# An app can run two Digrs at once: the assistant talks to one and the card's
# buttons to the other. So the user's answer is left here, where both can read
# it. Nothing in it needs keeping: the previews it is about are in memory.
CARD_ANSWERS_FILENAME = "card_answers.json"
MAX_CARD_ANSWERS = 50

# How long a yes waits to be used, counted from the press: long enough to answer
# the app's own question and for a big rename to listen to its files again, short
# enough that the assistant can't use one the user has forgotten.
YES_LASTS_MINUTES = 10

WAITING = "waiting"
APPROVED = "approved"
CANCELLED = "cancelled"
RAN_OUT = "ran out"


def card_answers_path() -> Path:
    return default_config_dir() / CARD_ANSWERS_FILENAME


def _card_answers() -> dict[str, dict]:
    """Every card shown and its answer, oldest first. A file that can't be
    read holds no yes, so it counts as empty."""
    try:
        answers = json.loads(card_answers_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(answers, dict):
        return {}
    return {code: entry for code, entry in answers.items() if isinstance(entry, dict)}


def _save_card_answers(answers: dict[str, dict]) -> None:
    try:
        _replace_file(card_answers_path(), json.dumps(answers))
    except UnconfirmedSave:
        # Swapped in, which is all that is asked here: after a crash the
        # previews are gone, and an answer means nothing without its preview.
        pass


def _ran_out(entry: dict) -> bool:
    """True for a yes too old to use, or whose age can't be told: no time was
    saved with it, or the computer's clock has been set back since."""
    if entry.get("answer") != APPROVED:
        return False
    pressed = entry.get("at")
    if not isinstance(pressed, (int, float)):
        return True
    return not 0 <= time.time() - pressed <= YES_LASTS_MINUTES * 60


def wait_for_answer(code: str, promise: str) -> str:
    """Note that a card is being shown. Returns ``WAITING``, or the answer when
    this very preview already has one: showing its card again can't undo it.

    ``promise`` is what the preview covers. Another Digr can come up with the
    same code, and its yes must never count for this preview.
    """
    with _one_writer():
        answers = _card_answers()
        entry = answers.pop(code, {})
        answered = entry.get("answer") in (APPROVED, CANCELLED) and not _ran_out(entry)
        if entry.get("promise") == promise and answered:
            return entry["answer"]
        answers[code] = {"promise": promise, "answer": WAITING}
        for old in list(answers)[: max(0, len(answers) - MAX_CARD_ANSWERS)]:
            del answers[old]
        _save_card_answers(answers)
    return WAITING


def saved_answer(code: str) -> str:
    """What the card's file says now, and nothing is changed: ``WAITING``,
    ``APPROVED`` or ``CANCELLED``, or "" when the card can't be used any more."""
    with _one_writer():
        entry = _card_answers().get(code, {})
    answer = entry.get("answer")
    if answer not in (WAITING, APPROVED, CANCELLED) or _ran_out(entry):
        return ""
    return answer


def answer_card(code: str, approved: bool) -> bool:
    """Leave the user's answer. False when the card can't take it any more.

    The buttons stay on the card when Digr's reply gets lost, so a second press
    can follow one that was saved. The same answer is taken again, and a no
    replaces a yes that hasn't been used. A no never becomes a yes, and a used
    yes is gone from the file, so there is nothing left to answer.
    """
    with _one_writer():
        answers = _card_answers()
        entry = answers.get(code, {})
        if entry.get("answer") not in (WAITING, APPROVED, CANCELLED):
            return False
        if approved and entry["answer"] == CANCELLED:
            return False
        entry["answer"] = APPROVED if approved else CANCELLED
        entry["at"] = time.time()
        # The same change can be on two cards. Only the latest answer counts, so
        # an unused yes on the other one goes.
        for other, its in list(answers.items()):
            same = other != code and its.get("promise") == entry.get("promise")
            if same and its.get("answer") == APPROVED:
                if approved:
                    del answers[other]
                else:
                    its["answer"] = CANCELLED
        _save_card_answers(answers)
    return True


def take_answer(code: str, promise: str) -> str:
    """The user's answer to this preview's card, "" when no card was shown.
    A yes is used up here, so one press allows one run. One that waited too long
    is wiped and comes back as ``RAN_OUT``."""
    with _one_writer():
        answers = _card_answers()
        entry = answers.get(code, {})
        if entry.get("promise") != promise:
            return ""
        ran_out = _ran_out(entry)
        if entry.get("answer") == APPROVED:
            del answers[code]
            _save_card_answers(answers)
        return RAN_OUT if ran_out else entry.get("answer", "")
