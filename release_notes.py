#!/usr/bin/env python3
"""Print one version's entry from CHANGELOG.md, for "What's new" on its release page.

Usage:
    python release_notes.py 1.4.0

Fails, which stops the release build, when the entry is missing or empty, or
when the code says it is another version. A Digr that thinks it is older than
its release would tell its users every week to update to what they have.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent
CHANGELOG = ROOT / "CHANGELOG.md"
# The first names the .mcpb file; the second is what the update notice goes by.
VERSION_FILES = (ROOT / "pyproject.toml", ROOT / "src" / "digr" / "__init__.py")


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


def check_version(version: str) -> None:
    """Raise ValueError unless the code says it is this version."""
    for path in VERSION_FILES:
        text = path.read_text(encoding="utf-8")
        found = re.search(r'^(?:__version__|version)\s*=\s*"([^"]+)"', text, re.MULTILINE)
        inside = found.group(1) if found else "nothing"
        if inside != version:
            raise ValueError(f"the release is {version}, but {path.name} says {inside}")


def main(arguments: list[str]) -> int:
    if len(arguments) != 1:
        print("Usage: python release_notes.py VERSION", file=sys.stderr)
        return 2
    try:
        entry = whats_new(arguments[0], CHANGELOG.read_text(encoding="utf-8"))
        check_version(arguments[0])
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(entry)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
