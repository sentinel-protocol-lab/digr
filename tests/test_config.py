"""Tests for configuration system."""

import json
from pathlib import Path

import pytest

from digr.config import Config, load_config
from digr.tools._shared import (
    add_library_entry,
    remove_library_entry,
    set_libraries,
)


def test_config_from_yaml_file(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        'libraries:\n'
        '  "Test Lib": "/tmp/test-samples"\n'
    )
    config = load_config(config_path=str(config_file))
    assert "Test Lib" in config.libraries
    assert config.libraries["Test Lib"] == Path("/tmp/test-samples")


def test_config_from_json_file(tmp_path):
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({
        "libraries": {
            "JSON Lib": "/tmp/json-samples"
        }
    }))
    config = load_config(config_path=str(config_file))
    assert "JSON Lib" in config.libraries


def test_config_env_var_override(tmp_path, monkeypatch):
    monkeypatch.setenv("DIGR_LIBRARIES", '{"Env Lib": "/tmp/env-samples"}')
    # Use a non-existent config file path to skip file loading
    config = load_config(config_path=str(tmp_path / "nonexistent.yaml"))
    assert "Env Lib" in config.libraries


def test_config_individual_env_vars(tmp_path, monkeypatch):
    monkeypatch.setenv("DIGR_LIBRARY_1", "/tmp/lib1")
    monkeypatch.setenv("DIGR_LIBRARY_1_NAME", "First Library")
    config = load_config(config_path=str(tmp_path / "nonexistent.yaml"))
    assert "First Library" in config.libraries
    assert config.libraries["First Library"] == Path("/tmp/lib1")


def test_config_cli_override(tmp_path):
    config = load_config(
        config_path=str(tmp_path / "nonexistent.yaml"),
        cli_libraries=["CLI Lib=/tmp/cli-samples"],
    )
    assert "CLI Lib" in config.libraries
    assert config.libraries["CLI Lib"] == Path("/tmp/cli-samples")


def test_cli_overrides_env(tmp_path, monkeypatch):
    """CLI should win over env vars for the same library name."""
    monkeypatch.setenv("DIGR_LIBRARIES", '{"Shared": "/env/path"}')
    config = load_config(
        config_path=str(tmp_path / "nonexistent.yaml"),
        cli_libraries=["Shared=/cli/path"],
    )
    assert config.libraries["Shared"] == Path("/cli/path")


def test_corrupt_yaml_config_does_not_crash(tmp_path, capsys):
    """A hand-edited, invalid config file must never stop the server starting.

    Regression: this used to raise straight out of load_config, which killed
    the MCP server at startup with a raw traceback in the client's log.
    """
    config_file = tmp_path / "config.yaml"
    config_file.write_text("libraries: [unclosed", encoding="utf-8")

    config = load_config(config_path=str(config_file))

    assert isinstance(config, Config)
    assert isinstance(config.libraries, dict)
    # The failure is reported on stderr (stdout carries the MCP protocol).
    assert "could not read config file" in capsys.readouterr().err


def _start_server_with_auto_detected(monkeypatch, detected):
    """Simulate a server start where auto-detect finds `detected`."""
    monkeypatch.setattr("digr.config.auto_detect_libraries", lambda: dict(detected))
    set_libraries(load_config().libraries)


def test_removed_auto_detected_library_stays_removed_after_restart(tmp_path, monkeypatch):
    auto_dir = tmp_path / "Samples"
    auto_dir.mkdir()
    _start_server_with_auto_detected(monkeypatch, {"Drive/Samples": auto_dir})

    assert remove_library_entry("Drive/Samples")

    assert "Drive/Samples" not in load_config().libraries


def test_readded_library_survives_restart_after_removal(tmp_path, monkeypatch):
    auto_dir = tmp_path / "Samples"
    auto_dir.mkdir()
    _start_server_with_auto_detected(monkeypatch, {"Drive/Samples": auto_dir})
    remove_library_entry("Drive/Samples")

    add_library_entry("Drive/Samples", auto_dir)

    assert load_config().libraries.get("Drive/Samples") == auto_dir


def test_removal_does_not_hide_other_auto_detected_libraries(tmp_path, monkeypatch):
    kept, removed = tmp_path / "Kept", tmp_path / "Removed"
    kept.mkdir()
    removed.mkdir()
    _start_server_with_auto_detected(monkeypatch, {"Kept": kept, "Removed": removed})

    remove_library_entry("Removed")

    assert load_config().libraries == {"Kept": kept}


@pytest.mark.parametrize("asked", ["1", "true", "YES", "on", " 1 "])
def test_no_auto_detect_never_looks_for_libraries(asked, tmp_path, monkeypatch):
    def looked():
        pytest.fail("Digr looked for libraries by itself")

    monkeypatch.setattr("digr.config.auto_detect_libraries", looked)
    monkeypatch.setenv("DIGR_NO_AUTO_DETECT", asked)
    monkeypatch.setenv("DIGR_LIBRARIES", '{"From env": "/tmp/env"}')
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({"libraries": {"From file": "/tmp/file"}}))

    config = load_config(str(config_file), cli_libraries=["From cli=/tmp/cli"])

    assert set(config.libraries) == {"From file", "From env", "From cli"}


@pytest.mark.parametrize("asked", [None, "", "0", "false", "No", "off"])
def test_libraries_are_still_found_without_the_switch(asked, tmp_path, monkeypatch):
    if asked is None:
        monkeypatch.delenv("DIGR_NO_AUTO_DETECT", raising=False)
    else:
        monkeypatch.setenv("DIGR_NO_AUTO_DETECT", asked)
    monkeypatch.setattr("digr.config.auto_detect_libraries", lambda: {"Found": tmp_path})

    assert load_config(str(tmp_path / "none.yaml")).libraries == {"Found": tmp_path}
