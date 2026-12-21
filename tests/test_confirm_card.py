"""The confirmation card: what it shows, who can answer it, and what an answer does.

Every test goes through the server, as an app does: the card's text is kept
from what a preview printed there.
"""

import json
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager

import pytest
from mcp.client import Client, advertise
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID

from digr.config import Config
from digr.server import create_server
from digr.tools import _rename_log, _shared, folders
from digr.tools.confirm_card import CARD, PAGE
from tests.conftest import preview_code, search_code
from tests.test_move_folder_drives import (  # noqa: F401 (fixtures)
    _drive,
    _job_code,
    kits,
    slow_clock,
    two_drives,
)

SHOWS_CARDS = advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})


@asynccontextmanager
async def app(cards=True, libraries=None, mode="legacy"):
    """An app connected to Digr. ``call`` returns a reply as text."""
    server = create_server(Config(libraries=libraries or {}))
    async with Client(server, mode=mode, extensions=[SHOWS_CARDS] if cards else None) as client:

        async def call(tool, **arguments):
            result = await client.call_tool(tool, arguments)
            return "".join(part.text for part in result.content)

        client.call = call
        yield client


@pytest.fixture(autouse=True)
def _no_audio_warm_up(monkeypatch):
    """Each server would load the audio engine first; nothing here needs it."""
    monkeypatch.setattr("digr.server.warm_audio_stack", lambda: None)
    monkeypatch.setattr("digr.server._HANDSHAKE_HEAD_START_SECONDS", 0)


@pytest.fixture
def kicks(tmp_path):
    folder = tmp_path / "Drums"
    folder.mkdir()
    for name in ("kick 01.wav", "kick 02.wav", "kick deep.wav"):
        (folder / name).write_bytes(b"made up: " + name.encode())
    return folder


def _paths(folder):
    return sorted(str(p) for p in folder.glob("*.wav"))


async def _card(client, preview):
    return json.loads(
        await client.call("show_confirmation_card", preview_code=preview_code(preview))
    )


# ---------------------------------------------------------------------------
# What the assistant and the card are given
# ---------------------------------------------------------------------------


async def test_the_answer_tool_is_for_the_card_only():
    async with app() as client:
        tools = {tool.name: tool.meta for tool in (await client.list_tools()).tools}
        page = (await client.read_resource(CARD)).contents[0]

    assert tools["confirm_change"]["ui"] == {"resourceUri": CARD, "visibility": ["app"]}
    assert tools["show_confirmation_card"]["ui"] == {"resourceUri": CARD}
    assert page.mime_type == APP_MIME_TYPE
    assert page.text == PAGE


def test_the_page_loads_nothing_and_never_reads_text_as_html():
    for unwanted in ("http:", "https:", "src=", "@import", "innerHTML", "outerHTML", "eval("):
        assert unwanted not in PAGE


# ---------------------------------------------------------------------------
# What the card shows
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_the_card_shows_the_preview_without_the_lines_for_the_assistant(
    mode, kicks, tmp_path
):
    async with app(libraries={"Mine": kicks}, mode=mode) as client:
        preview = await client.call(
            "collect_samples", keyword="kick", destination=str(tmp_path / "To"), move=True
        )
        card = await _card(client, preview)

    assert "Search code:" in preview and "ACTION REQUIRED" in preview
    for hidden in ("Search code", "collect_search_results", "Preview code", "ACTION REQUIRED"):
        assert hidden not in card["preview"]
    for name in ("kick 01.wav", "kick 02.wav", "kick deep.wav"):
        assert name in card["preview"]
    assert str(tmp_path / "To") in card["preview"]
    assert "Projects that use these files" in card["preview"]
    # Nothing else is left out: every other line of the preview is on the card.
    left_out = {line for line in preview.splitlines() if line.strip()} - set(
        card["preview"].splitlines()
    )
    assert len(left_out) == 4
    assert (card["button"], card["other"]) == ("Move 3 files", "Cancel")


async def test_each_kind_of_change_names_itself_on_the_button(kicks, tmp_path):
    async with app() as client:
        seen = {}

        async def button(kind, tool, **arguments):
            seen[kind] = (await _card(client, await client.call(tool, **arguments)))["button"]

        one = _paths(kicks)[:1]
        to = str(tmp_path / "To")
        await button("one file", "copy_samples", filepaths=one, destination=to, move=True)
        await button("files", "copy_samples", filepaths=_paths(kicks), destination=to, move=True)
        await button("rename", "rename_with_metadata", filepaths=_paths(kicks), prefix="A")
        await button("folder", "move_folder", folder=str(kicks), destination=to)
        await button("folder name", "move_folder", folder=str(kicks), new_name="Kicks")
        _rename_log.begin_change(_rename_log.FILE_MOVE, [(tmp_path / "old" / "kick 01.wav", kicks / "kick 01.wav")])
        await button("undo", "undo_change")
        _rename_log.begin_change(_rename_log.FILE_MOVE, [(tmp_path / "a.wav", tmp_path / "gone.wav")])
        await button("undo, gone", "undo_change")

    assert seen == {
        "one file": "Move 1 file",
        "files": "Move 3 files",
        "rename": "Rename 3 files",
        "folder": "Move this folder",
        "folder name": "Rename this folder",
        "undo": "Undo this change",
        "undo, gone": "Remove from the history",
    }


