"""The confirmation card: what it shows, who can answer it, and what an answer does.

Every test goes through the server, as an app does: the card's text is kept
from what a preview printed there.
"""

import json
import subprocess
import sys
from contextlib import asynccontextmanager

import pytest
from mcp.client import Client, advertise
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID

from digr.config import Config
from digr.server import create_server
from digr.tools import _rename_log, _shared
from digr.tools.confirm_card import CARD, PAGE
from tests.conftest import preview_code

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
    return sorted(str(p) for p in folder.iterdir())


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
        _rename_log.begin_change("file move", [(tmp_path / "old" / "kick 01.wav", kicks / "kick 01.wav")])
        await button("undo", "undo_change")
        _rename_log.begin_change("file move", [(tmp_path / "a.wav", tmp_path / "gone.wav")])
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

    assert (too_early, first, again) == ("unusable", "approved", "unusable")
    assert "already approved" in shown_again["error"]
    assert _paths(kicks) == before
    assert not (tmp_path / "To").exists()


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
    assert _press_in_another_digr("abcde", approved) == "True"
    assert _press_in_another_digr("abcde", approved) == "False"

    expected = _rename_log.APPROVED if approved else _rename_log.CANCELLED
    assert _rename_log.take_answer("abcde", "another preview") == ""
    assert _rename_log.take_answer("abcde", "this") == expected
    # A yes is used up. A no stays a no.
    assert _rename_log.take_answer("abcde", "this") == ("" if approved else expected)


def test_a_yes_left_by_an_older_preview_is_wiped_by_a_new_card():
    _rename_log.wait_for_answer("abcde", "older")
    _rename_log.answer_card("abcde", True)

    assert _rename_log.wait_for_answer("abcde", "newer") == _rename_log.WAITING
    assert _rename_log.take_answer("abcde", "newer") == _rename_log.WAITING


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"abcde": "approved"}'])
def test_a_damaged_answers_file_holds_no_yes(content):
    _rename_log.card_answers_path().write_text(content)

    assert _rename_log.take_answer("abcde", "this") == ""
    assert _rename_log.answer_card("abcde", True) is False
    assert _rename_log.wait_for_answer("abcde", "this") == _rename_log.WAITING
    assert _rename_log.answer_card("abcde", True) is True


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
