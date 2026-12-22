"""The tools the server offers, and the lists of them in manifest.json and the
README that app stores and people read, must agree."""

import json
import re
from pathlib import Path

import pytest

from digr.server import create_server

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "manifest.json"
README = ROOT / "README.md"


@pytest.mark.asyncio
async def test_tool_count_is_19_and_manifest_json_matches_the_server():
    served = {tool.name for tool in await create_server().list_tools()}
    listed = [tool["name"] for tool in json.loads(MANIFEST.read_text())["tools"]]

    assert len(served) == 19
    assert len(listed) == len(set(listed))
    assert set(listed) == served


@pytest.mark.asyncio
async def test_the_readmes_table_lists_the_tools_the_server_offers():
    """People and directories read it, and nothing else notices an old name in it."""
    served = {tool.name for tool in await create_server().list_tools()}
    listed = re.findall(r"^\| `(\w+)` \|", README.read_text(encoding="utf-8"), re.MULTILINE)

    # confirm_change is for the card's own buttons, so nobody asks for it by name.
    assert sorted(listed) == sorted(served - {"confirm_change"})


@pytest.mark.asyncio
async def test_every_tool_that_needs_a_yes_leaves_how_to_the_preview():
    """In an app that shows cards, a yes in the chat isn't one."""
    needs_a_yes = [
        tool for tool in await create_server().list_tools()
        if {"confirm", "preview_code"} <= set(tool.input_schema["properties"])
    ]

    assert len(needs_a_yes) == 7
    for tool in needs_a_yes:
        assert "the way the preview asks" in " ".join(tool.description.split()), tool.name


@pytest.mark.asyncio
async def test_move_folder_offers_the_preview_code():
    tools = {tool.name: tool for tool in await create_server().list_tools()}

    assert "preview_code" in tools["move_folder"].input_schema["properties"]
    assert "preview_code" in tools["move_folder"].description
    assert "job_code" in tools["undo_change"].input_schema["properties"]
