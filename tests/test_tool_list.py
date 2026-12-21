"""The tools the server offers, and the list in manifest.json that app
stores and installers read, must agree."""

import json
import re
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
async def test_the_windows_installer_gives_the_right_number_of_tools():
    said = re.findall(r"(\d+) tools available", (ROOT / "install.ps1").read_text(encoding="utf-8"))

    assert said == [str(len(await create_server().list_tools()))]


@pytest.mark.asyncio
async def test_move_folder_offers_the_preview_code():
    tools = {tool.name: tool for tool in await create_server().list_tools()}

    assert "preview_code" in tools["move_folder"].input_schema["properties"]
    assert "preview_code" in tools["move_folder"].description
    assert "job_code" in tools["undo_change"].input_schema["properties"]
