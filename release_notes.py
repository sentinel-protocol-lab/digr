#!/usr/bin/env python3
"""Print one version's entry from CHANGELOG.md, for "What's new" on its release page.

Usage:
    python release_notes.py 1.4.0

Fails when the entry is missing or empty, which stops the release build.
"""

import sys
from pathlib import Path

CHANGELOG = Path(__file__).parent / "CHANGELOG.md"


def whats_new(version: str, changelog: str) -> str:
    """The text under ``## [version]``, up to the next version's heading."""
    entry = []
    inside = False
    for line in changelog.splitlines():
        if line.startswith("## "):
            inside = line.startswith(f"## [{version}]")
        elif inside:
            entry.append(line)
    # Headings with nothing under them say nothing.
    if not any(line.strip() and not line.startswith("#") for line in entry):
        raise ValueError(f"CHANGELOG.md has no entry for version {version}")
    return "\n".join(entry).strip()


def main(arguments: list[str]) -> int:
    if len(arguments) != 1:
        print("Usage: python release_notes.py VERSION", file=sys.stderr)
        return 2
    try:
        print(whats_new(arguments[0], CHANGELOG.read_text(encoding="utf-8")))
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