async def test_the_card_never_shows_text_the_assistant_sends(kicks, tmp_path):
    """The assistant gives a code and nothing else, and an unknown one has no card."""
    async with app() as client:
        schema = {t.name: t for t in (await client.list_tools()).tools}["show_confirmation_card"]
        card = json.loads(await client.call("show_confirmation_card", preview_code="nope"))

    assert set(schema.input_schema["properties"]) == {"preview_code"}
    assert set(card) == {"error"}


async def test_an_app_without_cards_is_told_to_ask_the_user(kicks, tmp_path):
    async with app(cards=False) as client:
        preview = await client.call(
            "copy_samples", filepaths=_paths(kicks), destination=str(tmp_path / "To"), move=True
        )
        card = await _card(client, preview)

    assert "doesn't show cards" in card["error"]
    assert not _rename_log.card_answers_path().exists()


async def test_an_app_without_cards_cannot_answer_another_apps_card(kicks, tmp_path):
    """Such an app may offer its assistant every tool, the card's own included."""
    async with app() as client, app(cards=False) as other:
        preview = await client.call(
            "copy_samples", filepaths=_paths(kicks), destination=str(tmp_path / "To"), move=True
        )
        await _card(client, preview)
        code = preview_code(preview)

        assert await other.call("confirm_change", preview_code=code, go_ahead=True) == "unusable"
        assert await client.call("confirm_change", preview_code=code, go_ahead=True) == "approved"


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------


async def test_a_press_only_records_the_answer(kicks, tmp_path):
    before = _paths(kicks)
    async with app() as client:
        preview = await client.call(
            "copy_samples", filepaths=before, destination=str(tmp_path / "To"), move=True
        )
        code = preview_code(preview)
        too_early = await client.call("confirm_change", preview_code=code, go_ahead=True)
        await _card(client, preview)
        first = await client.call("confirm_change", preview_code=code, go_ahead=True)
        again = await client.call("confirm_change", preview_code=code, go_ahead=False)
        shown_again = await _card(client, preview)

    assert (too_early, first, again) == ("unusable", "approved", "cancelled")
    assert "already cancelled" in shown_again["error"]
    assert _paths(kicks) == before
    assert not (tmp_path / "To").exists()


async def test_asking_what_was_answered_changes_nothing(kicks, tmp_path):
    """A card asks when its chat is opened again, so it shows no used buttons."""
    async with app() as client:
        move = {"filepaths": _paths(kicks), "destination": str(tmp_path / "To"), "move": True}
        preview = await client.call("copy_samples", **move)
        code = preview_code(preview)

        async def asked():
            before = _rename_log.card_answers_path()
            before = before.read_bytes() if before.exists() else None
            answer = await client.call("confirm_change", preview_code=code)
            assert before is None or _rename_log.card_answers_path().read_bytes() == before
            return answer

        assert await asked() == "unusable"
        await _card(client, preview)
        assert await asked() == "waiting"
        # Asking is not a press.
        assert "NOT DONE" in await client.call(
            "copy_samples", **move, confirm=True, preview_code=code
        )
        await client.call("confirm_change", preview_code=code, go_ahead=True)
        assert await asked() == "approved"
        _pressed(code, minutes_ago=11)
        assert await asked() == "unusable"
        _pressed(code, minutes_ago=1)
        assert "NOT DONE" not in await client.call(
            "copy_samples", **move, confirm=True, preview_code=code
        )
        assert await asked() == "unusable"

        undo = await client.call("undo_change")
        code = preview_code(undo)
        await _card(client, undo)
        await client.call("confirm_change", preview_code=code, go_ahead=False)
        assert await asked() == "cancelled"


async def test_an_answer_that_cannot_be_saved_is_not_a_yes(kicks, tmp_path, monkeypatch):
    async with app() as client:
        preview = await client.call(
            "copy_samples", filepaths=_paths(kicks), destination=str(tmp_path / "To"), move=True
        )
        await _card(client, preview)

        def full(path, content):
            raise OSError("the disk is full")

        monkeypatch.setattr(_rename_log, "_replace_file", full)
        answer = await client.call(
            "confirm_change", preview_code=preview_code(preview), go_ahead=True
        )
        other = await client.call(
            "copy_samples", filepaths=_paths(kicks)[:1], destination=str(tmp_path / "To"), move=True
        )
        card = await _card(client, other)

    assert answer == "not saved"
    assert _rename_log._card_answers()[preview_code(preview)]["answer"] == _rename_log.WAITING
    assert "the disk is full" in card["error"]


