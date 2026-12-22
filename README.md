# Digr
**Digr searches your sample library in plain words, right inside Claude Desktop. Free. Runs locally.**

Digr doesn't generate or change audio. It finds the samples you already own, all you do is ask Claude.

Digr is a free extension for Claude Desktop (technically an MCP server). It looks through the names of every file and folder in your library and brings back what matches. Digr runs locally. It never uploads your sounds and doesn't train any AI.

> "Use Digr to find some vocal chops."
>
> "Use Digr to find a trap snare."
>
> "Use Digr to find everything in E minor."
>
> "Now use Digr to copy those into a new folder called E minor sketch, and put the folder in my Music folder. Show me a preview first."

Works with WAV, AIFF, MP3, FLAC and OGG files, plus MIDI (not M4A or AAC).

**Free forever:** we'll never charge for Digr. Every tool is included, with no account and no licence key. Digr needs Claude Desktop, and Claude's free plan works.

Works with Claude Desktop, on Mac and Windows. Also tested with Claude Code. Any DAW or no DAW at all.

## Why Digr

You know the sound you want, and it's somewhere in your folders.

Start with "Use Digr to…" and say the rest in your own words. Claude runs the searches, and Digr reads your file and folder names, including the shorthand packs use, like SD for snare and HH for hi-hat, and brings back what matches, with where each file sits. Ask for a tempo range and Digr uses the tempo in the name, or estimates it from the audio where the name doesn't say. Digr reads MIDI files too: tempo, time signature and notes, bar by bar.

Then the jobs after the search. Digr can copy what it found into a new folder, sort a folder into Kicks, Snares, Bass and the rest by name, rename files with a prefix, move whole folders, undo recent moves and renames, or count what's in a folder. Copying is the default, so your originals stay where they are. Moving and renaming always come with a preview for you to approve first. For a copy, ask to see the preview.

Claude can't hear. It reads the names, and Digr's estimates where you ask for them, then tells you what it found and what it isn't sure of. Digr has no player: you listen in your DAW or file browser, and choose. Everything that makes the track sound right happens after that: chopping, layering, arranging, mixing, mastering. That's your ears and your experience.

Digr reads names, so the clearer your file names, the more it finds. Digr works alongside any DAW, or none.

## Model Recommendations

Results vary with the Claude model you use:

- **Claude Opus / Sonnet** — Recommended. Handles multi-step workflows
  (search → collect, preview → confirm) reliably with minimal guidance.
- **Claude Haiku** — Functional, but may skip steps. If it does, try
  breaking your request into smaller, single-step prompts.

## Install

### Claude Desktop

