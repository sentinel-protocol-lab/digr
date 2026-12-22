# Changelog

All notable changes to Digr are documented here.

## [1.4.0] - 2026-12-22

### Added
- Move or rename a whole folder, to another drive too. A long move goes in steps, and you can carry on or cancel.
- Undo for moves as well as renames: ask Digr for your recent changes and pick one. This replaces `undo_rename`.
- In Claude Desktop, moves, renames and undos wait for you to press a button in the chat.
- Digr tells you when there's a newer version. At most once a day it asks GitHub for the latest version number; nothing about your samples is sent. You can switch it off in Digr's settings.
- Give a file a new name while copying or moving it, or leave files out.
- If you run Digr outside Claude Desktop, `DIGR_NO_AUTO_DETECT=1` in its environment settings stops it looking for sample folders by itself.

### Changed
- Results are grouped by folder, and the header usually gives the real total. A script that reads the old `Path:` lines needs updating.
- Copying by number uses the code printed under that list, so two chats can't mix up their results.
- Moving and renaming need the preview's code, so only what you saw gets changed. An app that says it can show Digr's button but doesn't can't move, rename or undo.
- A destination must be a full folder path, or start with `~`.
- When a name is taken, the new file is named after the folder it came from, such as `kick (909 Kit).wav`. A file that's already there is left alone.
- A silent or nearly silent file gets no key, and no "0.0" tempo. When analysing or renaming, a tempo written with "BPM" in a file's name counts from 30 to 300.

### Fixed
- Renaming skips a file when its new name is already taken, and tells you.
- Key estimates for low bass notes are more accurate.
- Renaming no longer adds a tempo twice when there's a dot before it in the name.

### Removed
- The one-click installers. Install the `.mcpb` instead; if you used one, first follow the steps under "If you used a one-click installer" below. The Docker files have gone too.
- The "Sample Library Paths" box in Claude Desktop, which did nothing. Ask Claude to add a folder instead.
- Linux, from the systems listed for Claude Desktop, because Digr hasn't been tried in Claude Desktop on Linux.

### Security
- Updated two packages Digr uses (`pyjwt` and `opentelemetry-api`).

### If you used a one-click installer
Digr 1.3.1 and earlier also came with installers (`install.bat` and `install-mac.command`). They're gone. If you used one, take that Digr out before you install the `.mcpb`, or you'll have two.

1. Quit Claude Desktop completely. Mac: click Claude Desktop, then press Cmd+Q. Windows: right-click its icon near the clock, then Quit.
2. Open the folder with Claude Desktop's settings. It's normally hidden, so:
   - **Mac:** in Finder, choose **Go** → **Go to Folder** and paste `~/Library/Application Support/Claude/`.
   - **Windows:** paste `%APPDATA%\Claude\` into File Explorer's address bar. If there's no such folder, or its file has no `"digr"` in it, open `%LOCALAPPDATA%\Packages\`, then the folder whose name starts with `Claude_`, then `LocalCache\Roaming\Claude\`.
3. Make a copy of `claude_desktop_config.json`, then open the original in TextEdit or Notepad. Under `"mcpServers"`, delete the whole `"digr": { … }` part, with the comma after it, and nothing else. If it was the last one in the list, it has no comma after it: delete the comma before it instead. If it's the only one, there's no comma to delete.
4. Save, open Claude Desktop, and install the `.mcpb`.

Your library folders are kept: they're stored somewhere else.

## [1.3.1] - 2026-09-28

### Fixed
- A library you removed with `remove_library` could come back on its own next time Digr started, if its folder was still auto-detected (an Ableton library, Splice, a drive's `Samples` folder). Removed libraries now stay removed.
- `read_midi` showed "Tempo: 120.0 BPM" and "Time Signature: 4/4" for files that don't actually store a tempo or time signature, indistinguishable from a real reading. Both are now labelled "not set in file" when the file itself carries no value.

### Removed
- The `digr --update` command. To update Digr, download the latest release from GitHub and reinstall.

### Security
- Updated a dependency (`anyio`) to close two upstream security advisories.

## [1.3.0] - 2026-09-25

### Changed
- Digr is now completely free. BPM and key detection, MIDI reading, auto-sort and rename-with-metadata no longer need a licence key.

### Removed
- The `activate_license` tool. There is nothing to activate any more, so the tool count is now 16. A licence key file left on disk from an earlier version is simply ignored.

## [1.2.0] - 2026-09-17

### Added
- Natural-language search: understands plurals, common abbreviations (hi-hat/hh, perc/percussion), and shows near-miss results labelled with the word they were missing, instead of just "no results."
- `search_samples_by_bpm` can now filter by a BPM range, and finds in-range samples even when they carry no BPM label.
- Every `rename_with_metadata` batch can now be undone with `undo_rename`.
- `analyze_sample` now reports native sample rate and duration.

### Fixed
- Your filename's BPM and key labels are now trusted over automatic detection, instead of being contradicted or silently overwritten.
- Search now ranks results across your whole library, not just the first batch of files it finds.
- An Ableton Pack's own internal preview clips no longer surface in search results as if they were real samples.
- Fixed a crash analyzing very short audio files.
- Ableton's compressed AIFF format now reports a clear message instead of a raw decode error.
- Improved tempo-detection accuracy for octave-related misreads.

### Changed
- Upgraded the underlying MCP SDK to the current major version (mcp 2.x).