def _press_in_another_digr(code: str, approved: bool) -> str:
    """Answer the card from a second process, as Claude Desktop does."""
    script = (
        "import sys; from digr.tools import _rename_log; "
        "print(_rename_log.answer_card(sys.argv[1], sys.argv[2] == 'yes'))"
    )
    run = subprocess.run(
        [sys.executable, "-c", script, code, "yes" if approved else "no"],
        capture_output=True, text=True, check=True, timeout=60,
    )
    return run.stdout.strip()


@pytest.mark.parametrize("approved", [True, False])
def test_an_answer_given_in_another_digr_counts_here_once(approved):
    assert _rename_log.wait_for_answer("abcde", "this") == _rename_log.WAITING
    # Twice, as when the first reply is lost: still one answer.
    assert _press_in_another_digr("abcde", approved) == "True"
    assert _press_in_another_digr("abcde", approved) == "True"

    expected = _rename_log.APPROVED if approved else _rename_log.CANCELLED
    assert _rename_log.take_answer("abcde", "another preview") == ""
    assert _rename_log.take_answer("abcde", "this") == expected
    # A yes is used up. A no stays a no.
    assert _rename_log.take_answer("abcde", "this") == ("" if approved else expected)
    assert _press_in_another_digr("abcde", True) == "False"


def test_a_yes_left_by_an_older_preview_is_wiped_by_a_new_card():
    _rename_log.wait_for_answer("abcde", "older")
    _rename_log.answer_card("abcde", True)

    assert _rename_log.wait_for_answer("abcde", "newer") == _rename_log.WAITING
    assert _rename_log.take_answer("abcde", "newer") == _rename_log.WAITING


@pytest.mark.parametrize(
    "content",
    ["", "not json", "[]", '{"abcde": "approved"}', '{"abcde": ' * 100_000],
    ids=["empty", "not json", "a list", "no entry", "nested too deep"],
)
def test_a_damaged_answers_file_holds_no_yes(content):
    _rename_log.card_answers_path().write_text(content)

    assert _rename_log.take_answer("abcde", "this") == ""
    assert _rename_log.answer_card("abcde", True) is False
    assert _rename_log.wait_for_answer("abcde", "this") == _rename_log.WAITING
    assert _rename_log.answer_card("abcde", True) is True


def test_a_no_never_becomes_a_yes_and_a_used_yes_cannot_be_answered_again():
    _rename_log.wait_for_answer("abcde", "this")
    assert _rename_log.answer_card("abcde", False) is True
    assert _rename_log.answer_card("abcde", True) is False
    assert _rename_log.take_answer("abcde", "this") == _rename_log.CANCELLED

    _rename_log.wait_for_answer("fghij", "that")
    _rename_log.answer_card("fghij", True)
    assert _rename_log.take_answer("fghij", "that") == _rename_log.APPROVED
    assert _rename_log.answer_card("fghij", True) is False
    assert _rename_log.answer_card("fghij", False) is False
    assert _rename_log.take_answer("fghij", "that") == ""


def _pressed(code, minutes_ago):
    """Make a saved yes look as if it was pressed then; None leaves no time."""
    answers = _rename_log._card_answers()
    if minutes_ago is None:
        del answers[code]["at"]
    else:
        answers[code]["at"] = time.time() - minutes_ago * 60
    _rename_log.card_answers_path().write_text(json.dumps(answers))


def test_an_answer_waits_its_turn_while_another_digr_is_writing(monkeypatch):
    """The assistant's Digr and the card's must never write over each other."""
    monkeypatch.setattr(_rename_log, "LOCK_SECONDS", 0.2)
    _rename_log.wait_for_answer("abcde", "this")

    with _rename_log._one_writer(), pytest.raises(_rename_log.HistoryError, match="busy"):
        _rename_log.answer_card("abcde", True)
    assert _rename_log.answer_card("abcde", True) is True

    with _rename_log._one_writer(), pytest.raises(_rename_log.HistoryError, match="busy"):
        _rename_log.take_answer("abcde", "this")
    assert _rename_log.take_answer("abcde", "this") == _rename_log.APPROVED


def test_only_the_newest_cards_are_kept():
    for number in range(_rename_log.MAX_CARD_ANSWERS + 3):
        _rename_log.wait_for_answer(f"code{number}", "x")

    kept = list(_rename_log._card_answers())
    assert len(kept) == _rename_log.MAX_CARD_ANSWERS
    assert kept[0] == "code3"


def test_the_promise_changes_with_anything_the_yes_covers(kicks, tmp_path):
    kick, other = sorted(kicks.iterdir())[:2]

    def promise(action="move", changes=((kick, tmp_path / "a.wav"),), contents=()):
        return _shared.get_preview(
            _shared.save_preview(action, list(changes), contents)
        ).promise

    first = promise()
    assert promise() == first
    assert promise(action="rename") != first
    assert promise(changes=((kick, tmp_path / "b.wav"),)) != first
    assert promise(changes=((other, tmp_path / "a.wav"),)) != first
    assert promise(contents=("something inside",)) != first
    kick.write_bytes(b"a different recording")
    assert promise() != first


# ---------------------------------------------------------------------------
# Only the card's yes counts, in an app that shows cards
# ---------------------------------------------------------------------------


