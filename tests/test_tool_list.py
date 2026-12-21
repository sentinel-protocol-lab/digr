"""The tools the server offers, and the list in manifest.json that app
stores and installers read, must agree."""

import json
from pathlib import Path

import pytest

from digr.server import create_server

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "manifest.json"


@pytest.mark.asyncio
async def test_tool_count_is_19_and_manifest_json_matches_the_server():
    served = {tool.name for tool in await create_server().list_tools()}
    listed = [tool["name"] for tool in json.loads(MANIFEST.read_text())["tools"]]

    assert len(served) == 19
    assert len(listed) == len(set(listed))
    assert set(listed) == served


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