1. Download the latest `.mcpb` file from [Releases](https://github.com/sentinel-protocol-lab/digr/releases).
2. In Claude Desktop, go to **Settings** → **Desktop app** and select **Manage** next to **Extensions**. If your Settings menu has an **Extensions** row, select that instead.
3. Drag the `.mcpb` file onto that page, select **Install**, then confirm.

The first time Claude uses each part of Digr, it asks your permission. Choose **Always allow** and it stops asking.

### Updating

Updates aren't automatic. When a new version comes out, download it from the [releases page](https://github.com/sentinel-protocol-lab/digr/releases/latest) and install it the same way you did the first time. Your library folders and settings are kept, because they're stored separately from Digr itself. If you used a one-click installer before, first follow the steps in the [changelog](CHANGELOG.md#if-you-used-a-one-click-installer).

At most once a day, while you're using it, Digr asks GitHub if there's a newer version, and Claude tells you if there is. Nothing about your samples, folders or searches is sent. GitHub sees your internet address, as with any website you visit.

To switch the check off in Claude Desktop, open the **Extensions** page (see Install), choose **Digr**, and turn off "Check for new versions". If you installed Digr another way, set `DIGR_UPDATE_CHECK=0` in its environment settings. Each installed copy has its own switch.

To get a notification from GitHub when a new version of Digr comes out, choose Watch → Custom → Releases at the top of the repo page. You can also hear about updates by email (below).

## Setup

**Most people don't need to set anything up.** When Digr starts, it
automatically finds common sample locations:

- **Mac:** Ableton Live 12's own library (Suite and Standard), your Ableton User Library if it's in its usual place, your Splice downloads, LANDR samples, and folders named "Samples", "Audio Samples" or "Sample Library" at the top of an external drive
- **Windows:** Ableton Live 12's own library (Suite and Standard), your Ableton User Library if it's in its usual place, your Splice downloads, and folders named "Samples", "Audio Samples" or "Sample Library" at the top of drives D to H

On a different DAW, or keep your samples elsewhere? Just add the folder (below) —
Digr works with any sample collection, whatever made it.

### Adding your own folders

To add a folder Digr didn't find, copy its location from Finder (Mac) or File
Explorer (Windows), paste it into the chat, and ask Claude to add it:

> "Use Digr to add my samples folder at /Users/me/Music/Samples"

Digr saves it, and it's available in every session from then on — no files to
edit. Remove one the same way, using the library's name exactly as Digr lists it:
"Use Digr to remove the Packs library."

If you run Digr outside Claude Desktop, `DIGR_NO_AUTO_DETECT=1` in its environment settings stops it looking for folders by itself.

## Tools

| Tool | Description |
|------|-------------|
| `search_samples` | Search for audio samples and MIDI files across all libraries |
| `list_libraries` | Show configured library locations and status |
| `list_folders` | List top-level folders across all libraries |
| `count_samples_in_folder` | Count samples in a specific folder |
| `list_all_samples_in_folder` | List the samples in a folder, sorted, with the total |
| `collect_samples` | Copy/move samples by keyword |
| `copy_samples` | Copy/move specific files by path |
| `collect_search_results` | Copy/move by result number, with the search code printed under the list |
| `add_library` | Add a sample library path at runtime |
| `remove_library` | Remove a sample library by name |
| `undo_change` | Undo a recent move or rename, picked from a list of recent changes |
| `move_folder` | Move or rename a whole folder, to another drive in steps |
| `show_confirmation_card` | Show a move, rename or undo with buttons to approve or cancel it, in apps that support this |
| `analyze_sample` | Estimate tempo and musical key from the audio |
| `search_samples_by_bpm` | Search by tempo, estimating each result's tempo from the audio where the name doesn't give it |
| `read_midi` | Read MIDI file notes in bar\|beat format |
| `rename_with_metadata` | Rename files: add a prefix, and tempo or key if asked |
| `sort_samples` | Sort files by name into folders (Kicks, Snares, Claps, HiHats, Percussion, Bass, FX, Loops, Other), 100 a run unless you ask for more |

The `.mcpb` includes everything. If you run Digr from the source code, tempo and key need the extra parts: `pip install ".[audio]"`.

Nothing is moved or renamed without a preview first, and you approve it: in Claude Desktop, with a button in the chat. Copying leaves your originals alone, so Claude may copy straight away; say "show me the preview first" to see it. Digr remembers your last 50 moves and renames, and `undo_change` can put one back unless a newer change touched the same files. Copies aren't recorded.

Search results and folder listings are grouped by folder: each folder is
printed once with its full path, and a file's full path is the folder line
above it plus its name. The header usually gives the total ("showing 100 of 422"),
or "at least" when a search runs out of time. To copy by number, Claude also uses
the search code printed under that list.

### Notes

- **Digr loads its audio engine in the background when it starts.** This
  usually takes a few seconds. The very first start can take several minutes,
  because Claude Desktop downloads what Digr needs and your computer checks the
  new files. On an older
  machine, or one busy with something heavy (an OS update installing, say), a
  load can occasionally take a few minutes, and requests sent during it may
  wait or time out. If that happens, wait a minute or two and ask again —
  don't restart Claude or Digr, as a restart begins the load over. Once
  loaded, everything is fast for the rest of the session.

## Privacy

Digr runs locally. It never uploads your sounds and doesn't train any AI. Digr reads the files on your own drive and returns text to Claude. The only thing Digr looks up online is whether there's a newer version of Digr, at most once a day, and you can switch that off. The words you type, and the file names Digr finds, pass through your Claude chat like any other message; the sounds themselves never do. Installing Digr downloads `uv`, the software it runs on, and Python if it's missing.

Full privacy policy: [sentinelprotocol.co.uk/privacy-policy](https://sentinelprotocol.co.uk/privacy-policy)

## Questions

Answers to common questions about searching, privacy, installing and updating: [sentinelprotocol.co.uk/faq](https://sentinelprotocol.co.uk/faq)

## Hear about updates and new tools

Digr doesn't update itself automatically. To find out when there's an update or security fix, subscribe to our email list and we'll let you know. You'll also be first to hear about the new tools coming from the team behind Digr. That's all we'll send; no noise.

[Sentinel Protocol / Digr](https://sentinelprotocol.co.uk/digr/#subscribe)

## Listed on

[![sentinel-protocol-lab/digr MCP server](https://glama.ai/mcp/servers/sentinel-protocol-lab/digr/badges/score.svg)](https://glama.ai/mcp/servers/sentinel-protocol-lab/digr)

## Licence

Business Source License 1.1 — see the [full terms](LICENSE) for details.

Free for production use. You may not use this software to offer a competing commercial sample library management product or service. Converts to Apache 2.0 on 2029-03-19.
