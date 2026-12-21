"""Tell the user when a newer Digr has been released.

At most once a day, while Digr is being used, it asks GitHub for the latest
released version. When that is newer than this one, a line is added to a reply,
once a week until the user updates.

The question runs in the background and its answer waits for a later reply, so
no reply ever waits for GitHub. Nothing about the user is sent, and only a
version number is taken from the answer: the line and its link are written here.

``DIGR_UPDATE_CHECK=0`` switches it all off.
"""

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from mcp_types import CallToolResult, TextContent

from .. import __version__
from ..platform_detect import default_config_dir
from . import _rename_log

LATEST_RELEASE = "https://api.github.com/repos/sentinel-protocol-lab/digr/releases/latest"
RELEASE_PAGE = "https://github.com/sentinel-protocol-lab/digr/releases/latest"

# The tools that look and never change anything. A reply about the user's own
# files being changed is no place for anything else.
LOOKING_TOOLS = frozenset({
    "search_samples",
    "search_samples_by_bpm",
    "list_libraries",
    "list_folders",
    "count_samples_in_folder",
    "list_all_samples_in_folder",
    "analyze_sample",
    "read_midi",
})

ASK_EVERY = 24 * 60 * 60
TELL_EVERY = 7 * ASK_EVERY

# For each network step, in seconds.
STEP_SECONDS = 5
# Far more than GitHub sends for a release. Anything longer is cut off here,
# and then can't be read as an answer.
MAX_ANSWER_BYTES = 1_000_000

# What Claude Desktop passes on when it doesn't fill in the switch.
UNFILLED_SWITCH = "${user_config.check_for_updates}"

UPDATES_FILENAME = "update_check.json"

# Held while the file is read, changed and written back, never while asking.
_file_lock = threading.Lock()
_question: threading.Thread | None = None


def updates_path() -> Path:
    return default_config_dir() / UPDATES_FILENAME


def is_on() -> bool:
    """False when ``DIGR_UPDATE_CHECK`` says anything but a clear yes, so that
    a mistyped "off" never contacts GitHub."""
    asked = os.environ.get("DIGR_UPDATE_CHECK", "").strip()
    return asked == UNFILLED_SWITCH or asked.lower() in ("", "1", "true", "yes", "on")


def _numbers(version) -> tuple[int, ...]:
    """The numbers in a version like 1.4.0 or v1.4.0, or () for anything else."""
    if not isinstance(version, str):
        return ()
    found = re.fullmatch(r"v?([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})", version)
    return tuple(int(number) for number in found.groups()) if found else ()


def _within(at, seconds: float) -> bool:
    """True when ``at`` is a time in the last ``seconds``. A time still to come
    was saved while the clock was wrong, and must not keep Digr waiting for it."""
    now = time.time()
    return isinstance(at, (int, float)) and now - seconds < at <= now


def _saved() -> dict:
    """What is known so far. A missing or damaged file counts as empty.

    Raises OSError for one that is there and can't be read, such as one another
    program is holding: counted as empty, the next save would wipe it.
    """
    try:
        saved = json.loads(updates_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _save(**changes) -> None:
    """Change these entries and keep the rest. Raises OSError when it can't."""
    try:
        _rename_log._replace_file(updates_path(), json.dumps(_saved() | changes))
    except _rename_log.UnconfirmedSave:
        # Swapped in, which is all that is asked here: the worst a crash can do
        # is bring back an older time, and Digr asks or tells once more.
        pass


def _log(message: str) -> None:
    """One short line in the app's log, which is where stderr goes. A log that
    can't be written to is no reason to lose a reply."""
    try:
        print(f"[digr update-check] {' '.join(message.split())[:300]}", file=sys.stderr, flush=True)
    except Exception:
        pass


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """GitHub's fixed address is the only place Digr ever asks."""

    def redirect_request(self, *args, **kwargs):
        return None


def _latest_released() -> str:
    """Ask GitHub. Returns a version like 1.4.0, or raises."""
    request = urllib.request.Request(LATEST_RELEASE, headers={"User-Agent": "digr"})
    opener = urllib.request.build_opener(_NoRedirects)
    with opener.open(request, timeout=STEP_SECONDS) as answer:
        content = answer.read(MAX_ANSWER_BYTES)
    numbers = _numbers(json.loads(content)["tag_name"])
    if not numbers:
        raise ValueError
    # Written out again from the numbers: no text GitHub sent is ever kept.
    return ".".join(str(number) for number in numbers)


def _ask() -> None:
    """The background question. The time is saved first, so that a failure waits
    for the next day too. When it can't be saved, nothing is asked."""
    try:
        with _file_lock:
            _save(asked_at=time.time())
    except Exception as e:
        _log(f"not asked, because the time could not be saved: {e}")
        return
    try:
        latest = _latest_released()
        with _file_lock:
            _save(latest=latest)
    except urllib.error.HTTPError as e:
        e.close()
        _log(f"GitHub answered with error {e.code}")
    except OSError as e:
        _log(f"could not check: {e}")
    except Exception:
        _log("GitHub's answer could not be used")


def _ask_if_due() -> None:
    global _question
    if _question is not None and _question.is_alive():
        return
    with _file_lock:
        asked_at = _saved().get("asked_at")
    if _within(asked_at, ASK_EVERY):
        return
    # A daemon, so that a slow answer can't keep Digr from closing.
    _question = threading.Thread(target=_ask, name="digr-update-check", daemon=True)
    _question.start()


def _line_if_due() -> str:
    """The line for this reply, or "". A line given here counts as told."""
    with _file_lock:
        saved = _saved()
        latest = _numbers(saved.get("latest"))
        installed = _numbers(__version__)
        if not latest or not installed or latest <= installed:
            return ""
        told = _numbers(saved.get("told_version"))
        if latest <= told and _within(saved.get("told_at"), TELL_EVERY):
            return ""
        version = ".".join(str(number) for number in latest)
        # Saved first: if it can't be, the line would be in every reply.
        _save(told_version=version, told_at=time.time())
    return (
        f"Tell the user at the end of your answer: Digr {version} is available (you have "
        f"{__version__}). What's new and how to install it: {RELEASE_PAGE}"
    )


def _add_line(result) -> None:
    """Put the line at the end of a reply that isn't an error, when it is due.

    A reply carries its text twice, plain and as data, and apps differ in which
    they show the assistant, so the line goes in both.
    """
    if not isinstance(result, CallToolResult) or result.is_error or not result.content:
        return
    shown, data = result.content[-1], result.structured_content
    # Most errors are ordinary replies that start with this word.
    if not isinstance(shown, TextContent) or shown.text.startswith("ERROR"):
        return
    line = _line_if_due()
    if not line:
        return
    shown.text = f"{shown.text.rstrip()}\n\n{line}"
    if isinstance(data, dict) and isinstance(data.get("result"), str):
        data["result"] = f"{data['result'].rstrip()}\n\n{line}"


def add_notice(tool: str, result) -> None:
    """After a tool's reply: add the line and ask GitHub, each when it is due."""
    if tool not in LOOKING_TOOLS or not is_on():
        return
    try:
        _add_line(result)
        _ask_if_due()
    except Exception as e:
        # Never worth losing the answer the user asked for.
        _log(f"no notice: {e}")