def _tree(folder):
    """Every file and folder under ``folder``, with what each file holds."""
    return {
        str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None
        for p in folder.rglob("*")
        if not os.path.basename(p).startswith(".")
    }


def _moved_earlier(kind, now, tmp_path):
    """A change for an undo to put back."""
    before = tmp_path / "Before" / now.name
    before.parent.mkdir()
    _rename_log.begin_change(kind, [(before, now)])


# Everything that needs a preview's code: the tool, what it is asked for, and
# what has to be there first.
CHANGES = {
    "collect_samples": lambda k, t: ("collect_samples", {"keyword": "kick", "move": True, "destination": str(t / "To")}),
    "copy_samples": lambda k, t: ("copy_samples", {"filepaths": _paths(k), "move": True, "destination": str(t / "To")}),
    "collect_search_results": lambda k, t: (
        "collect_search_results", {"result_numbers": "1,2", "move": True, "destination": str(t / "To")}
    ),
    "sort_samples": lambda k, t: ("sort_samples", {"source_keyword": "kick", "move": True, "destination": str(t / "To")}),
    "rename_with_metadata": lambda k, t: ("rename_with_metadata", {"filepaths": _paths(k), "prefix": "A"}),
    "move_folder": lambda k, t: ("move_folder", {"folder": str(k / "Deep"), "destination": str(t / "To")}),
    "undo_change, files": lambda k, t: (
        _moved_earlier(_rename_log.FILE_MOVE, k / "kick 01.wav", t) or ("undo_change", {})
    ),
    "undo_change, a folder": lambda k, t: (
        _moved_earlier(_rename_log.FOLDER_MOVE, k / "Deep", t) or ("undo_change", {})
    ),
}


@pytest.fixture
def library(kicks):
    """The kicks, and a folder of its own that may be moved."""
    (kicks / "Deep").mkdir()
    (kicks / "Deep" / "sub.wav").write_bytes(b"made up")
    (kicks / "kick deep.wav").rename(kicks / "Deep" / "kick deep.wav")
    return kicks


@pytest.fixture
def ask(library, tmp_path):
    """Ask one tool for its change, ready to be asked again with the go-ahead."""

    async def ready(client, name):
        tool, arguments = CHANGES[name](library, tmp_path)
        if name == "collect_search_results":
            found = await client.call("search_samples", keyword="kick")
            arguments["search_code"] = search_code(found)

        async def asked(**more):
            return await client.call(tool, **arguments, **more)

        return asked

    return ready


def _press(client, code, go_ahead=True):
    return client.call("confirm_change", preview_code=code, go_ahead=go_ahead)


@pytest.mark.parametrize("name", CHANGES)
async def test_a_change_waits_for_the_press_and_one_press_allows_one_run(
    name, ask, library, tmp_path
):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, name)
        preview = await asked()
        code = preview_code(preview)
        before = _tree(tmp_path)

        no_card = await asked(confirm=True, preview_code=code)
        await _card(client, preview)
        no_press = await asked(confirm=True, preview_code=code)

        for refused in (no_card, no_press):
            assert refused.startswith("NOT DONE: nothing was ")
            assert "the user has not pressed the button on its card" in refused
            # The card on screen keeps answering for this very preview.
            assert preview_code(refused) == code
        assert _tree(tmp_path) == before

        assert await _press(client, code) == "approved"
        assert _tree(tmp_path) == before
        done = await asked(confirm=True, preview_code=code)
        after = _tree(tmp_path)
        assert "NOT DONE" not in done
        assert after != before

        await asked(confirm=True, preview_code=code)
        assert _tree(tmp_path) == after


@pytest.mark.parametrize("name", CHANGES)
async def test_a_cancelled_change_never_runs(name, ask, library, tmp_path):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, name)
        preview = await asked()
        code = preview_code(preview)
        before = _tree(tmp_path)
        await _card(client, preview)
        await _press(client, code, go_ahead=False)

        for _ in range(2):
            refused = await asked(confirm=True, preview_code=code)
            assert 'the user pressed "Cancel" on its card' in refused
            assert "only if they ask for it again" in refused
            assert "ACTION REQUIRED" not in refused
        assert "already cancelled" in (await _card(client, preview))["error"]
        assert _tree(tmp_path) == before

        # Asked for again, it gets a card of its own, and the old no doesn't count.
        again = await asked()
        assert preview_code(again) != code
        await _card(client, again)
        assert await _press(client, preview_code(again)) == "approved"
        assert "NOT DONE" not in await asked(confirm=True, preview_code=preview_code(again))
        assert _tree(tmp_path) != before


async def test_a_file_changed_after_the_preview_is_not_moved_by_a_press(ask, library, tmp_path):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, "copy_samples")
        preview = await asked()
        code = preview_code(preview)
        await _card(client, preview)
        (library / "kick 01.wav").write_bytes(b"saved again")
        await _press(client, code)
        before = _tree(tmp_path)

        refused = await asked(confirm=True, preview_code=code)

        assert "are not the ones in that preview, or a file was edited since" in refused
        # What would happen now is a new preview, and the old press isn't its yes.
        assert preview_code(refused) != code
        again = await asked(confirm=True, preview_code=preview_code(refused))
        assert "the user has not pressed the button" in again
        assert _tree(tmp_path) == before


