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
    monkeypatch.setattr(release_notes, "VERSION_FILES", ())

    assert release_notes.main([version]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert "no entry" in printed.err

    assert release_notes.main(["1.1.0"]) == 0
    assert capsys.readouterr().out.startswith("### Added\n- One.")


@pytest.mark.parametrize("forgotten", ["pyproject.toml", "__init__.py", None])
def test_a_tag_that_is_not_the_version_in_the_code_stops_the_build(
    forgotten, monkeypatch, tmp_path, capsys
):
    files = []
    for real in release_notes.VERSION_FILES:
        text = real.read_text(encoding="utf-8")
        wanted = "1.0.0" if real.name == forgotten else "1.1.0"
        assert text.count(f'"{__version__}"') == 1
        copy = tmp_path / real.name
        copy.write_text(text.replace(f'"{__version__}"', f'"{wanted}"'), encoding="utf-8")
        files.append(copy)
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")
    monkeypatch.setattr(release_notes, "CHANGELOG", changelog)
    monkeypatch.setattr(release_notes, "VERSION_FILES", tuple(files))

    stopped = release_notes.main(["1.1.0"])
    printed = capsys.readouterr()

    if forgotten:
        assert stopped == 1
        assert printed.out == ""
        assert f"the release is 1.1.0, but {forgotten} says 1.0.0" in printed.err
    else:
        assert stopped == 0


def test_a_code_file_without_a_version_stops_the_build(monkeypatch, tmp_path):
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(release_notes, "VERSION_FILES", (tmp_path / "__init__.py",))

    with pytest.raises(ValueError, match="__init__.py says nothing"):
        release_notes.check_version("1.1.0")


def test_the_version_in_the_code_today_passes():
    release_notes.check_version(__version__)
