"""Layered configuration system.

Priority (highest wins): CLI args > env vars > config file > auto-detection
"""

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .platform_detect import auto_detect_libraries, default_config_path


@dataclass
class Config:
    """Server configuration."""

    libraries: dict[str, Path] = field(default_factory=dict)


def load_config(
    config_path: str | None = None,
    cli_libraries: list[str] | None = None,
) -> Config:
    """Load config with layered overrides.

    Priority: auto-detect -> config file -> env vars -> CLI args (highest)
    """
    config = Config()

    file_path = Path(config_path) if config_path else default_config_path()
    file_libs: dict[str, Path] = {}
    excluded: set[str] = set()
    if file_path.exists():
        file_libs, excluded = _load_config_file(file_path)

    # 1. Auto-detect common locations for this OS, minus any the user removed.
    # The exclusion applies here only, so a path re-added by hand (step 2) wins.
    if not _auto_detect_is_off():
        config.libraries = {
            name: path
            for name, path in auto_detect_libraries().items()
            if str(path) not in excluded
        }

    # 2. Merge config file (if exists)
    config.libraries.update(file_libs)

    # 3. Merge env vars
    env_libs = os.environ.get("DIGR_LIBRARIES")
    if env_libs:
        try:
            parsed = json.loads(env_libs)
            if isinstance(parsed, dict):
                config.libraries.update(
                    {k: Path(v) for k, v in parsed.items()}
                )
        except (json.JSONDecodeError, ValueError):
            pass

    # Also support individual env vars: DIGR_LIBRARY_1, DIGR_LIBRARY_1_NAME
    for i in range(1, 21):
        path_env = os.environ.get(f"DIGR_LIBRARY_{i}")
        name_env = os.environ.get(f"DIGR_LIBRARY_{i}_NAME", f"Library {i}")
        if path_env:
            config.libraries[name_env] = Path(path_env)

    # 4. Merge CLI args (highest priority)
    if cli_libraries:
        for lib in cli_libraries:
            if "=" in lib:
                name, path = lib.split("=", 1)
                config.libraries[name.strip()] = Path(path.strip())
            else:
                # If no name given, use the folder name
                p = Path(lib.strip())
                config.libraries[p.name] = p

    return config


def _auto_detect_is_off() -> bool:
    """True when ``DIGR_NO_AUTO_DETECT`` asks for only the libraries named by hand.

    Anything but a clear "no" counts as a yes: misreading the setting would
    search folders the user asked to be left out.
    """
    asked = os.environ.get("DIGR_NO_AUTO_DETECT", "").strip().lower()
    return asked not in ("", "0", "false", "no", "off")


def _load_config_file(path: Path) -> tuple[dict[str, Path], set[str]]:
    """Load library paths and removed (excluded) paths from a YAML or JSON config file.

    A file that can't be read or parsed (e.g. hand-edited into invalid YAML)
    must never crash server startup — the server still runs with auto-detected
    libraries, and a warning goes to stderr (visible in the MCP client's log;
    stdout is reserved for the MCP protocol).
    """
    try:
        import yaml
    except ImportError:
        yaml = None

    try:
        content = path.read_text(encoding="utf-8")
        suffix = path.suffix.lower()

        if suffix in (".yaml", ".yml"):
            if yaml is None:
                return {}
            data = yaml.safe_load(content)
        elif suffix == ".json":
            data = json.loads(content)
        else:
            # Try YAML first, then JSON
            if yaml is not None:
                try:
                    data = yaml.safe_load(content)
                except Exception:
                    data = json.loads(content)
            else:
                data = json.loads(content)
    except Exception as error:
        print(
            f"Warning: could not read config file {path} ({error}); "
            f"continuing with auto-detected libraries.",
            file=sys.stderr,
        )
        return {}, set()

    if not isinstance(data, dict):
        return {}, set()

    libs = data.get("libraries", {})
    if not isinstance(libs, dict):
        libs = {}

    excluded = data.get("excluded_paths", [])
    if not isinstance(excluded, list):
        excluded = []

    return (
        {name: Path(path_str) for name, path_str in libs.items()},
        {p for p in excluded if isinstance(p, str)},
    )