async def test_a_yes_that_cannot_be_used_up_allows_nothing(ask, library, tmp_path, monkeypatch):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, "copy_samples")
        preview = await asked()
        code = preview_code(preview)
        await _card(client, preview)
        await _press(client, code)
        before = _tree(tmp_path)

        def full(path, content):
            raise OSError("the disk is full")

        with monkeypatch.context() as broken:
            broken.setattr(_rename_log, "_replace_file", full)
            refused = await asked(confirm=True, preview_code=code)
        assert "could not be read (the disk is full)" in refused
        assert _tree(tmp_path) == before

        # The press still counts once the file can be written.
        assert "NOT DONE" not in await asked(confirm=True, preview_code=code)


async def test_cancel_after_a_yes_whose_reply_was_lost_stops_the_change(ask, library, tmp_path):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, "copy_samples")
        preview = await asked()
        code = preview_code(preview)
        before = _tree(tmp_path)
        await _card(client, preview)

        assert await _press(client, code) == "approved"
        assert await _press(client, code, go_ahead=False) == "cancelled"
        refused = await asked(confirm=True, preview_code=code)

        assert 'the user pressed "Cancel" on its card' in refused
        assert _tree(tmp_path) == before


async def _two_cards(client, asked):
    """The same change asked for twice, so each preview has a card of its own."""
    codes = []
    for _ in range(2):
        preview = await asked()
        await _card(client, preview)
        codes.append(preview_code(preview))
    assert codes[0] != codes[1]
    return codes


async def test_cancel_also_stops_a_yes_left_on_another_card_for_the_same_change(
    ask, library, tmp_path
):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, "copy_samples")
        first, second = await _two_cards(client, asked)
        before = _tree(tmp_path)
        await _press(client, first)
        await _press(client, second, go_ahead=False)

        for code in (first, second):
            refused = await asked(confirm=True, preview_code=code)
            assert 'the user pressed "Cancel" on its card' in refused
        assert _tree(tmp_path) == before


async def test_a_yes_left_on_another_card_cannot_repeat_a_change_that_was_undone(
    ask, library, tmp_path
):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, "copy_samples")
        first, second = await _two_cards(client, asked)
        files = _paths(library)
        await _press(client, first)
        await _press(client, second)
        assert "NOT DONE" not in await asked(confirm=True, preview_code=second)
        assert _paths(library) == []
        undo = await client.call("undo_change")
        await _card(client, undo)
        await _press(client, preview_code(undo))
        await client.call("undo_change", confirm=True, preview_code=preview_code(undo))
        assert _paths(library) == files

        assert "NOT DONE" in await asked(confirm=True, preview_code=first)
        assert _paths(library) == files


@pytest.mark.parametrize("approved", [True, False])
def test_an_answer_leaves_a_yes_for_a_different_change_alone(approved):
    _rename_log.wait_for_answer("abcde", "this")
    _rename_log.wait_for_answer("fghij", "that")
    _rename_log.answer_card("abcde", True)
    _rename_log.answer_card("fghij", approved)

    assert _rename_log.take_answer("abcde", "this") == _rename_log.APPROVED


async def test_the_same_button_pressed_twice_still_allows_one_run(ask, library, tmp_path):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, "copy_samples")
        preview = await asked()
        code = preview_code(preview)
        await _card(client, preview)

        assert [await _press(client, code), await _press(client, code)] == ["approved"] * 2
        assert "NOT DONE" not in await asked(confirm=True, preview_code=code)
        assert await _press(client, code) == "unusable"
        assert _rename_log._card_answers() == {}


async def test_a_yes_still_counts_just_before_it_runs_out(ask, library):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, "copy_samples")
        preview = await asked()
        code = preview_code(preview)
        await _card(client, preview)
        await _press(client, code)
        _pressed(code, minutes_ago=9.5)

        assert "NOT DONE" not in await asked(confirm=True, preview_code=code)


# Pressed in the future: the computer's clock was set back since.
@pytest.mark.parametrize("minutes_ago", [10.5, 600, -5, None])
async def test_a_yes_that_ran_out_needs_a_new_card(minutes_ago, ask, library, tmp_path):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, "copy_samples")
        preview = await asked()
        code = preview_code(preview)
        before = _tree(tmp_path)
        await _card(client, preview)
        await _press(client, code)
        _pressed(code, minutes_ago)

        refused = await asked(confirm=True, preview_code=code)
        assert "has run out: it lasts 10 minutes from the press" in refused
        assert _tree(tmp_path) == before

        # A new code, so the answered card isn't taken for one still waiting.
        new = preview_code(refused)
        assert new != code
        assert "No preview is waiting" in (await _card(client, preview))["error"]
        assert "button" in await _card(client, refused)
        await _press(client, new)
        assert "NOT DONE" not in await asked(confirm=True, preview_code=new)
        assert _tree(tmp_path) != before


