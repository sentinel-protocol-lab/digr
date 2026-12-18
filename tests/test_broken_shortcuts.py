"""A broken shortcut still occupies its name.

exists() follows a shortcut and answers for the file it points at, so a
shortcut whose target is gone looks like a free name. Writing to that name
then creates a file wherever the shortcut points, and renaming onto it replaces
the shortcut.
"""

import pytest

from digr.tools._shared import copy_or_move
from digr.tools.organize import rename_with_metadata
from digr.tools.undo import undo_change
from tests.conftest import preview_first


def _broken_shortcut(link, target):
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating shortcuts here")


@pytest.mark.parametrize("move", [False, True])
def test_a_copy_or_move_steps_around_a_broken_shortcut(move, tmp_path):
    src = tmp_path / "Pack" / "kick.wav"
    src.parent.mkdir()
    src.write_bytes(b"KICK")
    dest = tmp_path / "dest"
    dest.mkdir()
    target = tmp_path / "gone.wav"
    # Both the plain name and the first new one are occupied.
    _broken_shortcut(dest / "kick.wav", target)
    _broken_shortcut(dest / "kick (Pack).wav", target)

    landed = copy_or_move(src, dest, move=move)

    assert landed == dest / "kick (Pack) 2.wav"
    assert landed.read_bytes() == b"KICK"
    assert (dest / "kick.wav").is_symlink()
    assert (dest / "kick (Pack).wav").is_symlink()
    assert not target.exists()


@pytest.mark.asyncio
async def test_undo_leaves_a_broken_shortcut_on_the_old_name_alone(tmp_path):
    kick = tmp_path / "kick.wav"
    kick.write_bytes(b"KICK")
    await preview_first(rename_with_metadata, str(kick), prefix="p")
    _broken_shortcut(kick, tmp_path / "gone.wav")

    preview = await undo_change(confirm=False)
    result = await preview_first(undo_change)

    for reply in (preview, result):
        assert "cannot restore, kick.wav already exists" in reply
    assert kick.is_symlink()
    assert (tmp_path / "p_kick.wav").read_bytes() == b"KICK"

    # The entry is kept, so clearing the name makes the undo work.
    kick.unlink()
    await preview_first(undo_change)
    assert kick.read_bytes() == b"KICK"
