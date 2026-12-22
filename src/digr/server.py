"""MCP server definition with all tool registrations."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
from mcp.server.mcpserver import MCPServer

from .config import Config
from .tools._shared import set_libraries, warm_audio_stack
from .tools.analyze import analyze_sample, read_midi
from .tools.browse import (
    add_library,
    count_samples_in_folder,
    list_all_samples_in_folder,
    list_folders,
    list_libraries,
    remove_library,
)
from .tools.confirm_card import confirm_card
from .tools.folders import move_folder
from .tools.organize import (
    collect_samples,
    collect_search_results,
    copy_samples,
    rename_with_metadata,
    sort_samples,
)
from .tools.search import search_samples, search_samples_by_bpm
from .tools.undo import undo_change

# How long the warm-up task waits before it starts the heavy import, so the
# transport gets a clear head start on answering the client's `initialize`
# handshake first. See _audio_warmup_lifespan for the full reasoning.
_HANDSHAKE_HEAD_START_SECONDS = 0.5


@asynccontextmanager
async def _audio_warmup_lifespan(_app: MCPServer) -> AsyncIterator[dict]:
    """Warm the audio stack AFTER the transport starts, not before it.

    Entering this context manager must NOT wait for the import: it schedules
    the warm-up as a task in its own task group and yields immediately, so
    the caller (the MCP server's request loop) starts reading stdio and can
    answer `initialize` right away. If we blocked here instead, a slow cold
    import would delay `initialize` itself -- and a real customer hit
    exactly that: on a from-scratch venv on old/slow hardware the import ran
    past Claude Desktop's own connect-handshake timeout (~60s) and Claude
    gave up before the server ever answered, showing "could not attach to
    MCP server" with no obvious recovery step.

    The warm-up still runs on the MAIN thread (no daemon thread, no GIL
    contention with the idle event loop -- that was the earlier, separately
    diagnosed and fixed bug: a background thread starves for the GIL while
    the loop is parked and can stall for minutes). It's the same single
    event-loop thread that answers `initialize`; the short head-start sleep
    just gives the request loop a turn to run first. Once the import starts
    it does monopolize that thread until it finishes (it has no internal
    await points), so any request arriving mid-import queues briefly --
    `initialize` is what has a tight client-side timeout, so getting that
    one out first is what matters. Audio tool calls that land before the
    import is done still hit the existing audio_warming_message() gate.
    """
    async with anyio.create_task_group() as tg:
        tg.start_soon(_warm_up_after_handshake)
        yield {}


async def _warm_up_after_handshake() -> None:
    await anyio.sleep(_HANDSHAKE_HEAD_START_SECONDS)
    warm_audio_stack()


def create_server(config: Config | None = None) -> MCPServer:
    """Create and configure the MCP server with all tools.

    Args:
        config: Server configuration with library paths. If None, uses empty config.
    """
    if config is None:
        config = Config()

    # Set libraries for all tools to use
    set_libraries(config.libraries)

    mcp = MCPServer(
        "digr",
        lifespan=_audio_warmup_lifespan,
        extensions=[confirm_card()],
        instructions=(
            "MCP server for searching, analyzing, and organizing audio sample libraries.\n\n"
            "SETUP:\n"
            "- If no libraries are configured, use add_library to add one first\n"
            "- The user can say a folder name and path, and you call add_library\n\n"
            "TOOL SEQUENCING:\n"
            "- Start with search_samples to find samples by keyword\n"
            "- Use collect_search_results AFTER search_samples, search_samples_by_bpm or "
            "list_all_samples_in_folder. Pass the result numbers and the search code "
            "printed under the SAME list, so the copy uses that list and not another chat's\n"
            "- Results are grouped by folder. Each folder is printed once, with its full "
            "path, and a file's full path is the folder line above it plus its name\n"
            "- Use analyze_sample to estimate the BPM and key of a specific file path\n"
            "- All organize tools (collect_samples, copy_samples, sort_samples, "
            "rename_with_metadata, move_folder, undo_change) use two-phase confirm: first "
            "call previews, second call with confirm=true executes\n"
            "- Every move and rename is recorded. undo_change lists the recent ones, newest "
            "first, and puts back the one picked. Copies are not recorded\n"
            "- move_folder moves or renames a whole folder. To another drive it goes in "
            "steps: each reply says how far it got and prints a job_code; when the user "
            "says carry on, call again with that job_code and confirm=true\n"
            "- Moving, renaming and undoing change the user's own files. Show the user the preview, "
            "ask for their go-ahead, and only then call again with confirm=true and the "
            "preview_code it printed. Prefer copying unless the user asked to move\n"
            "- When a preview says to call show_confirmation_card, do that instead of asking: "
            "the user answers with the card's buttons, and a yes in the chat does not count. "
            "Once they say they pressed it, call again with confirm=true and the same "
            "preview_code. If they pressed Cancel, leave it alone\n"
            "- Use read_midi with track_index=-1 to list MIDI tracks before reading notes\n\n"
            "FILEPATHS: Pass as JSON array of strings for reliability.\n\n"
            "KEYWORDS: Use simple terms (e.g., 'kick', 'snare 909'). "
            "Multiple words are AND-matched against the full file path."
        ),
    )

    # --- Search tools ---
    mcp.tool()(search_samples)
    mcp.tool()(search_samples_by_bpm)

    # --- Browse tools ---
    mcp.tool()(list_libraries)
    mcp.tool()(add_library)
    mcp.tool()(remove_library)
    mcp.tool()(list_folders)
    mcp.tool()(count_samples_in_folder)
    mcp.tool()(list_all_samples_in_folder)

    mcp.tool()(undo_change)

    # --- Analyze tools ---
    mcp.tool()(analyze_sample)
    mcp.tool()(read_midi)

    # --- Organize tools ---
    mcp.tool()(collect_samples)
    mcp.tool()(copy_samples)
    mcp.tool()(collect_search_results)
    mcp.tool()(rename_with_metadata)
    mcp.tool()(sort_samples)
    mcp.tool()(move_folder)

    return mcp