def test_a_card_whose_yes_ran_out_can_be_shown_and_answered_again():
    _rename_log.wait_for_answer("abcde", "this")
    _rename_log.answer_card("abcde", True)
    assert _rename_log.wait_for_answer("abcde", "this") == _rename_log.APPROVED
    _pressed("abcde", minutes_ago=11)

    assert _rename_log.wait_for_answer("abcde", "this") == _rename_log.WAITING
    assert _rename_log.take_answer("abcde", "this") == _rename_log.WAITING


async def test_a_cards_preview_needs_the_press_whichever_app_asks(library, tmp_path):
    """Two apps can share one running Digr, and only one of them shows cards."""
    move = {"filepaths": _paths(library), "move": True, "destination": str(tmp_path / "To")}
    async with app(libraries={"Mine": library}) as client, app(cards=False) as other:
        preview = await client.call("copy_samples", **move)
        code = preview_code(preview)
        await _card(client, preview)
        before = _tree(tmp_path)

        refused = await other.call("copy_samples", **move, confirm=True, preview_code=code)
        assert "the user has not pressed the button on its card" in refused
        assert _tree(tmp_path) == before

        # Its own preview, asked about its own way. The card's still needs the press.
        own = preview_code(refused)
        assert own != code
        assert "ask for their go-ahead" in refused
        still = await other.call("copy_samples", **move, confirm=True, preview_code=code)
        assert "has not pressed" in still
        assert "NOT DONE" not in await other.call(
            "copy_samples", **move, confirm=True, preview_code=own
        )


async def test_a_copy_needs_no_card(library, tmp_path):
    async with app(libraries={"Mine": library}) as client:
        await client.call(
            "collect_samples", keyword="kick", destination=str(tmp_path / "To"), confirm=True
        )

    assert (tmp_path / "To").exists()
    assert not _rename_log.card_answers_path().exists()


@pytest.mark.parametrize("name", CHANGES)
async def test_without_cards_the_code_is_enough_and_no_card_is_mentioned(
    name, ask, library, tmp_path
):
    async with app(cards=False, libraries={"Mine": library}) as client:
        asked = await ask(client, name)
        preview = await asked()
        before = _tree(tmp_path)
        done = await asked(confirm=True, preview_code=preview_code(preview))

    assert "ACTION REQUIRED: Show the user this preview and ask for their go-ahead." in preview
    assert "show_confirmation_card" not in preview
    assert "NOT DONE" not in done
    assert _tree(tmp_path) != before


async def test_an_unfinished_folder_move_carries_on_without_a_card_but_is_not_removed_without_one(
    kits, tmp_path, two_drives, slow_clock  # noqa: F811 (fixtures)
):
    request = {"folder": str(kits), "destination": str(_drive(tmp_path))}
    async with app() as client:
        preview = await client.call("move_folder", **request)
        await _card(client, preview)
        await _press(client, preview_code(preview))
        started = await client.call(
            "move_folder", **request, confirm=True, preview_code=preview_code(preview)
        )
        stop = await client.call("move_folder", **request, cancel=True)
        card = await _card(client, stop)
        code = preview_code(stop)
        before = _tree(tmp_path)
        refused = await client.call(
            "move_folder", **request, cancel=True, confirm=True, preview_code=code
        )
        assert "the user has not pressed the button on its card" in refused
        await _press(client, code, go_ahead=False)
        kept = await client.call(
            "move_folder", **request, cancel=True, confirm=True, preview_code=code
        )
        assert _tree(tmp_path) == before

        reply = started
        for _ in range(30):
            if not _job_code(reply):
                break
            reply = await client.call("move_folder", job_code=_job_code(reply), confirm=True)

    assert (card["button"], card["other"]) == ("Remove the unfinished copy", "Keep it")
    assert card["cancelled"] == "Kept. Nothing was changed."
    assert 'the user pressed "Keep it" on its card' in kept
    assert _job_code(started)
    assert "Moved the folder" in reply


# ---------------------------------------------------------------------------
# What the user and the assistant are told
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", CHANGES)
async def test_with_cards_every_preview_sends_the_assistant_to_the_card(name, ask, library):
    async with app(libraries={"Mine": library}) as client:
        preview = await (await ask(client, name))()
        instructions = client.instructions

    assert "ACTION REQUIRED: Call show_confirmation_card with this preview_code" in preview
    assert "not a yes in the chat" in preview
    assert "ask for their go-ahead" not in preview
    assert "When a preview says to call show_confirmation_card, do that" in instructions


async def test_the_card_says_what_the_change_does_and_that_it_can_be_undone(library, ask):
    async with app(libraries={"Mine": library}) as client:
        shown = {
            name: (await _card(client, await (await ask(client, name))()))["preview"]
            for name in ("copy_samples", "rename_with_metadata", "move_folder")
        }

    moved = "This moves the files out of their current folders. Digr can undo it."
    renamed = "This changes the names of the files. Digr can undo it."
    assert shown["copy_samples"].endswith(moved)
    assert shown["rename_with_metadata"].endswith(renamed)
    assert "may not find them after the move.\n" in shown["copy_samples"]
    assert "may not find them after the rename.\n" in shown["rename_with_metadata"]
    assert shown["move_folder"].endswith("may not find them after the move.")


