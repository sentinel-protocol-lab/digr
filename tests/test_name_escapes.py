"""Names typed by the caller stay names: they cannot steer a file elsewhere.

A sort category becomes a folder inside the destination, and a rename prefix
becomes the start of a file name. Joined unchecked, "../Kicks" or "/Kicks"
lands outside the folder the reply names, and on Windows "C:Kicks" means
whatever folder drive C happens to be on.
"""

import pytest

from digr.tools.organize import rename_with_metadata, sort_samples
from tests.conftest import preview_first


def _snapshot(folder):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize(
    "category",
    ["../Kicks", "Drums/../../Kicks", "..\\Kicks", "/Kicks", "\\Kicks", "C:Kicks"],
)
async def test_a_category_that_leaves_the_destination_is_refused(
    category, confirm, mock_libraries, tmp_path
):
    before = _snapshot(tmp_path)

    result = await sort_samples(
        "kick", str(tmp_path / "Sorted"), categories=f"Snares,{category}", confirm=confirm
    )

    assert result.startswith("ERROR")
    assert f"'{category}'" in result
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_a_category_inside_another_still_sorts(mock_libraries, tmp_path):
    result = await sort_samples(
        "kick", str(tmp_path / "Sorted"), categories="Drums/Kicks", confirm=True
    )

    assert "Copied" in result
    assert (tmp_path / "Sorted" / "Drums" / "Kicks" / "kick_808.wav").exists()


@pytest.mark.asyncio
async def test_dots_inside_a_category_name_are_only_dots(mock_libraries, tmp_path):
    result = await sort_samples(
        "kick", str(tmp_path / "Sorted"), categories="Kicks..old", confirm=False
    )

    assert "PREVIEW" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("prefix", ["../p", "a/b", "a\\b", "C:p"])
async def test_a_prefix_that_is_not_just_a_name_is_refused(prefix, confirm, tmp_path):
    folder = tmp_path / "Kicks"
    (folder / "a").mkdir(parents=True)  # so "a/b" has somewhere to land
    kick = folder / "kick.wav"
    kick.write_bytes(b"KICK")
    before = _snapshot(tmp_path)

    result = await rename_with_metadata(str(kick), prefix=prefix, confirm=confirm)

    assert result.startswith("ERROR")
    assert f"'{prefix}'" in result
    assert _snapshot(tmp_path) == before


@pytest.mark.asyncio
async def test_an_ordinary_prefix_still_works(tmp_path):
    kick = tmp_path / "kick.wav"
    kick.write_bytes(b"KICK")

    await preview_first(rename_with_metadata, str(kick), prefix="DnB 174.5")

    assert (tmp_path / "DnB 174.5_kick.wav").read_bytes() == b"KICK"
