"""The gate fixes after fix round 2: Linux drives mounted at any depth count
as connected, a folder move is saved the moment it has its real name, and a
range past the end of a list shows as not in it.
"""

from pathlib import Path

import pytest

from digr.tools._shared import drive_missing, renamed_drive_hint
from tests.test_history_honest import _platform


# ---------------------------------------------------------------------------
# Linux drives mounted at any depth (#1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mounted, present",
    [
        ("/media/Samples", {"/media", "/media/Samples", "/media/Samples/Drums"}),  # no user folder
        ("/mnt", {"/mnt", "/mnt/Drums"}),  # straight at /mnt
    ],
)
def test_a_linux_drive_mounted_above_its_label_folder_counts_as_connected(mounted, present, monkeypatch):
    _platform(monkeypatch, "linux", present=present, mounted={mounted})

    assert drive_missing(Path(mounted, "Drums", "kick.wav")) is False


def test_the_hint_on_linux_names_no_drive(monkeypatch):
    _platform(monkeypatch, "linux")

    assert renamed_drive_hint(Path("/media/Samples/Drums/kick.wav")) == (
        "If it now shows under another name, eject it and plug it in again."
    )