async def test_a_rename_and_its_undo_say_which_folder_each_file_is_in(tmp_path):
    folders = [tmp_path / "Kits A", tmp_path / "Kits B"]
    for folder in folders:
        folder.mkdir()
        (folder / "kick.wav").write_bytes(b"made up")
    files = [str(folder / "kick.wav") for folder in folders]
    lines = [f"In {folder}{os.sep}" for folder in folders]
    async with app() as client:
        cards = [
            (await _card(client, await client.call(
                "rename_with_metadata", filepaths=[file], prefix="A"
            )))["preview"]
            for file in files
        ]
        both = await client.call("rename_with_metadata", filepaths=files, prefix="A")
        await _card(client, both)
        await _press(client, preview_code(both))
        await client.call(
            "rename_with_metadata", filepaths=files, prefix="A",
            confirm=True, preview_code=preview_code(both),
        )
        undo = (await _card(client, await client.call("undo_change")))["preview"]

    for card, line in zip(cards, lines):
        assert line in card.splitlines()
    assert cards[0] != cards[1]
    for shown in (both, undo):
        assert [line for line in shown.splitlines() if line.startswith("In ")] == lines


async def test_an_undo_drops_no_file_its_card_said_would_stay(tmp_path):
    before, now = [tmp_path / n for n in ("a.wav", "b.wav")], [tmp_path / n for n in ("A_a.wav", "A_b.wav")]
    _rename_log.begin_change(_rename_log.FILE_RENAME, list(zip(before, now)))
    for path in (*now, before[1]):
        path.write_bytes(b"made up")
    async with app() as client:
        preview = await client.call("undo_change")
        card = await _card(client, preview)
        assert "They stay in the history" in card["preview"]
        now[1].rename(tmp_path / "mine.wav")
        await _press(client, preview_code(preview))

        refused = await client.call("undo_change", confirm=True, preview_code=preview_code(preview))

        assert "NOT DONE" in refused and "will be removed from the history" in refused
        assert now[0].exists()
        ((entry,),) = [_rename_log.read_history()]
        assert len(entry["renames"]) == 2


@pytest.fixture
def folder_gone(tmp_path):
    """A folder move whose folder has been deleted since."""
    _rename_log.begin_change(_rename_log.FOLDER_MOVE, [(tmp_path / "Was", tmp_path / "Gone")])


async def test_a_folder_move_that_cannot_be_undone_leaves_the_history_only_by_the_press(folder_gone):
    async with app() as client:
        preview = await client.call("undo_change")
        code = preview_code(preview)
        await _card(client, preview)

        for wrong in ("", code):
            refused = await client.call("undo_change", confirm=True, preview_code=wrong)
            assert "NOT DONE: nothing was removed" in refused
            assert len(_rename_log.read_history()) == 1

        await _press(client, code)
        done = await client.call("undo_change", confirm=True, preview_code=code)
        assert "Removed from the history" in done
        assert _rename_log.read_history() == []


async def test_a_press_that_lands_during_a_refusal_is_not_wasted(folder_gone, monkeypatch):
    check = folders.why_not_approved
    async with app() as client:
        preview = await client.call("undo_change")
        code = preview_code(preview)
        await _card(client, preview)

        def pressed_just_after(*asked):
            reason = check(*asked)
            _rename_log.answer_card(code, True)
            return reason

        with monkeypatch.context() as during:
            during.setattr(folders, "why_not_approved", pressed_just_after)
            refused = await client.call("undo_change", confirm=True, preview_code=code)
        assert "NOT DONE" in refused

        done = await client.call("undo_change", confirm=True, preview_code=code)
        assert "Removed from the history" in done


async def test_the_card_warns_about_files_inside_an_installed_program(tmp_path):
    inside = tmp_path / "Some DAW.app" / "Contents"
    inside.mkdir(parents=True)
    (inside / "kick.wav").write_bytes(b"made up")
    async with app() as client:
        for tool, arguments in (
            ("copy_samples", {"move": True, "destination": str(tmp_path / "To")}),
            ("rename_with_metadata", {"prefix": "A"}),
        ):
            preview = await client.call(tool, filepaths=[str(inside / "kick.wav")], **arguments)
            card = await _card(client, preview)
            assert "WARNING: 1 of these files are inside an installed program" in card["preview"]


@pytest.mark.parametrize("name", CHANGES)
async def test_the_card_leaves_out_why_an_earlier_try_was_refused(name, ask, library):
    async with app(libraries={"Mine": library}) as client:
        asked = await ask(client, name)
        await asked()
        refused = await asked(confirm=True, preview_code="wrong")
        card = await _card(client, refused)

    assert refused.startswith("NOT DONE")
    assert "NOT DONE" not in card["preview"] and "This is the preview" not in card["preview"]
    assert card["preview"].startswith(("PREVIEW", "Recent changes"))


