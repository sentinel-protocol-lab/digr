"""What a release needs: one version number everywhere, and what's new in it."""

import json
import tomllib
from pathlib import Path

import pytest

import release_notes
from digr import __version__

ROOT = Path(__file__).resolve().parents[1]

CHANGELOG = """# Changelog

## [1.10.0] - 2027-02-01

### Added
- Ten.

## [1.1.0] - 2027-01-01

### Added
- One.

### Fixed
- A thing – with a dash.

## [1.0.1] - 2026-12-01

### Fixed

## [1.0.0] - 2026-11-01
"""


def _read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_the_version_is_the_same_everywhere_and_in_the_changelog():
    """A forgotten one would tell every user who has updated to update again."""
    (locked,) = [p for p in tomllib.loads(_read("uv.lock"))["package"] if p["name"] == "digr"]

    assert {
        "pyproject.toml": tomllib.loads(_read("pyproject.toml"))["project"]["version"],
        "manifest.json": json.loads(_read("manifest.json"))["version"],
        "uv.lock": locked["version"],
    } == dict.fromkeys(("pyproject.toml", "manifest.json", "uv.lock"), __version__)
    assert release_notes.whats_new(__version__, _read("CHANGELOG.md"))


def test_only_the_entry_asked_for_is_given():
    assert release_notes.whats_new("1.1.0", CHANGELOG) == (
        "### Added\n- One.\n\n### Fixed\n- A thing – with a dash."
    )
    assert release_notes.whats_new("1.10.0", CHANGELOG) == "### Added\n- Ten."


@pytest.mark.parametrize("version", ["9.9.9", "1.1", "", "1.0.1", "1.0.0"],
                         ids=["missing", "half", "no version", "only headings", "empty"])
def test_a_missing_or_empty_entry_stops_the_build(version, monkeypatch, tmp_path, capsys):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")
    monkeypatch.setattr(release_notes, "CHANGELOG", changelog)

    assert release_notes.main([version]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert "no entry" in printed.err

    assert release_notes.main(["1.1.0"]) == 0
    assert capsys.readouterr().out.startswith("### Added\n- One.")