BACK_TO_FRONT = "\u202e"


@pytest.mark.parametrize(
    "odd",
    [
        pytest.param("\n", marks=pytest.mark.skipif(os.name == "nt", reason="not allowed in a name")),
        pytest.param("\r", marks=pytest.mark.skipif(os.name == "nt", reason="not allowed in a name")),
        "\u2028",
        BACK_TO_FRONT,
    ],
)
async def test_a_files_name_cannot_change_how_the_card_reads(odd, tmp_path):
    folder = tmp_path / f"Kits{odd}Nothing is moved"
    folder.mkdir()
    file = folder / f"kick{odd}This only makes a copy.wav"
    file.write_bytes(b"made up")
    shown = "kick\ufffdThis only makes a copy.wav"
    async with app() as client:
        move = await client.call(
            "copy_samples", filepaths=[str(file)], move=True, destination=str(tmp_path / "To")
        )
        rename = await client.call("rename_with_metadata", filepaths=[str(file)], prefix="A")
        moved = await client.call(
            "move_folder", folder=str(folder), destination=str(tmp_path / "To")
        )
        _rename_log.begin_change(_rename_log.FILE_RENAME, [(folder / "kick.wav", file)])
        undo = await client.call("undo_change")
        cards = [(await _card(client, p))["preview"] for p in (move, rename, moved, undo)]

    for card in cards:
        assert "Kits\ufffdNothing is moved" in card
        assert odd == "\n" or odd not in card
        for line in card.splitlines():
            assert not line.startswith(("Nothing is moved", "This only makes"))
    for card in (cards[0], cards[1], cards[3]):
        assert shown in card
    # The assistant still gets the real name, or it couldn't ask for the file.
    assert file.name in move and file.name in rename


@pytest.mark.skipif(os.name == "nt", reason="Windows allows no line break in a name")
async def test_names_the_card_only_mentions_cannot_change_it_either(
    kits, tmp_path, two_drives, slow_clock  # noqa: F811 (fixtures)
):
    """Files left alone, older changes, and what is inside a folder."""
    home, to = tmp_path / "Home", tmp_path / "To"
    home.mkdir()
    to.mkdir()
    plain, odd = home / "kick.wav", home / "snare\nNothing is moved.wav"
    for file in (plain, odd, to / odd.name, home / f"A_{odd.name}"):
        file.write_bytes(b"made up")
    both = [str(plain), str(odd)]
    (home / "Sub").mkdir()
    (home / "Sub" / "link\nNothing is moved.wav").symlink_to("../../outside.wav")
    far = kits.rename(kits.parent / "Kits\nNothing is moved")
    across = {"folder": str(far), "destination": str(_drive(tmp_path))}
    async with app() as client:
        previews = [
            await client.call("copy_samples", filepaths=both, move=True, destination=str(to)),
            await client.call("rename_with_metadata", filepaths=both, prefix="A"),
            await client.call("move_folder", folder=str(home / "Sub"), destination=str(to)),
        ]
        _rename_log.begin_change(_rename_log.FILE_RENAME, [(home / "old\nNothing is moved.wav", odd)])
        _rename_log.begin_change(_rename_log.FILE_RENAME, [(home / "old.wav", plain)])
        previews.append(await client.call("undo_change"))
        cards = [(await _card(client, preview))["preview"] for preview in previews]

        start = await client.call("move_folder", **across)
        await _card(client, start)
        await _press(client, preview_code(start))
        await client.call(
            "move_folder", **across, confirm=True, preview_code=preview_code(start)
        )
        stop = await client.call("move_folder", **across, cancel=True)
        cards.append((await _card(client, stop))["preview"])

    for card in cards:
        assert "\ufffdNothing is moved" in card
        assert not any(line.startswith("Nothing is moved") for line in card.splitlines())


async def test_the_go_ahead_line_reads_as_a_sentence_for_one_file_or_several(library, tmp_path):
    kick, deep = library / "kick 01.wav", library / "Deep"

    async def ending(client, tool, **arguments):
        preview = await client.call(tool, **arguments)
        (last,) = [line for line in preview.splitlines() if "ACTION REQUIRED" in line]
        return last.split("this preview_code to ")[1]

    async with app(libraries={"Mine": library}) as client:
        rename = {"tool": "rename_with_metadata", "prefix": "A"}
        assert await ending(client, **rename, filepaths=[str(kick)]) == "rename this file."
        assert await ending(client, **rename, filepaths=_paths(library)) == "rename these 2 files."

        def moved(*pairs):
            _rename_log.begin_change(_rename_log.FILE_MOVE, list(pairs))

        moved((tmp_path / "a.wav", kick))
        assert await ending(client, "undo_change") == "put this file back."
        moved((tmp_path / "b.wav", deep / "sub.wav"), (tmp_path / "c.wav", deep / "kick deep.wav"))
        assert await ending(client, "undo_change") == "put these 2 files back."
        moved((tmp_path / "d.wav", tmp_path / "gone.wav"))
        assert await ending(client, "undo_change") == "remove these from the history."
